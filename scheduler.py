"""Deterministic rule-based maintenance scheduler, verification gate, and KPI engine."""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import config
from db import parse_utc, utc_iso, utc_now


class SchedulerError(ValueError):
    """Raised when a workflow rule or authorization gate is violated."""


def _generate_wo_id() -> str:
    return f"WO-{uuid.uuid4().hex[:8].upper()}"


def evaluate_plan_status(
    plan_row: sqlite3.Row | dict[str, Any],
    accumulated_hours: float,
    now: datetime | None = None,
    cancelled_cycles: int = 0,
) -> dict[str, Any]:
    """Deterministically evaluate a single Maintenance_Plan against current runtime and time."""
    current_time = now if now is not None else utc_now()
    last_service_dt = parse_utc(plan_row["last_service_date"])

    hours_used = max(0.0, float(accumulated_hours) - float(plan_row["hours_at_last_service"]))
    days_used = max(0.0, (current_time - last_service_dt).total_seconds() / 86400.0)

    cycle_mult = 1 + max(0, int(cancelled_cycles))
    raw_hour = plan_row["hour_interval"]
    raw_day = plan_row["day_interval"]
    hour_interval = (float(raw_hour) * cycle_mult) if (raw_hour is not None and float(raw_hour) > 0) else None
    day_interval = (float(raw_day) * cycle_mult) if (raw_day is not None and float(raw_day) > 0) else None
    warning_threshold = float(
        plan_row["warning_threshold"]
        if plan_row["warning_threshold"] is not None
        else config.DEFAULT_WARNING_THRESHOLD
    )

    hour_ratio = (
        (hours_used / float(hour_interval))
        if (hour_interval is not None and float(hour_interval) > 0)
        else 0.0
    )
    day_ratio = (
        (days_used / float(day_interval))
        if (day_interval is not None and float(day_interval) > 0)
        else 0.0
    )

    hour_overdue = hour_interval is not None and float(hour_interval) > 0 and hours_used >= float(hour_interval)
    day_overdue = day_interval is not None and float(day_interval) > 0 and days_used >= float(day_interval)

    if hour_overdue or day_overdue:
        status = config.STATUS_OVERDUE
    elif hour_ratio >= warning_threshold or day_ratio >= warning_threshold:
        status = config.STATUS_DUE_SOON
    else:
        status = config.STATUS_NORMAL

    reasons: list[str] = []
    if hour_interval is not None and float(hour_interval) > 0:
        reasons.append(f"{hours_used:.2f}/{float(hour_interval):.2f} hrs")
    if day_interval is not None and float(day_interval) > 0:
        reasons.append(f"{days_used:.2f}/{float(day_interval):.2f} days")

    return {
        "plan_id": plan_row["plan_id"],
        "activity": plan_row["activity"],
        "status": status,
        "hours_used": hours_used,
        "days_used": days_used,
        "hour_interval": hour_interval,
        "day_interval": day_interval,
        "hour_ratio": hour_ratio,
        "day_ratio": day_ratio,
        "warning_threshold": warning_threshold,
        "summary": ", ".join(reasons),
    }


def _project_due_at(
    plan_row: sqlite3.Row | dict[str, Any],
    accumulated_hours: float,
    now: datetime,
) -> datetime:
    """Compute projected due timestamp for a plan (used for early DUE_SOON completions)."""
    candidates: list[datetime] = []
    hour_interval = plan_row["hour_interval"]
    if hour_interval is not None and float(hour_interval) > 0:
        remaining_hrs = max(
            0.0,
            float(hour_interval) - (float(accumulated_hours) - float(plan_row["hours_at_last_service"])),
        )
        scale = config.TIME_SCALE if config.TIME_SCALE > 0 else 1.0
        candidates.append(now + timedelta(seconds=(remaining_hrs * 3600.0) / scale))

    day_interval = plan_row["day_interval"]
    if day_interval is not None and float(day_interval) > 0:
        last_dt = parse_utc(plan_row["last_service_date"])
        candidates.append(last_dt + timedelta(days=float(day_interval)))

    if not candidates:
        return now
    return min(candidates)


def _create_work_order(
    conn: sqlite3.Connection,
    plan_id: str,
    created_at: datetime,
    due_at: datetime,
    priority: str = "High",
    status: str = config.WO_OPEN,
    work_notes: str = "",
) -> str:
    wo_id = _generate_wo_id()
    conn.execute(
        """
        INSERT INTO Work_Order (
            work_order_id, plan_id, created_at, due_at,
            assigned_to, priority, status, work_notes
        ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?)
        """,
        (wo_id, plan_id, utc_iso(created_at), utc_iso(due_at), priority, status, work_notes),
    )
    return wo_id


def _resurface_due_deferred_work_orders(
    conn: sqlite3.Connection,
    machine_id: str,
    now: datetime,
) -> None:
    """Transition Deferred Work Orders back to Open once their revised_due_date arrives."""
    rows = conn.execute(
        """
        SELECT w.work_order_id, w.revised_due_date, w.work_notes
        FROM Work_Order w
        JOIN Maintenance_Plan p ON p.plan_id = w.plan_id
        WHERE p.machine_id = ? AND w.status = ?
        """,
        (machine_id, config.WO_DEFERRED),
    ).fetchall()

    for row in rows:
        rev_raw = row["revised_due_date"]
        if not rev_raw:
            continue
        if now >= parse_utc(rev_raw):
            note = (row["work_notes"] or "").strip()
            addition = f"[{utc_iso(now)}] Deferral window elapsed; reopened."
            updated_notes = f"{note}\n{addition}".strip()
            conn.execute(
                """
                UPDATE Work_Order
                SET status = ?, work_notes = ?
                WHERE work_order_id = ?
                """,
                (config.WO_OPEN, updated_notes, row["work_order_id"]),
            )


def evaluate_station(
    conn: sqlite3.Connection,
    machine_id: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Evaluate all active plans for a station, generate WOs if needed, and update Station_State."""
    current_time = now if now is not None else utc_now()
    state_row = conn.execute(
        "SELECT * FROM Station_State WHERE machine_id = ?",
        (machine_id,),
    ).fetchone()
    if state_row is None:
        raise SchedulerError(f"Unknown station '{machine_id}'.")

    accumulated_hours = float(state_row["accumulated_hours"])
    _resurface_due_deferred_work_orders(conn, machine_id, current_time)

    plans = conn.execute(
        """
        SELECT * FROM Maintenance_Plan
        WHERE machine_id = ? AND active_flag = 1
        ORDER BY plan_id ASC
        """,
        (machine_id,),
    ).fetchall()

    worst_pm_status = config.STATUS_NORMAL
    plan_details: list[dict[str, Any]] = []
    created_work_orders: list[str] = []

    placeholders = ",".join("?" for _ in config.ACTIVE_WO_STATUSES)

    for plan in plans:
        cancelled_cycles = conn.execute(
            """
            SELECT COUNT(*) FROM Work_Order
            WHERE plan_id = ?
              AND status = ?
              AND cancelled_by IS NOT NULL
              AND cancel_reason IS NOT NULL
              AND created_at >= ?
            """,
            (plan["plan_id"], config.WO_CANCELLED, plan["last_service_date"]),
        ).fetchone()[0]

        detail = evaluate_plan_status(
            plan,
            accumulated_hours,
            current_time,
            cancelled_cycles=int(cancelled_cycles),
        )
        plan_details.append(detail)
        if config.STATUS_PRIORITY[detail["status"]] > config.STATUS_PRIORITY[worst_pm_status]:
            worst_pm_status = detail["status"]

        if detail["status"] == config.STATUS_OVERDUE:
            existing = conn.execute(
                f"""
                SELECT work_order_id FROM Work_Order
                WHERE plan_id = ? AND status IN ({placeholders})
                LIMIT 1
                """,
                (plan["plan_id"], *config.ACTIVE_WO_STATUSES),
            ).fetchone()
            if existing is None:
                priority = (
                    "Critical"
                    if (detail["hour_ratio"] >= 1.25 or detail["day_ratio"] >= 1.25)
                    else "High"
                )
                wo_id = _create_work_order(
                    conn=conn,
                    plan_id=plan["plan_id"],
                    created_at=current_time,
                    due_at=current_time,
                    priority=priority,
                    status=config.WO_OPEN,
                    work_notes=f"Auto-generated on overdue threshold ({detail['summary']}).",
                )
                created_work_orders.append(wo_id)

    # Check if any active work order on this station is awaiting supervisor verification
    awaiting_row = conn.execute(
        """
        SELECT w.work_order_id
        FROM Work_Order w
        JOIN Maintenance_Plan p ON p.plan_id = w.plan_id
        WHERE p.machine_id = ? AND w.status = ?
        LIMIT 1
        """,
        (machine_id, config.WO_AWAITING_VERIFICATION),
    ).fetchone()

    effective_status = (
        config.STATUS_AWAITING_VERIFICATION
        if awaiting_row is not None
        else worst_pm_status
    )
    led_r, led_g, led_b = config.LED_COLORS[effective_status]

    conn.execute(
        """
        UPDATE Station_State
        SET status = ?, led_r = ?, led_g = ?, led_b = ?, updated_at = ?
        WHERE machine_id = ?
        """,
        (effective_status, led_r, led_g, led_b, utc_iso(current_time), machine_id),
    )

    return {
        "machine_id": machine_id,
        "status": effective_status,
        "pm_status": worst_pm_status,
        "led": (led_r, led_g, led_b),
        "accumulated_hours": accumulated_hours,
        "created_work_orders": created_work_orders,
        "plans": plan_details,
    }


def evaluate_all_stations(
    conn: sqlite3.Connection,
    now: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """Evaluate all active stations and return per-station evaluation summaries."""
    current_time = now if now is not None else utc_now()
    rows = conn.execute(
        "SELECT machine_id FROM Machine_Master WHERE active_flag = 1 ORDER BY machine_id ASC"
    ).fetchall()
    return {
        row["machine_id"]: evaluate_station(conn, row["machine_id"], current_time)
        for row in rows
    }


def toggle_run_stop(
    conn: sqlite3.Connection,
    machine_id: str,
    now: datetime | None = None,
) -> bool:
    """Toggle a station between RUNNING and STOPPED and persist a Runtime_Log event."""
    current_time = now if now is not None else utc_now()
    row = conn.execute(
        "SELECT is_running FROM Station_State WHERE machine_id = ?",
        (machine_id,),
    ).fetchone()
    if row is None:
        raise SchedulerError(f"Unknown station '{machine_id}'.")

    new_running = 0 if int(row["is_running"]) == 1 else 1
    now_iso = utc_iso(current_time)

    conn.execute(
        "UPDATE Station_State SET is_running = ?, updated_at = ? WHERE machine_id = ?",
        (new_running, now_iso, machine_id),
    )
    conn.execute(
        """
        INSERT INTO Runtime_Log (machine_id, timestamp, run_state, runtime_increment)
        VALUES (?, ?, ?, 0.0)
        """,
        (machine_id, now_iso, new_running),
    )
    return bool(new_running)


def accumulate_runtime(
    conn: sqlite3.Connection,
    machine_id: str,
    elapsed_real_seconds: float,
    time_scale: float | None = None,
    now: datetime | None = None,
) -> float:
    """Accumulate scaled operating hours if the station is currently RUNNING."""
    if elapsed_real_seconds <= 0:
        return 0.0

    row = conn.execute(
        "SELECT is_running, accumulated_hours FROM Station_State WHERE machine_id = ?",
        (machine_id,),
    ).fetchone()
    if row is None:
        raise SchedulerError(f"Unknown station '{machine_id}'.")
    if int(row["is_running"]) != 1:
        return 0.0

    scale = config.TIME_SCALE if time_scale is None else float(time_scale)
    delta_hours = (float(elapsed_real_seconds) * scale) / 3600.0
    if delta_hours <= 0:
        return 0.0

    current_time = now if now is not None else utc_now()
    now_iso = utc_iso(current_time)
    new_total = float(row["accumulated_hours"]) + delta_hours

    conn.execute(
        "UPDATE Station_State SET accumulated_hours = ?, updated_at = ? WHERE machine_id = ?",
        (new_total, now_iso, machine_id),
    )
    conn.execute(
        """
        INSERT INTO Runtime_Log (machine_id, timestamp, run_state, runtime_increment)
        VALUES (?, ?, 1, ?)
        """,
        (machine_id, now_iso, delta_hours),
    )
    return delta_hours


def submit_done(
    conn: sqlite3.Connection,
    machine_id: str,
    submitted_by: str = "Station Button",
    work_notes: str = "",
    now: datetime | None = None,
) -> list[str]:
    """Handle physical DONE button or station-level technician completion.

    Moves active Work Order(s) on the station to 'Awaiting Verification'.
    NEVER resets Maintenance_Plan.last_service_date or hours_at_last_service.
    """
    current_time = now if now is not None else utc_now()
    now_iso = utc_iso(current_time)

    # First ensure any overdue plans have their WO created
    eval_result = evaluate_station(conn, machine_id, current_time)

    active_wos = conn.execute(
        """
        SELECT w.work_order_id, w.work_notes, w.status
        FROM Work_Order w
        JOIN Maintenance_Plan p ON p.plan_id = w.plan_id
        WHERE p.machine_id = ?
          AND w.status IN (?, ?, ?, ?)
        ORDER BY w.created_at ASC
        """,
        (
            machine_id,
            config.WO_IN_PROGRESS,
            config.WO_ASSIGNED,
            config.WO_OPEN,
            config.WO_DEFERRED,
        ),
    ).fetchall()

    transitioned_ids: list[str] = []
    if active_wos:
        for wo in active_wos:
            note_body = (wo["work_notes"] or "").strip()
            detail_msg = f" - {work_notes.strip()}" if work_notes.strip() else ""
            addition = f"[{now_iso}] Completion submitted by {submitted_by}{detail_msg}."
            new_notes = f"{note_body}\n{addition}".strip()
            conn.execute(
                """
                UPDATE Work_Order
                SET status = ?, work_notes = ?
                WHERE work_order_id = ?
                """,
                (config.WO_AWAITING_VERIFICATION, new_notes, wo["work_order_id"]),
            )
            transitioned_ids.append(wo["work_order_id"])
    else:
        # Check if already awaiting verification
        already_awaiting = conn.execute(
            """
            SELECT w.work_order_id
            FROM Work_Order w
            JOIN Maintenance_Plan p ON p.plan_id = w.plan_id
            WHERE p.machine_id = ? AND w.status = ?
            """,
            (machine_id, config.WO_AWAITING_VERIFICATION),
        ).fetchall()
        if not already_awaiting:
            # Support early preventive maintenance submission if a plan is DUE_SOON
            due_soon_plans = [
                p for p in eval_result["plans"] if p["status"] == config.STATUS_DUE_SOON
            ]
            if due_soon_plans:
                target_plan_id = due_soon_plans[0]["plan_id"]
                plan_row = conn.execute(
                    "SELECT * FROM Maintenance_Plan WHERE plan_id = ?",
                    (target_plan_id,),
                ).fetchone()
                projected_due = _project_due_at(
                    plan_row, eval_result["accumulated_hours"], current_time
                )
                wo_id = _create_work_order(
                    conn=conn,
                    plan_id=target_plan_id,
                    created_at=current_time,
                    due_at=projected_due,
                    priority="Normal",
                    status=config.WO_AWAITING_VERIFICATION,
                    work_notes=f"[{now_iso}] Early PM submitted by {submitted_by}.",
                )
                transitioned_ids.append(wo_id)

    evaluate_station(conn, machine_id, current_time)
    return transitioned_ids


def open_preventive_work_order(
    conn: sqlite3.Connection,
    plan_id: str,
    now: datetime | None = None,
) -> str:
    """Manually open a preventive Work Order for a DUE_SOON/OVERDUE plan (duplicate-free)."""
    current_time = now if now is not None else utc_now()
    plan_row = conn.execute(
        "SELECT * FROM Maintenance_Plan WHERE plan_id = ? AND active_flag = 1",
        (plan_id,),
    ).fetchone()
    if plan_row is None:
        raise SchedulerError(f"Active Maintenance Plan '{plan_id}' not found.")

    placeholders = ",".join("?" for _ in config.ACTIVE_WO_STATUSES)
    existing = conn.execute(
        f"""
        SELECT work_order_id FROM Work_Order
        WHERE plan_id = ? AND status IN ({placeholders})
        LIMIT 1
        """,
        (plan_id, *config.ACTIVE_WO_STATUSES),
    ).fetchone()
    if existing is not None:
        raise SchedulerError(
            f"Active Work Order '{existing['work_order_id']}' already exists for plan '{plan_id}'."
        )

    state_row = conn.execute(
        "SELECT accumulated_hours FROM Station_State WHERE machine_id = ?",
        (plan_row["machine_id"],),
    ).fetchone()
    acc_hours = float(state_row["accumulated_hours"]) if state_row else 0.0
    detail = evaluate_plan_status(plan_row, acc_hours, current_time)
    projected_due = (
        current_time
        if detail["status"] == config.STATUS_OVERDUE
        else _project_due_at(plan_row, acc_hours, current_time)
    )
    priority = "High" if detail["status"] == config.STATUS_OVERDUE else "Normal"
    return _create_work_order(
        conn=conn,
        plan_id=plan_id,
        created_at=current_time,
        due_at=projected_due,
        priority=priority,
        status=config.WO_OPEN,
        work_notes=f"[{utc_iso(current_time)}] Scheduled PM Work Order opened ({detail['status']}: {detail['summary']}).",
    )


def submit_work_order_completion(
    conn: sqlite3.Connection,
    work_order_id: str,
    submitted_by: str,
    work_notes: str = "",
    now: datetime | None = None,
) -> None:
    """Technician submits completion for a specific Work Order -> Awaiting Verification."""
    if not submitted_by or not submitted_by.strip():
        raise SchedulerError("Technician name is required to submit completion.")

    current_time = now if now is not None else utc_now()
    row = conn.execute(
        """
        SELECT w.*, p.machine_id
        FROM Work_Order w
        JOIN Maintenance_Plan p ON p.plan_id = w.plan_id
        WHERE w.work_order_id = ?
        """,
        (work_order_id,),
    ).fetchone()
    if row is None:
        raise SchedulerError(f"Work Order '{work_order_id}' not found.")

    allowed = (
        config.WO_OPEN,
        config.WO_ASSIGNED,
        config.WO_IN_PROGRESS,
        config.WO_DEFERRED,
    )
    if row["status"] not in allowed:
        raise SchedulerError(
            f"Cannot submit completion when Work Order is '{row['status']}'."
        )

    existing_notes = (row["work_notes"] or "").strip()
    extra = f" - {work_notes.strip()}" if work_notes.strip() else ""
    new_notes = f"{existing_notes}\n[{utc_iso(current_time)}] Completion submitted by {submitted_by.strip()}{extra}.".strip()

    conn.execute(
        """
        UPDATE Work_Order
        SET status = ?, work_notes = ?
        WHERE work_order_id = ?
        """,
        (config.WO_AWAITING_VERIFICATION, new_notes, work_order_id),
    )
    evaluate_station(conn, row["machine_id"], current_time)


def assign_work_order(
    conn: sqlite3.Connection,
    work_order_id: str,
    technician_id: str,
    now: datetime | None = None,
) -> None:
    """Assign a technician to a Work Order without resetting maintenance intervals."""
    current_time = now if now is not None else utc_now()
    row = conn.execute(
        "SELECT status, work_notes FROM Work_Order WHERE work_order_id = ?",
        (work_order_id,),
    ).fetchone()
    if row is None:
        raise SchedulerError(f"Work Order '{work_order_id}' not found.")
    if row["status"] in (config.WO_COMPLETED, config.WO_CANCELLED):
        raise SchedulerError(f"Cannot assign a {row['status']} Work Order.")

    tech = conn.execute(
        "SELECT name FROM Technician_Master WHERE technician_id = ?",
        (technician_id,),
    ).fetchone()
    if tech is None:
        raise SchedulerError(f"Technician '{technician_id}' not found.")

    new_status = (
        config.WO_ASSIGNED
        if row["status"] in (config.WO_OPEN, config.WO_DEFERRED)
        else row["status"]
    )
    notes = (row["work_notes"] or "").strip()
    new_notes = f"{notes}\n[{utc_iso(current_time)}] Assigned to {tech['name']} ({technician_id}).".strip()

    conn.execute(
        """
        UPDATE Work_Order
        SET assigned_to = ?, status = ?, work_notes = ?
        WHERE work_order_id = ?
        """,
        (technician_id, new_status, new_notes, work_order_id),
    )


def start_work_order(
    conn: sqlite3.Connection,
    work_order_id: str,
    now: datetime | None = None,
) -> None:
    """Mark an open or assigned Work Order as In Progress."""
    current_time = now if now is not None else utc_now()
    row = conn.execute(
        "SELECT status, work_notes FROM Work_Order WHERE work_order_id = ?",
        (work_order_id,),
    ).fetchone()
    if row is None:
        raise SchedulerError(f"Work Order '{work_order_id}' not found.")
    if row["status"] not in (config.WO_OPEN, config.WO_ASSIGNED, config.WO_DEFERRED):
        raise SchedulerError(f"Cannot start Work Order from status '{row['status']}'.")

    notes = (row["work_notes"] or "").strip()
    new_notes = f"{notes}\n[{utc_iso(current_time)}] Work started.".strip()
    conn.execute(
        "UPDATE Work_Order SET status = ?, work_notes = ? WHERE work_order_id = ?",
        (config.WO_IN_PROGRESS, new_notes, work_order_id),
    )


def verify_and_approve_work_order(
    conn: sqlite3.Connection,
    work_order_id: str,
    verified_by: str,
    work_done: str,
    labour_hours: float = 0.0,
    labour_rate: float = config.DEFAULT_LABOUR_RATE,
    parts_cost: float = 0.0,
    verifier_role: str = "Supervisor",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Supervisor verification gate: closes WO, logs audit + costs, and resets PM clock."""
    if verifier_role not in ("Supervisor", "Admin"):
        raise SchedulerError(
            f"Role '{verifier_role}' is not authorized to verify Work Orders. Supervisor or Admin required."
        )
    if not verified_by or not verified_by.strip():
        raise SchedulerError("Supervisor name (verified_by) is required.")
    if not work_done or not work_done.strip():
        raise SchedulerError("Summary of work done is required for audit verification.")
    if labour_hours < 0 or labour_rate < 0 or parts_cost < 0:
        raise SchedulerError("Labour hours, rate, and parts cost must be non-negative.")

    current_time = now if now is not None else utc_now()
    completed_at_iso = utc_iso(current_time)

    wo_row = conn.execute(
        """
        SELECT w.*, p.machine_id, s.accumulated_hours
        FROM Work_Order w
        JOIN Maintenance_Plan p ON p.plan_id = w.plan_id
        JOIN Station_State s ON s.machine_id = p.machine_id
        WHERE w.work_order_id = ?
        """,
        (work_order_id,),
    ).fetchone()
    if wo_row is None:
        raise SchedulerError(f"Work Order '{work_order_id}' not found.")
    if wo_row["status"] != config.WO_AWAITING_VERIFICATION:
        raise SchedulerError(
            f"Work Order '{work_order_id}' must be in '{config.WO_AWAITING_VERIFICATION}' "
            f"before verification (current: '{wo_row['status']}')."
        )

    due_dt = parse_utc(wo_row["due_at"])
    was_on_time = 1 if current_time <= due_dt else 0

    runtime_at_service = float(wo_row["accumulated_hours"])
    total_cost = round(float(labour_hours) * float(labour_rate) + float(parts_cost), 2)

    notes = (wo_row["work_notes"] or "").strip()
    new_notes = (
        f"{notes}\n[{completed_at_iso}] Verified & approved by {verified_by.strip()}: {work_done.strip()}"
    ).strip()

    # a) Close Work Order as Completed with completed_on_time flag
    conn.execute(
        """
        UPDATE Work_Order
        SET status = ?, completed_on_time = ?, work_notes = ?
        WHERE work_order_id = ?
        """,
        (config.WO_COMPLETED, was_on_time, new_notes, work_order_id),
    )

    # b) Insert immutable audit row into Maintenance_History
    conn.execute(
        """
        INSERT INTO Maintenance_History (
            plan_id, work_order_id, completed_at, runtime_at_service,
            work_done, verified_by, was_on_time
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            wo_row["plan_id"],
            work_order_id,
            completed_at_iso,
            runtime_at_service,
            work_done.strip(),
            verified_by.strip(),
            was_on_time,
        ),
    )

    # c) Insert labour and spare-parts costs into Cost_Record
    conn.execute(
        """
        INSERT INTO Cost_Record (
            work_order_id, labour_hours, labour_rate, parts_cost, total_cost
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (work_order_id, float(labour_hours), float(labour_rate), float(parts_cost), total_cost),
    )

    # d) Update Maintenance_Plan's last_service_date and hours_at_last_service
    conn.execute(
        """
        UPDATE Maintenance_Plan
        SET last_service_date = ?, hours_at_last_service = ?
        WHERE plan_id = ?
        """,
        (completed_at_iso, runtime_at_service, wo_row["plan_id"]),
    )

    # e) Recalculate station status and RGB LED state
    eval_summary = evaluate_station(conn, wo_row["machine_id"], current_time)

    return {
        "work_order_id": work_order_id,
        "machine_id": wo_row["machine_id"],
        "plan_id": wo_row["plan_id"],
        "completed_at": completed_at_iso,
        "runtime_at_service": runtime_at_service,
        "was_on_time": bool(was_on_time),
        "total_cost": total_cost,
        "station_status": eval_summary["status"],
        "led": eval_summary["led"],
    }


def defer_work_order(
    conn: sqlite3.Connection,
    work_order_id: str,
    deferred_by: str,
    deferral_reason: str,
    revised_due_date: str | datetime,
    authorizer_role: str = "Supervisor",
    now: datetime | None = None,
) -> None:
    """Defer a Work Order with mandatory reason, supervisor authorization, and revised due date.

    Preserves the original due_at timestamp on the Work Order.
    """
    if authorizer_role not in ("Supervisor", "Admin"):
        raise SchedulerError("Only Supervisor or Admin can authorize a deferral.")
    if not deferred_by or not deferred_by.strip():
        raise SchedulerError("Authorized supervisor name is required for deferral.")
    if not deferral_reason or not deferral_reason.strip():
        raise SchedulerError("Mandatory deferral reason is required.")
    if not revised_due_date:
        raise SchedulerError("Revised due date is required for deferral.")

    revised_dt = parse_utc(revised_due_date)
    current_time = now if now is not None else utc_now()

    row = conn.execute(
        """
        SELECT w.*, p.machine_id
        FROM Work_Order w
        JOIN Maintenance_Plan p ON p.plan_id = w.plan_id
        WHERE w.work_order_id = ?
        """,
        (work_order_id,),
    ).fetchone()
    if row is None:
        raise SchedulerError(f"Work Order '{work_order_id}' not found.")
    if row["status"] in (config.WO_COMPLETED, config.WO_CANCELLED):
        raise SchedulerError(f"Cannot defer a {row['status']} Work Order.")

    notes = (row["work_notes"] or "").strip()
    new_notes = (
        f"{notes}\n[{utc_iso(current_time)}] DEFERRED by {deferred_by.strip()} "
        f"(Original due: {row['due_at']} -> Revised due: {utc_iso(revised_dt)}). "
        f"Reason: {deferral_reason.strip()}"
    ).strip()

    conn.execute(
        """
        UPDATE Work_Order
        SET status = ?,
            deferral_reason = ?,
            deferred_by = ?,
            revised_due_date = ?,
            work_notes = ?
        WHERE work_order_id = ?
        """,
        (
            config.WO_DEFERRED,
            deferral_reason.strip(),
            deferred_by.strip(),
            utc_iso(revised_dt),
            new_notes,
            work_order_id,
        ),
    )
    evaluate_station(conn, row["machine_id"], current_time)


def cancel_work_order(
    conn: sqlite3.Connection,
    work_order_id: str,
    cancelled_by: str,
    cancel_reason: str,
    authorizer_role: str = "Supervisor",
    now: datetime | None = None,
) -> None:
    """Cancel a Work Order with mandatory supervisor authorization and documented reason."""
    if authorizer_role not in ("Supervisor", "Admin"):
        raise SchedulerError("Only Supervisor or Admin can authorize cancellation.")
    if not cancelled_by or not cancelled_by.strip():
        raise SchedulerError("Authorizing supervisor name is required for cancellation.")
    if not cancel_reason or not cancel_reason.strip():
        raise SchedulerError("Documented cancellation reason is required.")

    current_time = now if now is not None else utc_now()
    row = conn.execute(
        """
        SELECT w.*, p.machine_id
        FROM Work_Order w
        JOIN Maintenance_Plan p ON p.plan_id = w.plan_id
        WHERE w.work_order_id = ?
        """,
        (work_order_id,),
    ).fetchone()
    if row is None:
        raise SchedulerError(f"Work Order '{work_order_id}' not found.")
    if row["status"] in (config.WO_COMPLETED, config.WO_CANCELLED):
        raise SchedulerError(f"Cannot cancel a {row['status']} Work Order.")

    notes = (row["work_notes"] or "").strip()
    new_notes = (
        f"{notes}\n[{utc_iso(current_time)}] CANCELLED (Authorized) by {cancelled_by.strip()}. "
        f"Reason: {cancel_reason.strip()}"
    ).strip()

    conn.execute(
        """
        UPDATE Work_Order
        SET status = ?, cancel_reason = ?, cancelled_by = ?, work_notes = ?
        WHERE work_order_id = ?
        """,
        (
            config.WO_CANCELLED,
            cancel_reason.strip(),
            cancelled_by.strip(),
            new_notes,
            work_order_id,
        ),
    )
    evaluate_station(conn, row["machine_id"], current_time)


def is_station_stale(
    last_heartbeat: str | datetime | None,
    now: datetime | None = None,
    timeout_sec: float | None = None,
) -> bool:
    """Return True if station hardware heartbeat is missing or older than STALE_TIMEOUT_SEC."""
    if not last_heartbeat:
        return True
    current_time = now if now is not None else utc_now()
    limit = config.STALE_TIMEOUT_SEC if timeout_sec is None else float(timeout_sec)
    age_sec = (current_time - parse_utc(last_heartbeat)).total_seconds()
    return age_sec > limit


def calculate_kpis(
    conn: sqlite3.Connection,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Calculate the five deterministic PM Compliance KPIs."""
    current_time = now if now is not None else utc_now()

    all_wos = conn.execute("SELECT * FROM Work_Order").fetchall()

    # Only authorized cancellations (with non-empty cancelled_by and cancel_reason) are excluded.
    non_excluded_wos = [
        wo
        for wo in all_wos
        if not (
            wo["status"] == config.WO_CANCELLED
            and (wo["cancelled_by"] or "").strip()
            and (wo["cancel_reason"] or "").strip()
        )
    ]

    scheduled_total = len(non_excluded_wos)
    completed_wos = [wo for wo in non_excluded_wos if wo["status"] == config.WO_COMPLETED]
    completed_total = len(completed_wos)
    completed_on_time = sum(1 for wo in completed_wos if wo["completed_on_time"] == 1)

    scheduled_due_wos = [
        wo
        for wo in non_excluded_wos
        if parse_utc(wo["due_at"]) <= current_time or wo["status"] == config.WO_COMPLETED
    ]
    scheduled_due_count = len(scheduled_due_wos)

    overdue_open_count = sum(
        1
        for wo in non_excluded_wos
        if wo["status"] != config.WO_COMPLETED
        and wo["status"] != config.WO_CANCELLED
        and parse_utc(wo["due_at"]) <= current_time
    )

    on_time_compliance_pct = (
        round((completed_on_time / scheduled_due_count) * 100.0, 2)
        if scheduled_due_count > 0
        else 0.0
    )
    completion_rate_pct = (
        round((completed_total / scheduled_total) * 100.0, 2)
        if scheduled_total > 0
        else 0.0
    )
    overdue_task_rate_pct = (
        round((overdue_open_count / scheduled_due_count) * 100.0, 2)
        if scheduled_due_count > 0
        else 0.0
    )

    cost_row = conn.execute(
        """
        SELECT
            COALESCE(SUM(labour_hours * labour_rate), 0.0) AS labour_cost,
            COALESCE(SUM(parts_cost), 0.0) AS parts_cost,
            COALESCE(SUM(labour_hours * labour_rate + parts_cost), 0.0) AS total_cost
        FROM Cost_Record
        """
    ).fetchone()

    station_rows = conn.execute(
        """
        SELECT m.machine_id, m.name, s.accumulated_hours
        FROM Machine_Master m
        JOIN Station_State s ON s.machine_id = m.machine_id
        WHERE m.active_flag = 1
        ORDER BY m.machine_id ASC
        """
    ).fetchall()

    operating_hours_by_station = {
        row["machine_id"]: round(float(row["accumulated_hours"]), 4)
        for row in station_rows
    }
    total_operating_hours = round(sum(operating_hours_by_station.values()), 4)

    return {
        "pm_on_time_compliance_pct": on_time_compliance_pct,
        "pm_completion_rate_pct": completion_rate_pct,
        "overdue_task_rate_pct": overdue_task_rate_pct,
        "maintenance_cost_total": round(float(cost_row["total_cost"]), 2),
        "labour_cost_total": round(float(cost_row["labour_cost"]), 2),
        "parts_cost_total": round(float(cost_row["parts_cost"]), 2),
        "operating_hours_by_station": operating_hours_by_station,
        "total_operating_hours": total_operating_hours,
        "counts": {
            "scheduled_total": scheduled_total,
            "scheduled_due": scheduled_due_count,
            "completed_total": completed_total,
            "completed_on_time": completed_on_time,
            "overdue_open": overdue_open_count,
            "cancelled_excluded": len(all_wos) - scheduled_total,
        },
    }
