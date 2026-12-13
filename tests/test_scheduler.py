"""Unit tests for deterministic PM scheduling, verification gate, deferrals, and KPIs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
import db
import scheduler


@pytest.fixture
def temp_db(tmp_path):
    db_path = tmp_path / "test_pm.db"
    base_time = datetime(2026, 1, 1, 8, 0, 0, tzinfo=timezone.utc)
    with db.get_connection(db_path) as conn:
        conn.executescript(db.SCHEMA_SQL)
        db.seed_initial_data(conn, now=base_time)
    return db_path, base_time


def test_start_stop_runtime_accumulation(temp_db):
    db_path, t0 = temp_db
    with db.get_connection(db_path) as conn:
        # Initially stopped -> accumulating does nothing
        delta0 = scheduler.accumulate_runtime(conn, "ST-01", 10.0, time_scale=360.0, now=t0)
        assert delta0 == 0.0

        # Toggle RUN -> starts accumulating
        running = scheduler.toggle_run_stop(conn, "ST-01", now=t0)
        assert running is True

        # 5 real seconds at 360x = 1800 sim seconds = 0.50 sim hours
        delta1 = scheduler.accumulate_runtime(
            conn, "ST-01", 5.0, time_scale=360.0, now=t0 + timedelta(seconds=5)
        )
        assert delta1 == pytest.approx(0.5)

        # Toggle STOP -> pauses and persists runtime
        running_after = scheduler.toggle_run_stop(
            conn, "ST-01", now=t0 + timedelta(seconds=5)
        )
        assert running_after is False

        delta2 = scheduler.accumulate_runtime(
            conn, "ST-01", 10.0, time_scale=360.0, now=t0 + timedelta(seconds=15)
        )
        assert delta2 == 0.0

        row = conn.execute(
            "SELECT is_running, accumulated_hours FROM Station_State WHERE machine_id = 'ST-01'"
        ).fetchone()
        assert row["is_running"] == 0
        assert row["accumulated_hours"] == pytest.approx(0.5)


def test_due_soon_yellow_and_overdue_red_no_duplicate_work_orders(temp_db):
    db_path, t0 = temp_db
    with db.get_connection(db_path) as conn:
        # ST-01 plan PL-01 has hour_interval = 2.0, warning_threshold = 0.75 (due_soon at 1.5h)
        scheduler.toggle_run_stop(conn, "ST-01", now=t0)
        scheduler.accumulate_runtime(conn, "ST-01", 15.0, time_scale=360.0, now=t0 + timedelta(seconds=15))  # 1.5h
        res_due = scheduler.evaluate_station(conn, "ST-01", now=t0 + timedelta(seconds=15))
        assert res_due["status"] == config.STATUS_DUE_SOON
        assert res_due["led"] == (1, 1, 0)
        assert res_due["created_work_orders"] == []

        # Advance to 2.0h -> OVERDUE, Red LED, exactly ONE Work Order created
        scheduler.accumulate_runtime(conn, "ST-01", 5.0, time_scale=360.0, now=t0 + timedelta(seconds=20))
        res_od1 = scheduler.evaluate_station(conn, "ST-01", now=t0 + timedelta(seconds=20))
        assert res_od1["status"] == config.STATUS_OVERDUE
        assert res_od1["led"] == (1, 0, 0)
        assert len(res_od1["created_work_orders"]) == 1

        # Subsequent ticks must NOT create duplicate Work Orders
        for step in range(1, 5):
            scheduler.accumulate_runtime(
                conn, "ST-01", 1.0, time_scale=360.0, now=t0 + timedelta(seconds=20 + step)
            )
            res_od_next = scheduler.evaluate_station(conn, "ST-01", now=t0 + timedelta(seconds=20 + step))
            assert res_od_next["created_work_orders"] == []

        wo_count = conn.execute(
            "SELECT COUNT(*) FROM Work_Order WHERE plan_id = 'PL-01'"
        ).fetchone()[0]
        assert wo_count == 1


def test_calendar_interval_triggers_overdue_first_on_st03(temp_db):
    db_path, t0 = temp_db
    with db.get_connection(db_path) as conn:
        # ST-03 has hour_interval=4.0 AND day_interval=7.0; 0 hours run, 7 days elapsed
        t_7d = t0 + timedelta(days=7)
        res = scheduler.evaluate_station(conn, "ST-03", now=t_7d)
        assert res["status"] == config.STATUS_OVERDUE
        assert res["led"] == (1, 0, 0)
        assert len(res["created_work_orders"]) == 1


def test_done_button_and_supervisor_verification_gate(temp_db):
    db_path, t0 = temp_db
    with db.get_connection(db_path) as conn:
        scheduler.toggle_run_stop(conn, "ST-01", now=t0)
        scheduler.accumulate_runtime(conn, "ST-01", 20.0, time_scale=360.0, now=t0 + timedelta(seconds=20))  # 2.0h
        res_od = scheduler.evaluate_station(conn, "ST-01", now=t0 + timedelta(seconds=20))
        wo_id = res_od["created_work_orders"][0]

        # Technician assigns & submits DONE -> Awaiting Verification, Blue LED, clock NOT reset!
        scheduler.assign_work_order(conn, wo_id, "TECH-01", now=t0 + timedelta(seconds=21))
        plan_before = conn.execute(
            "SELECT last_service_date, hours_at_last_service FROM Maintenance_Plan WHERE plan_id = 'PL-01'"
        ).fetchone()
        assert plan_before["hours_at_last_service"] == pytest.approx(0.0)
        assert plan_before["last_service_date"] == db.utc_iso(t0)

        done_ids = scheduler.submit_done(conn, "ST-01", now=t0 + timedelta(seconds=22))
        assert done_ids == [wo_id]

        wo_await = conn.execute(
            "SELECT status FROM Work_Order WHERE work_order_id = ?", (wo_id,)
        ).fetchone()
        assert wo_await["status"] == config.WO_AWAITING_VERIFICATION

        st_await = conn.execute(
            "SELECT status, led_r, led_g, led_b FROM Station_State WHERE machine_id = 'ST-01'"
        ).fetchone()
        assert st_await["status"] == config.STATUS_AWAITING_VERIFICATION
        assert (st_await["led_r"], st_await["led_g"], st_await["led_b"]) == (0, 0, 1)

        # Verify plan clock STILL NOT reset!
        plan_mid = conn.execute(
            "SELECT last_service_date, hours_at_last_service FROM Maintenance_Plan WHERE plan_id = 'PL-01'"
        ).fetchone()
        assert plan_mid["hours_at_last_service"] == pytest.approx(0.0)
        assert plan_mid["last_service_date"] == db.utc_iso(t0)

        # Technician cannot approve verification gate
        with pytest.raises(scheduler.SchedulerError):
            scheduler.verify_and_approve_work_order(
                conn,
                wo_id,
                verified_by="Alex Rivera",
                work_done="Lubricated hook",
                verifier_role="Technician",
                now=t0 + timedelta(seconds=25),
            )

        # Supervisor approves -> closes WO, writes History + Cost, resets clock, LED -> Green
        t_verify = t0 + timedelta(seconds=30)
        verify_res = scheduler.verify_and_approve_work_order(
            conn,
            wo_id,
            verified_by="Jordan Vance",
            work_done="Lubricated rotary hook and feed-dog linkage",
            labour_hours=0.5,
            labour_rate=40.0,
            parts_cost=10.0,
            verifier_role="Supervisor",
            now=t_verify,
        )
        assert verify_res["station_status"] == config.STATUS_NORMAL
        assert verify_res["led"] == (0, 1, 0)
        assert verify_res["total_cost"] == pytest.approx(30.0)
        # Completed after due_at (t0+20s < t0+30s) -> late completion
        assert verify_res["was_on_time"] is False

        plan_after = conn.execute(
            "SELECT last_service_date, hours_at_last_service FROM Maintenance_Plan WHERE plan_id = 'PL-01'"
        ).fetchone()
        assert plan_after["hours_at_last_service"] == pytest.approx(2.0)
        assert plan_after["last_service_date"] == db.utc_iso(t_verify)

        hist_row = conn.execute(
            "SELECT * FROM Maintenance_History WHERE work_order_id = ?", (wo_id,)
        ).fetchone()
        assert hist_row is not None
        assert hist_row["verified_by"] == "Jordan Vance"
        assert hist_row["was_on_time"] == 0

        cost_row = conn.execute(
            "SELECT * FROM Cost_Record WHERE work_order_id = ?", (wo_id,)
        ).fetchone()
        assert cost_row["total_cost"] == pytest.approx(30.0)

        # Late completion increases Completion Rate to 100%, On-Time Compliance stays 0%
        kpis = scheduler.calculate_kpis(conn, now=t_verify)
        assert kpis["pm_completion_rate_pct"] == pytest.approx(100.0)
        assert kpis["pm_on_time_compliance_pct"] == pytest.approx(0.0)
        assert kpis["maintenance_cost_total"] == pytest.approx(30.0)


def test_early_on_time_completion_kpi(temp_db):
    db_path, t0 = temp_db
    with db.get_connection(db_path) as conn:
        # Run ST-01 into DUE_SOON (1.6h) and submit early preventive DONE
        scheduler.toggle_run_stop(conn, "ST-01", now=t0)
        scheduler.accumulate_runtime(conn, "ST-01", 16.0, time_scale=360.0, now=t0 + timedelta(seconds=16))
        done_ids = scheduler.submit_done(conn, "ST-01", now=t0 + timedelta(seconds=16))
        assert len(done_ids) == 1

        # Verify immediately -> before projected due_at -> on time!
        res = scheduler.verify_and_approve_work_order(
            conn,
            done_ids[0],
            verified_by="Jordan Vance",
            work_done="Early preventive lubrication",
            labour_hours=0.25,
            labour_rate=20.0,
            parts_cost=5.0,
            verifier_role="Supervisor",
            now=t0 + timedelta(seconds=16),
        )
        assert res["was_on_time"] is True
        kpis = scheduler.calculate_kpis(conn, now=t0 + timedelta(seconds=16))
        assert kpis["pm_on_time_compliance_pct"] == pytest.approx(100.0)
        assert kpis["pm_completion_rate_pct"] == pytest.approx(100.0)
        assert kpis["overdue_task_rate_pct"] == pytest.approx(0.0)


def test_deferral_and_authorized_cancellation(temp_db):
    db_path, t0 = temp_db
    with db.get_connection(db_path) as conn:
        # Trigger overdue on ST-02 (3.0h)
        scheduler.toggle_run_stop(conn, "ST-02", now=t0)
        scheduler.accumulate_runtime(conn, "ST-02", 30.0, time_scale=360.0, now=t0 + timedelta(seconds=30))
        res_od = scheduler.evaluate_station(conn, "ST-02", now=t0 + timedelta(seconds=30))
        wo_id = res_od["created_work_orders"][0]
        original_due = conn.execute(
            "SELECT due_at FROM Work_Order WHERE work_order_id = ?", (wo_id,)
        ).fetchone()["due_at"]

        # Missing reason must fail
        with pytest.raises(scheduler.SchedulerError):
            scheduler.defer_work_order(
                conn,
                wo_id,
                deferred_by="Jordan Vance",
                deferral_reason="",
                revised_due_date=t0 + timedelta(days=1),
            )

        revised = t0 + timedelta(days=2)
        scheduler.defer_work_order(
            conn,
            wo_id,
            deferred_by="Jordan Vance",
            deferral_reason="Awaiting replacement looper blades",
            revised_due_date=revised,
            authorizer_role="Supervisor",
            now=t0 + timedelta(seconds=35),
        )
        wo_def = conn.execute(
            "SELECT status, due_at, deferred_by, deferral_reason, revised_due_date FROM Work_Order WHERE work_order_id = ?",
            (wo_id,),
        ).fetchone()
        assert wo_def["status"] == config.WO_DEFERRED
        assert wo_def["due_at"] == original_due
        assert wo_def["deferred_by"] == "Jordan Vance"
        assert wo_def["revised_due_date"] == db.utc_iso(revised)

        # Authorized cancellation excludes WO from KPI denominators
        scheduler.cancel_work_order(
            conn,
            wo_id,
            cancelled_by="Jordan Vance",
            cancel_reason="Machine decommissioned for line reconfiguration",
            authorizer_role="Supervisor",
            now=t0 + timedelta(seconds=40),
        )
        kpis = scheduler.calculate_kpis(conn, now=t0 + timedelta(seconds=40))
        assert kpis["counts"]["cancelled_excluded"] == 1
        assert kpis["counts"]["scheduled_total"] == 0


def test_stale_heartbeat_detection(temp_db):
    _, t0 = temp_db
    assert scheduler.is_station_stale(None, now=t0) is True
    assert scheduler.is_station_stale(db.utc_iso(t0), now=t0 + timedelta(seconds=5)) is False
    assert scheduler.is_station_stale(db.utc_iso(t0), now=t0 + timedelta(seconds=11)) is True
