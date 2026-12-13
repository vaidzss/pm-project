"""Lightweight Starlette + Uvicorn REST API & static frontend server for the PM System.

Shares SQLite in WAL mode with hardware_daemon.py and serves the built React
frontend (frontend/dist) on a single port for seamless local and Raspberry Pi 3 B+ use.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import config
import db
import scheduler

FRONTEND_DIST = Path(__file__).resolve().parent / "frontend" / "dist"


def _json_err(message: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status_code)


async def _read_json(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


async def api_overview(_request: Request) -> JSONResponse:
    now = db.utc_now()
    with db.get_connection(config.DB_PATH) as conn:
        machine_rows = conn.execute(
            """
            SELECT m.*, s.is_running, s.accumulated_hours, s.status,
                   s.led_r, s.led_g, s.led_b, s.motor_active, s.relay_active,
                   s.buzzer_muted, s.last_heartbeat
            FROM Machine_Master m
            JOIN Station_State s ON s.machine_id = m.machine_id
            WHERE m.active_flag = 1
            ORDER BY m.machine_id ASC
            """
        ).fetchall()
        plan_rows = conn.execute(
            "SELECT * FROM Maintenance_Plan WHERE active_flag = 1 ORDER BY plan_id ASC"
        ).fetchall()
        tech_rows = conn.execute(
            "SELECT * FROM Technician_Master ORDER BY name ASC, role ASC"
        ).fetchall()
        latest_tel = conn.execute(
            """
            SELECT timestamp, machine_id, temp_c, current_ma, bus_voltage_v,
                   power_mw, accel_rms_g, gyro_rms_dps, safety_trip
            FROM Sensor_Telemetry
            ORDER BY telemetry_id DESC
            LIMIT 1
            """
        ).fetchone()

        mode = db.get_system_state(conn, "hardware_mode", config.HARDWARE_MODE)
        sensor_health = db.get_system_state(conn, "sensor_health", {})
        safety_trip = db.get_system_state(
            conn, "safety_trip", {"active": False, "reasons": []}
        )
        oled_frame = db.get_system_state(
            conn, "oled_frame", {"lines": [], "preview_path": None}
        )

    plans_by_machine: dict[str, list[dict[str, Any]]] = {}
    for p in plan_rows:
        plans_by_machine.setdefault(p["machine_id"], []).append(dict(p))

    stations: list[dict[str, Any]] = []
    for row in machine_rows:
        item = dict(row)
        mid = item["machine_id"]
        stale = scheduler.is_station_stale(item["last_heartbeat"], now=now)
        hb_age = (
            max(0, int((now - db.parse_utc(item["last_heartbeat"])).total_seconds()))
            if item["last_heartbeat"]
            else None
        )
        evaluated_plans = [
            scheduler.evaluate_plan_status(p, float(item["accumulated_hours"]), now=now)
            for p in plans_by_machine.get(mid, [])
        ]
        item["stale"] = stale
        item["heartbeat_age_sec"] = hb_age
        item["plans"] = evaluated_plans
        stations.append(item)

    return JSONResponse(
        {
            "hardware_mode": str(mode),
            "time_scale": config.TIME_SCALE,
            "stale_timeout_sec": config.STALE_TIMEOUT_SEC,
            "default_labour_rate": config.DEFAULT_LABOUR_RATE,
            "limits": {
                "max_temp_c": config.MAX_TEMP_C,
                "max_motor_current_ma": config.MAX_MOTOR_CURRENT_MA,
                "hard_overcurrent_ma": config.HARD_OVERCURRENT_MA,
            },
            "stations": stations,
            "technicians": [dict(r) for r in tech_rows],
            "sensor_health": sensor_health,
            "safety_trip": safety_trip,
            "oled_frame": oled_frame,
            "latest_telemetry": dict(latest_tel) if latest_tel else None,
        }
    )


async def api_telemetry(request: Request) -> JSONResponse:
    limit = min(500, max(10, int(request.query_params.get("limit", "120"))))
    with db.get_connection(config.DB_PATH) as conn:
        rows = conn.execute(
            """
            SELECT telemetry_id, timestamp, machine_id, temp_c, current_ma,
                   bus_voltage_v, power_mw, accel_rms_g, gyro_rms_dps, safety_trip
            FROM Sensor_Telemetry
            ORDER BY telemetry_id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return JSONResponse({"items": [dict(r) for r in reversed(rows)]})


async def api_work_orders(_request: Request) -> JSONResponse:
    with db.get_connection(config.DB_PATH) as conn:
        rows = conn.execute(
            """
            SELECT w.*, p.machine_id, p.activity, m.name AS machine_name,
                   t.name AS assigned_name
            FROM Work_Order w
            JOIN Maintenance_Plan p ON p.plan_id = w.plan_id
            JOIN Machine_Master m ON m.machine_id = p.machine_id
            LEFT JOIN Technician_Master t ON t.technician_id = w.assigned_to
            ORDER BY w.created_at DESC
            """
        ).fetchall()
    return JSONResponse({"items": [dict(r) for r in rows]})


async def api_kpis(_request: Request) -> JSONResponse:
    with db.get_connection(config.DB_PATH) as conn:
        kpis = scheduler.calculate_kpis(conn)
    return JSONResponse(kpis)


async def api_assets(_request: Request) -> JSONResponse:
    with db.get_connection(config.DB_PATH) as conn:
        machines = conn.execute("SELECT * FROM Machine_Master ORDER BY machine_id").fetchall()
        plans = conn.execute("SELECT * FROM Maintenance_Plan ORDER BY plan_id").fetchall()
        history = conn.execute(
            """
            SELECT h.*, p.machine_id, c.total_cost AS total_cost_inr
            FROM Maintenance_History h
            JOIN Maintenance_Plan p ON p.plan_id = h.plan_id
            LEFT JOIN Cost_Record c ON c.work_order_id = h.work_order_id
            ORDER BY h.history_id DESC
            LIMIT 100
            """
        ).fetchall()
        runtime_log = conn.execute(
            "SELECT * FROM Runtime_Log ORDER BY log_id DESC LIMIT 50"
        ).fetchall()

    return JSONResponse(
        {
            "machines": [dict(r) for r in machines],
            "plans": [dict(r) for r in plans],
            "history": [dict(r) for r in history],
            "runtime_log": [dict(r) for r in runtime_log],
        }
    )


async def api_command(request: Request) -> JSONResponse:
    body = await _read_json(request)
    machine_id = str(body.get("machine_id", "")).strip()
    command = str(body.get("command", "")).strip()
    if not machine_id or not command:
        return _json_err("machine_id and command are required.")
    cmd_id = db.enqueue_command(machine_id, command, config.DB_PATH)
    return JSONResponse({"cmd_id": cmd_id, "queued": True})


async def api_open_wo(request: Request) -> JSONResponse:
    body = await _read_json(request)
    plan_id = str(body.get("plan_id", "")).strip()
    try:
        wo_id = db.run_with_retry(
            lambda conn: scheduler.open_preventive_work_order(conn, plan_id),
            config.DB_PATH,
        )
        return JSONResponse({"work_order_id": wo_id})
    except scheduler.SchedulerError as exc:
        return _json_err(str(exc))


async def api_assign_wo(request: Request) -> JSONResponse:
    wo_id = request.path_params["wo_id"]
    body = await _read_json(request)
    tech_id = str(body.get("technician_id", "")).strip()
    try:
        db.run_with_retry(
            lambda conn: scheduler.assign_work_order(conn, wo_id, tech_id),
            config.DB_PATH,
        )
        return JSONResponse({"ok": True})
    except scheduler.SchedulerError as exc:
        return _json_err(str(exc))


async def api_start_wo(request: Request) -> JSONResponse:
    wo_id = request.path_params["wo_id"]
    try:
        db.run_with_retry(
            lambda conn: scheduler.start_work_order(conn, wo_id),
            config.DB_PATH,
        )
        return JSONResponse({"ok": True})
    except scheduler.SchedulerError as exc:
        return _json_err(str(exc))


async def api_submit_wo(request: Request) -> JSONResponse:
    wo_id = request.path_params["wo_id"]
    body = await _read_json(request)
    try:
        db.run_with_retry(
            lambda conn: scheduler.submit_work_order_completion(
                conn,
                wo_id,
                submitted_by=str(body.get("submitted_by", "")),
                work_notes=str(body.get("work_notes", "")),
            ),
            config.DB_PATH,
        )
        return JSONResponse({"ok": True})
    except scheduler.SchedulerError as exc:
        return _json_err(str(exc))


async def api_verify_wo(request: Request) -> JSONResponse:
    wo_id = request.path_params["wo_id"]
    body = await _read_json(request)
    try:
        res = db.run_with_retry(
            lambda conn: scheduler.verify_and_approve_work_order(
                conn,
                wo_id,
                verified_by=str(body.get("verified_by", "")),
                work_done=str(body.get("work_done", "")),
                labour_hours=float(body.get("labour_hours", 0.0)),
                labour_rate=float(body.get("labour_rate", config.DEFAULT_LABOUR_RATE)),
                parts_cost=float(body.get("parts_cost", 0.0)),
                verifier_role=str(body.get("verifier_role", "Supervisor")),
            ),
            config.DB_PATH,
        )
        return JSONResponse(res)
    except (scheduler.SchedulerError, ValueError, TypeError) as exc:
        return _json_err(str(exc))


async def api_defer_wo(request: Request) -> JSONResponse:
    wo_id = request.path_params["wo_id"]
    body = await _read_json(request)
    try:
        db.run_with_retry(
            lambda conn: scheduler.defer_work_order(
                conn,
                wo_id,
                deferred_by=str(body.get("deferred_by", "")),
                deferral_reason=str(body.get("deferral_reason", "")),
                revised_due_date=str(body.get("revised_due_date", "")),
                authorizer_role=str(body.get("authorizer_role", "Supervisor")),
            ),
            config.DB_PATH,
        )
        return JSONResponse({"ok": True})
    except (scheduler.SchedulerError, ValueError) as exc:
        return _json_err(str(exc))


async def api_cancel_wo(request: Request) -> JSONResponse:
    wo_id = request.path_params["wo_id"]
    body = await _read_json(request)
    try:
        db.run_with_retry(
            lambda conn: scheduler.cancel_work_order(
                conn,
                wo_id,
                cancelled_by=str(body.get("cancelled_by", "")),
                cancel_reason=str(body.get("cancel_reason", "")),
                authorizer_role=str(body.get("authorizer_role", "Supervisor")),
            ),
            config.DB_PATH,
        )
        return JSONResponse({"ok": True})
    except scheduler.SchedulerError as exc:
        return _json_err(str(exc))


async def api_create_machine(request: Request) -> JSONResponse:
    body = await _read_json(request)
    role = str(body.get("role", ""))
    if role not in ("Supervisor", "Admin"):
        return _json_err("Supervisor or Admin role required.", 403)
    mid = str(body.get("machine_id", "")).strip()
    name = str(body.get("name", "")).strip()
    if not mid or not name:
        return _json_err("machine_id and name are required.")
    now_iso = db.utc_iso()
    try:
        with db.get_connection(config.DB_PATH) as conn:
            conn.execute(
                """
                INSERT INTO Machine_Master (
                    machine_id, name, type, department, location,
                    installation_date, responsible_dept, active_flag
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    mid,
                    name,
                    str(body.get("type", "Sewing")).strip(),
                    str(body.get("department", "Atelier Line")).strip(),
                    str(body.get("location", "Bay 1")).strip(),
                    now_iso,
                    str(body.get("responsible_dept", "Maintenance")).strip(),
                ),
            )
            conn.execute(
                """
                INSERT INTO Station_State (
                    machine_id, is_running, accumulated_hours, status,
                    led_r, led_g, led_b, motor_active, relay_active,
                    buzzer_muted, last_heartbeat, updated_at
                ) VALUES (?, 0, 0.0, 'NORMAL', 0, 1, 0, 0, 0, 0, NULL, ?)
                """,
                (mid, now_iso),
            )
        return JSONResponse({"ok": True, "machine_id": mid})
    except Exception as exc:
        return _json_err(str(exc))


async def api_update_machine(request: Request) -> JSONResponse:
    mid = request.path_params["machine_id"]
    body = await _read_json(request)
    if str(body.get("role", "")) not in ("Supervisor", "Admin"):
        return _json_err("Supervisor or Admin role required.", 403)
    try:
        with db.get_connection(config.DB_PATH) as conn:
            conn.execute(
                """
                UPDATE Machine_Master
                SET name = ?, department = ?, location = ?, active_flag = ?
                WHERE machine_id = ?
                """,
                (
                    str(body.get("name", "")).strip(),
                    str(body.get("department", "")).strip(),
                    str(body.get("location", "")).strip(),
                    1 if body.get("active_flag", True) else 0,
                    mid,
                ),
            )
        return JSONResponse({"ok": True})
    except Exception as exc:
        return _json_err(str(exc))


async def api_create_plan(request: Request) -> JSONResponse:
    body = await _read_json(request)
    if str(body.get("role", "")) not in ("Supervisor", "Admin"):
        return _json_err("Supervisor or Admin role required.", 403)
    pid = str(body.get("plan_id", "")).strip()
    machine_id = str(body.get("machine_id", "")).strip()
    activity = str(body.get("activity", "")).strip()
    hour_int = body.get("hour_interval")
    day_int = body.get("day_interval")
    hour_val = float(hour_int) if (hour_int is not None and float(hour_int) > 0) else None
    day_val = float(day_int) if (day_int is not None and float(day_int) > 0) else None
    warn = float(body.get("warning_threshold", config.DEFAULT_WARNING_THRESHOLD))
    if not pid or not machine_id or not activity or (hour_val is None and day_val is None):
        return _json_err("plan_id, machine_id, activity, and a positive interval are required.")
    now_iso = db.utc_iso()
    try:
        with db.get_connection(config.DB_PATH) as conn:
            cur_hrs = conn.execute(
                "SELECT accumulated_hours FROM Station_State WHERE machine_id = ?",
                (machine_id,),
            ).fetchone()
            base_hrs = float(cur_hrs["accumulated_hours"]) if cur_hrs else 0.0
            conn.execute(
                """
                INSERT INTO Maintenance_Plan (
                    plan_id, machine_id, activity, hour_interval, day_interval,
                    warning_threshold, last_service_date, hours_at_last_service, active_flag
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(plan_id) DO UPDATE SET
                    machine_id = excluded.machine_id,
                    activity = excluded.activity,
                    hour_interval = excluded.hour_interval,
                    day_interval = excluded.day_interval,
                    warning_threshold = excluded.warning_threshold
                """,
                (pid, machine_id, activity, hour_val, day_val, warn, now_iso, base_hrs),
            )
        return JSONResponse({"ok": True, "plan_id": pid})
    except Exception as exc:
        return _json_err(str(exc))


async def api_update_plan(request: Request) -> JSONResponse:
    pid = request.path_params["plan_id"]
    body = await _read_json(request)
    if str(body.get("role", "")) not in ("Supervisor", "Admin"):
        return _json_err("Supervisor or Admin role required.", 403)
    activity = str(body.get("activity", "")).strip()
    hour_int = body.get("hour_interval")
    day_int = body.get("day_interval")
    hour_val = float(hour_int) if (hour_int is not None and float(hour_int) > 0) else None
    day_val = float(day_int) if (day_int is not None and float(day_int) > 0) else None
    if not activity or (hour_val is None and day_val is None):
        return _json_err("activity and at least one positive interval are required.")
    try:
        with db.get_connection(config.DB_PATH) as conn:
            conn.execute(
                """
                UPDATE Maintenance_Plan
                SET activity = ?, hour_interval = ?, day_interval = ?, active_flag = ?
                WHERE plan_id = ?
                """,
                (activity, hour_val, day_val, 1 if body.get("active_flag", True) else 0, pid),
            )
        return JSONResponse({"ok": True})
    except Exception as exc:
        return _json_err(str(exc))


async def api_export_csv(request: Request) -> Response:
    kind = request.path_params["kind"]
    buf = io.StringIO()
    writer = csv.writer(buf)

    with db.get_connection(config.DB_PATH) as conn:
        if kind == "kpis":
            kpis = scheduler.calculate_kpis(conn)
            flat = {
                "pm_on_time_compliance_pct": kpis["pm_on_time_compliance_pct"],
                "pm_completion_rate_pct": kpis["pm_completion_rate_pct"],
                "overdue_task_rate_pct": kpis["overdue_task_rate_pct"],
                "maintenance_cost_inr": kpis["maintenance_cost_total"],
                "labour_cost_inr": kpis["labour_cost_total"],
                "parts_cost_inr": kpis["parts_cost_total"],
                "total_operating_hours": kpis["total_operating_hours"],
                **kpis["counts"],
            }
            writer.writerow(list(flat.keys()))
            writer.writerow(list(flat.values()))
        else:
            sql_map = {
                "work_orders": "SELECT * FROM Work_Order ORDER BY created_at DESC",
                "history": """
                    SELECT h.*, p.machine_id, COALESCE(c.total_cost, 0.0) AS total_cost_inr
                    FROM Maintenance_History h
                    JOIN Maintenance_Plan p ON p.plan_id = h.plan_id
                    LEFT JOIN Cost_Record c ON c.work_order_id = h.work_order_id
                    ORDER BY h.completed_at DESC
                """,
                "costs": "SELECT * FROM Cost_Record ORDER BY cost_id DESC",
            }
            if kind not in sql_map:
                return _json_err("Unknown export type.", 404)
            rows = conn.execute(sql_map[kind]).fetchall()
            if rows:
                cols = list(rows[0].keys())
                writer.writerow(cols)
                for r in rows:
                    writer.writerow([r[c] for c in cols])
            else:
                writer.writerow(["empty"])

    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="pm_{kind}.csv"'},
    )


def create_app() -> Starlette:
    db.init_db(config.DB_PATH, seed=True)
    routes: list[Any] = [
        Route("/api/overview", api_overview, methods=["GET"]),
        Route("/api/telemetry", api_telemetry, methods=["GET"]),
        Route("/api/work-orders", api_work_orders, methods=["GET"]),
        Route("/api/kpis", api_kpis, methods=["GET"]),
        Route("/api/assets", api_assets, methods=["GET"]),
        Route("/api/command", api_command, methods=["POST"]),
        Route("/api/work-orders/open", api_open_wo, methods=["POST"]),
        Route("/api/work-orders/{wo_id}/assign", api_assign_wo, methods=["POST"]),
        Route("/api/work-orders/{wo_id}/start", api_start_wo, methods=["POST"]),
        Route("/api/work-orders/{wo_id}/submit", api_submit_wo, methods=["POST"]),
        Route("/api/work-orders/{wo_id}/verify", api_verify_wo, methods=["POST"]),
        Route("/api/work-orders/{wo_id}/defer", api_defer_wo, methods=["POST"]),
        Route("/api/work-orders/{wo_id}/cancel", api_cancel_wo, methods=["POST"]),
        Route("/api/machines", api_create_machine, methods=["POST"]),
        Route("/api/machines/{machine_id}", api_update_machine, methods=["PUT"]),
        Route("/api/plans", api_create_plan, methods=["POST"]),
        Route("/api/plans/{plan_id}", api_update_plan, methods=["PUT"]),
        Route("/api/export/{kind}", api_export_csv, methods=["GET"]),
    ]

    if FRONTEND_DIST.exists():
        routes.append(Mount("/", app=StaticFiles(directory=str(FRONTEND_DIST), html=True), name="static"))

    app = Starlette(routes=routes)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    return app


app = create_app()


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="info")
