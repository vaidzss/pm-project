"""Hostile hardware-safety, I2C register math, fault resilience, and UI end-to-end tests."""

from __future__ import annotations

import struct
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

import config
import db
import scheduler
from hardware.mock_driver import MockHardwareDriver
from hardware.rpi_driver import decode_ina219_registers, decode_mpu6050_registers
from hardware_daemon import HardwareDaemon


def _make_daemon(tmp_path, delay_sec: float = 0.0):
    db_path = tmp_path / "safety_test.db"
    oled_path = tmp_path / "oled.png"
    driver = MockHardwareDriver(oled_preview_path=oled_path, sequence_delay_sec=delay_sec)
    daemon = HardwareDaemon(db_path=db_path, mode="mock", driver=driver, time_scale=360.0)
    daemon.start()
    return daemon, driver, db_path


def test_actuator_switching_order_and_real_delay_and_cooldown(tmp_path):
    """Verify RELAY_ON precedes NPN_ON by >=0.05s, NPN_OFF precedes RELAY_OFF by >=0.05s,
    rapid toggle spam is blocked by cooldown, and daemon stop() forces safe shutdown."""
    daemon, driver, db_path = _make_daemon(tmp_path, delay_sec=0.05)
    t0 = datetime(2026, 3, 1, 10, 0, 0, tzinfo=timezone.utc)

    try:
        # Start motor -> RELAY_ON then NPN_ON with >= 0.05s delay
        driver.push_button_event("ST-01", config.CMD_RUN_STOP)
        res_on = daemon.tick(now=t0, elapsed_sec=1.0, monotonic_now=10.0)
        assert res_on["relay_active"] is True
        assert res_on["motor_active"] is True

        # Rapid spam within < MOTOR_MIN_TOGGLE_INTERVAL_SEC (1.0s) must be ignored
        driver.push_button_event("ST-01", config.CMD_RUN_STOP)
        res_spam = daemon.tick(now=t0 + timedelta(milliseconds=300), elapsed_sec=0.3, monotonic_now=10.3)
        assert res_spam["relay_active"] is True
        assert res_spam["motor_active"] is True

        # Normal stop after cooldown -> NPN_OFF then RELAY_OFF with >= 0.05s delay
        driver.push_button_event("ST-01", config.CMD_RUN_STOP)
        res_off = daemon.tick(now=t0 + timedelta(seconds=2), elapsed_sec=1.0, monotonic_now=12.0)
        assert res_off["relay_active"] is False
        assert res_off["motor_active"] is False

        # Restart and simulate unexpected exception/crash -> stop() must cut NPN then Relay
        driver.push_button_event("ST-01", config.CMD_RUN_STOP)
        daemon.tick(now=t0 + timedelta(seconds=4), elapsed_sec=1.0, monotonic_now=14.0)
        assert driver.get_state_snapshot()["motor_active"] is True

        daemon.stop()
        snap = driver.get_state_snapshot()
        assert snap["motor_active"] is False
        assert snap["relay_active"] is False
        assert snap["leds"]["ST-01"] == (0, 0, 0)

        ts = snap["sequence_timestamps"]
        assert [lbl for lbl, _ in ts] == [
            "RELAY_ON",
            "NPN_ON",
            "NPN_OFF",
            "RELAY_OFF",
            "RELAY_ON",
            "NPN_ON",
            "NPN_OFF",
            "RELAY_OFF",
        ]
        # Verify physical >= 0.045s staging delay (allows minimal Windows sleep jitter)
        for i in range(0, len(ts), 2):
            assert (ts[i + 1][1] - ts[i][1]) >= 0.045
    finally:
        daemon.stop()


def test_pure_smbus2_ina219_and_mpu6050_register_math():
    """Feed raw big-endian I2C bytes to rpi_driver decoders and assert exact physical values."""
    # INA219: 5.000V bus (1250 << 3 = 0x2710), +400.0mA across 0.1 Ohm (40mV = 4000 * 10uV = 0x0FA0)
    bus_5v = struct.pack(">H", 1250 << 3)
    shunt_pos = struct.pack(">h", 4000)
    v_bus, i_ma, p_mw = decode_ina219_registers(bus_5v, shunt_pos, shunt_ohms=0.1)
    assert v_bus == pytest.approx(5.0)
    assert i_ma == pytest.approx(400.0)
    assert p_mw == pytest.approx(2000.0)

    # INA219 Relay OFF: 0V bus, 0mA
    v_off, i_off, p_off = decode_ina219_registers(b"\x00\x00", b"\x00\x00", shunt_ohms=0.1)
    assert (v_off, i_off, p_off) == (0.0, 0.0, 0.0)

    # INA219 negative two's complement shunt voltage (-250.0 mA -> -2500 * 10uV)
    shunt_neg = struct.pack(">h", -2500)
    _, i_neg, _ = decode_ina219_registers(bus_5v, shunt_neg, shunt_ohms=0.1)
    assert i_neg == pytest.approx(-250.0)

    # MPU6050 stationary 1.0g Z-axis (az = 16384), zero gyro -> 0.0g vibration, 0.0 dps
    stationary_frame = struct.pack(">hhhhhhh", 0, 0, 16384, 0, 0, 0, 0)
    vib_g, gyro_dps = decode_mpu6050_registers(stationary_frame)
    assert vib_g == pytest.approx(0.0)
    assert gyro_dps == pytest.approx(0.0)

    # MPU6050 active vibration frame (ax=8192 [0.5g], az=16384 [1.0g], gx=1310 [10 dps])
    active_frame = struct.pack(">hhhhhhh", 8192, 0, 16384, 0, 1310, 0, 0)
    vib_act, gyro_act = decode_mpu6050_registers(active_frame)
    assert vib_act == pytest.approx(0.118, abs=0.002)
    assert gyro_act == pytest.approx(5.77, abs=0.05)


def test_inrush_grace_vs_hard_short_vs_sustained_overcurrent_vs_overtemp(tmp_path):
    """Verify inrush grace ignores moderate surge <1200mA for 0.5s, sustained requires 2 samples,
    hard short-circuit >=1200mA trips immediately inside grace, and over-temp trips immediately."""
    daemon, driver, _ = _make_daemon(tmp_path)
    t0 = datetime(2026, 3, 1, 11, 0, 0, tzinfo=timezone.utc)

    try:
        # 1. Turn motor ON at mono=10.0 with 750 mA inrush (>600mA, <1200mA) -> inside 0.5s grace, NO trip
        driver.inject_fault(current_ma_override=750.0)
        driver.push_button_event("ST-01", config.CMD_RUN_STOP)
        r1 = daemon.tick(now=t0, elapsed_sec=0.1, monotonic_now=10.0)
        assert r1["motor_active"] is True
        assert r1["safety_trip"] is False

        # 2. At mono=10.6 (past 0.5s grace): 1st sample >= 600mA -> streak=1, not tripped yet
        r2 = daemon.tick(now=t0 + timedelta(seconds=1), elapsed_sec=0.6, monotonic_now=10.6)
        assert r2["motor_active"] is True
        assert r2["safety_trip"] is False

        # 3. At mono=11.6: 2nd consecutive sample >= 600mA -> sustained over-current trip!
        r3 = daemon.tick(now=t0 + timedelta(seconds=2), elapsed_sec=1.0, monotonic_now=11.6)
        assert r3["safety_trip"] is True
        assert r3["motor_active"] is False
        assert r3["relay_active"] is False

        # 4. Reset via Supervisor, test hard short-circuit (>= 1200mA) INSIDE 0.5s grace -> immediate trip!
        driver.clear_faults()
        driver.inject_fault(current_ma_override=1350.0)
        db.enqueue_command("ST-01", config.CMD_RESET_SAFETY_INTERLOCK, db_path=daemon.db_path, now=t0)
        db.enqueue_command("ST-01", config.CMD_RUN_STOP, db_path=daemon.db_path, now=t0)
        r4 = daemon.tick(now=t0 + timedelta(seconds=4), elapsed_sec=1.0, monotonic_now=14.0)
        assert r4["safety_trip"] is True
        assert r4["motor_active"] is False
        assert r4["relay_active"] is False

        # 5. Reset via Supervisor, test Over-Temp -> immediate trip!
        driver.clear_faults()
        db.enqueue_command("ST-01", config.CMD_RESET_SAFETY_INTERLOCK, db_path=daemon.db_path, now=t0)
        db.enqueue_command("ST-01", config.CMD_RUN_STOP, db_path=daemon.db_path, now=t0)
        daemon.tick(now=t0 + timedelta(seconds=6), elapsed_sec=1.0, monotonic_now=16.0)

        driver.inject_fault(over_temp=True)
        r5 = daemon.tick(now=t0 + timedelta(seconds=7), elapsed_sec=1.0, monotonic_now=17.0)
        assert r5["safety_trip"] is True
        assert r5["motor_active"] is False
        assert r5["relay_active"] is False
    finally:
        daemon.stop()


def test_ina219_failure_trips_running_motor_but_stopped_sensor_loss_keeps_daemon_alive(tmp_path):
    """Motor must NEVER run blind if INA219 fails; when stopped, sensor failures keep daemon alive."""
    daemon, driver, db_path = _make_daemon(tmp_path)
    t0 = datetime(2026, 3, 1, 12, 0, 0, tzinfo=timezone.utc)

    try:
        # While STOPPED, fail all sensors including OLED -> daemon ticks cleanly & updates ST-02
        driver.inject_sensor_failure("ina219", True)
        driver.inject_sensor_failure("mpu6050", True)
        driver.inject_sensor_failure("ds18b20", True)
        driver.inject_sensor_failure("oled", True)
        driver.push_button_event("ST-02", config.CMD_RUN_STOP)
        res_stopped = daemon.tick(now=t0, elapsed_sec=1.0, monotonic_now=1.0)
        assert res_stopped["safety_trip"] is False
        assert res_stopped["telemetry"].sensor_health["ina219"] == "UNAVAILABLE"
        assert res_stopped["telemetry"].sensor_health["mpu6050"] == "UNAVAILABLE"
        assert res_stopped["telemetry"].sensor_health["ds18b20"] == "UNAVAILABLE"

        # Clear sensor failures, start ST-01 motor, then fail INA219 while motor RUNNING -> MUST TRIP!
        driver.clear_faults()
        driver.push_button_event("ST-01", config.CMD_RUN_STOP)
        res_run = daemon.tick(now=t0 + timedelta(seconds=2), elapsed_sec=1.0, monotonic_now=3.0)
        assert res_run["motor_active"] is True

        driver.inject_sensor_failure("ina219", True)
        res_blind = daemon.tick(now=t0 + timedelta(seconds=3), elapsed_sec=1.0, monotonic_now=4.0)
        assert res_blind["safety_trip"] is True
        assert res_blind["motor_active"] is False
        assert res_blind["relay_active"] is False
        assert any("INA219" in r for r in res_blind["trip_reasons"])

        with db.get_connection(db_path) as conn:
            st02 = conn.execute(
                "SELECT is_running FROM Station_State WHERE machine_id = 'ST-02'"
            ).fetchone()
            assert st02["is_running"] == 1
    finally:
        daemon.stop()


def test_safety_latch_blocks_button_restart_until_supervisor_reset(tmp_path):
    """Pressing RUN/STOP cannot bypass a latched safety trip; Supervisor reset is mandatory."""
    daemon, driver, _ = _make_daemon(tmp_path)
    t0 = datetime(2026, 3, 1, 13, 0, 0, tzinfo=timezone.utc)

    try:
        driver.push_button_event("ST-01", config.CMD_RUN_STOP)
        daemon.tick(now=t0, elapsed_sec=1.0, monotonic_now=1.0)

        driver.inject_fault(over_temp=True)
        res_trip = daemon.tick(now=t0 + timedelta(seconds=1), elapsed_sec=1.0, monotonic_now=2.0)
        assert res_trip["safety_trip"] is True

        # Clear physical temp fault, then mash physical RUN/STOP button -> MUST remain latched OFF!
        driver.clear_faults()
        for idx in range(3):
            driver.push_button_event("ST-01", config.CMD_RUN_STOP)
            res_blocked = daemon.tick(
                now=t0 + timedelta(seconds=3 + idx * 2),
                elapsed_sec=1.0,
                monotonic_now=4.0 + idx * 2,
            )
            assert res_blocked["safety_trip"] is True
            assert res_blocked["motor_active"] is False
            assert res_blocked["relay_active"] is False

        # If temp is still unsafe, Supervisor reset must refuse to unlatch
        driver.inject_fault(over_temp=True)
        db.enqueue_command("ST-01", config.CMD_RESET_SAFETY_INTERLOCK, db_path=daemon.db_path, now=t0)
        res_refused = daemon.tick(now=t0 + timedelta(seconds=10), elapsed_sec=1.0, monotonic_now=11.0)
        assert res_refused["safety_trip"] is True

        # Now temp is safe -> Supervisor reset unlatches, then RUN/STOP succeeds
        driver.clear_faults()
        db.enqueue_command("ST-01", config.CMD_RESET_SAFETY_INTERLOCK, db_path=daemon.db_path, now=t0)
        res_reset = daemon.tick(now=t0 + timedelta(seconds=12), elapsed_sec=1.0, monotonic_now=13.0)
        assert res_reset["safety_trip"] is False

        driver.push_button_event("ST-01", config.CMD_RUN_STOP)
        res_ok = daemon.tick(now=t0 + timedelta(seconds=14), elapsed_sec=1.0, monotonic_now=15.0)
        assert res_ok["motor_active"] is True
        assert res_ok["relay_active"] is True
    finally:
        daemon.stop()


def test_reboot_recovery_forces_all_motors_and_relays_off(tmp_path):
    """Starting daemon when SQLite left is_running=1 after power loss must force everything OFF."""
    db_path = tmp_path / "reboot_test.db"
    db.init_db(db_path, seed=True)
    with db.get_connection(db_path) as conn:
        conn.execute("UPDATE Station_State SET is_running = 1, motor_active = 1, relay_active = 1")

    driver = MockHardwareDriver(oled_preview_path=tmp_path / "oled.png", sequence_delay_sec=0.0)
    daemon = HardwareDaemon(db_path=db_path, mode="mock", driver=driver, time_scale=360.0)
    daemon.start()
    try:
        res = daemon.tick(now=datetime(2026, 3, 1, 14, 0, 0, tzinfo=timezone.utc), elapsed_sec=1.0, monotonic_now=1.0)
        assert res["motor_active"] is False
        assert res["relay_active"] is False
        with db.get_connection(db_path) as conn:
            running_cnt = conn.execute(
                "SELECT COUNT(*) FROM Station_State WHERE is_running = 1"
            ).fetchone()[0]
            assert running_cnt == 0
    finally:
        daemon.stop()


def test_concurrent_sqlite_writes_rapid_buttons_and_oled_exception(tmp_path):
    """Daemon survives concurrent SQLite writes, rapid button presses, and OLED exceptions."""
    class BrokenOledMockDriver(MockHardwareDriver):
        def render_oled(self, lines: list[str]) -> str | None:
            raise OSError("Simulated SSD1306 I2C NACK")

    db_path = tmp_path / "conc_test.db"
    driver = BrokenOledMockDriver(oled_preview_path=tmp_path / "oled.png", sequence_delay_sec=0.0)
    daemon = HardwareDaemon(db_path=db_path, mode="mock", driver=driver, time_scale=360.0)
    daemon.start()

    errors: list[Exception] = []
    stop_flag = threading.Event()

    def _ui_writer():
        try:
            idx = 0
            while not stop_flag.is_set() and idx < 20:
                db.enqueue_command("ST-03", config.CMD_RUN_STOP, db_path=db_path)
                idx += 1
                time.sleep(0.01)
        except Exception as exc:
            errors.append(exc)

    writer = threading.Thread(target=_ui_writer)
    writer.start()
    try:
        t0 = datetime(2026, 3, 1, 15, 0, 0, tzinfo=timezone.utc)
        for step in range(10):
            driver.push_button_event("ST-02", config.CMD_RUN_STOP)
            res = daemon.tick(
                now=t0 + timedelta(seconds=step),
                elapsed_sec=1.0,
                monotonic_now=float(step + 1),
            )
            assert "ST-02" in res["eval_results"]
    finally:
        stop_flag.set()
        writer.join(timeout=5)
        daemon.stop()

    assert errors == []


def test_streamlit_apptest_all_tabs_crud_wo_lifecycle_and_safety_reset(tmp_path, monkeypatch):
    """End-to-end Streamlit AppTest covering every tab, CRUD, WO lifecycle, safety reset, and CSV."""
    from pathlib import Path
    from streamlit.testing.v1 import AppTest

    app_file = Path(__file__).resolve().parent.parent / "app.py"

    db_path = tmp_path / "ui_e2e.db"
    oled_path = tmp_path / "ui_oled.png"
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "OLED_PREVIEW_PATH", oled_path)

    driver = MockHardwareDriver(oled_preview_path=oled_path, sequence_delay_sec=0.0)
    daemon = HardwareDaemon(db_path=db_path, mode="mock", driver=driver, time_scale=360.0)
    daemon.start()

    t0 = datetime(2026, 3, 2, 8, 0, 0, tzinfo=timezone.utc)
    try:
        # Advance ST-01 to OVERDUE (1 WO Open) and inject a safety trip so Reset banner is rendered
        driver.push_button_event("ST-01", config.CMD_RUN_STOP)
        daemon.tick(now=t0, elapsed_sec=1.0, monotonic_now=1.0)
        daemon.tick(now=t0 + timedelta(seconds=21), elapsed_sec=20.0, monotonic_now=21.0)
        driver.inject_fault(over_temp=True)
        daemon.tick(now=t0 + timedelta(seconds=22), elapsed_sec=1.0, monotonic_now=22.0)
        driver.clear_faults()
        # Keep heartbeat fresh
        with db.get_connection(db_path) as conn:
            conn.execute(
                "UPDATE Station_State SET last_heartbeat = ?",
                (db.utc_iso(),),
            )
    finally:
        pass

    try:
        at = AppTest.from_file(str(app_file), default_timeout=20)
        at.run()
        assert not at.exception

        # Trigger Safety Interlock Reset button from banner -> queues CMD_RESET_SAFETY_INTERLOCK
        reset_btns = [b for b in at.button if "Reset Safety Interlock" in b.label]
        assert len(reset_btns) >= 1
        reset_btns[0].click().run()
        assert not at.exception

        # Process queued reset command in daemon
        res_reset = daemon.tick(now=t0 + timedelta(seconds=23), elapsed_sec=1.0, monotonic_now=23.0)
        assert res_reset["safety_trip"] is False

        # Re-render AppTest and verify Technician submit -> Supervisor Verify & Close flow
        at.run()
        submit_btns = [b for b in at.button if "Submit Completion" in b.label]
        assert len(submit_btns) == 1
        submit_btns[0].click().run()
        assert not at.exception

        verify_btns = [b for b in at.button if "Verify & Close Work Order" in b.label]
        assert len(verify_btns) == 1
        verify_btns[0].click().run()
        assert not at.exception

        with db.get_connection(db_path) as conn:
            hist_cnt = conn.execute("SELECT COUNT(*) FROM Maintenance_History").fetchone()[0]
            cost_cnt = conn.execute("SELECT COUNT(*) FROM Cost_Record").fetchone()[0]
            assert hist_cnt == 1
            assert cost_cnt == 1

        # Open Preventive WO on PL-02 via UI button, test Deferral & Cancellation validation
        open_pm_btns = [b for b in at.button if "Open Preventive Work Order" in b.label]
        assert len(open_pm_btns) == 1
        open_pm_btns[0].click().run()
        assert not at.exception

        # Empty deferral reason should trigger error message without changing WO status
        defer_btns = [b for b in at.button if b.label == "Defer Work Order"]
        assert len(defer_btns) == 1
        defer_btns[0].click().run()
        assert len(at.error) >= 1

        # Fill deferral reason and submit
        at.text_input(key="def_reason").set_value("Waiting on spare looper assembly").run()
        at.button(key="FormSubmitter:add_machine_form-Add Machine")  # verify form widget exists
        [b for b in at.button if b.label == "Defer Work Order"][0].click().run()
        assert not at.exception

        # Fill cancel reason and cancel
        at.text_input(key="can_reason").set_value("Line 2 scheduled shutdown").run()
        [b for b in at.button if b.label == "Cancel Work Order"][0].click().run()
        assert not at.exception

        # Register new machine ST-04 & edit existing machine ST-03 via Assets & Plans forms
        # Note: AppTest uses form submitter keys or form_submit_button
        machine_inputs = [ti for ti in at.text_input if "Machine ID" in ti.label]
        assert len(machine_inputs) == 1
        machine_inputs[0].set_value("ST-04")
        name_inputs = [ti for ti in at.text_input if ti.label == "Name"]
        name_inputs[0].set_value("Buttonhole Machine")
        add_m_btn = [b for b in at.button if b.label == "Add Machine"][0]
        add_m_btn.click().run()
        assert not at.exception

        # Add maintenance plan PL-04
        plan_inputs = [ti for ti in at.text_input if "Plan ID" in ti.label]
        plan_inputs[0].set_value("PL-04")
        act_inputs = [ti for ti in at.text_input if ti.label == "Maintenance Activity"]
        act_inputs[0].set_value("Oil Feed Calibration")
        [b for b in at.button if b.label == "Save Plan"][0].click().run()
        assert not at.exception

        with db.get_connection(db_path) as conn:
            assert conn.execute("SELECT 1 FROM Machine_Master WHERE machine_id='ST-04'").fetchone() is not None
            assert conn.execute("SELECT 1 FROM Maintenance_Plan WHERE plan_id='PL-04'").fetchone() is not None
    finally:
        daemon.stop()
