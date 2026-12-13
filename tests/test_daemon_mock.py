"""Integration tests running HardwareDaemon end-to-end in mock mode."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
import db
from hardware.mock_driver import MockHardwareDriver
from hardware_daemon import HardwareDaemon


@pytest.fixture
def mock_daemon(tmp_path):
    db_path = tmp_path / "daemon_test.db"
    oled_path = tmp_path / "oled.png"
    driver = MockHardwareDriver(oled_preview_path=oled_path, sequence_delay_sec=0.0)
    daemon = HardwareDaemon(
        db_path=db_path,
        mode="mock",
        driver=driver,
        time_scale=360.0,
    )
    daemon.start()
    yield daemon, driver, db_path, oled_path
    daemon.stop()


def test_daemon_mock_lifecycle_button_commands_oled_and_safety_interlock(mock_daemon):
    daemon, driver, db_path, oled_path = mock_daemon
    t0 = datetime(2026, 2, 1, 9, 0, 0, tzinfo=timezone.utc)

    # Tick 0: idle -> relay OFF, motor OFF, INA219 ~0V / 0mA (normal idle), OLED rendered
    res0 = daemon.tick(now=t0, elapsed_sec=1.0, monotonic_now=1.0)
    assert res0["relay_active"] is False
    assert res0["motor_active"] is False
    assert res0["telemetry"].bus_voltage_v == 0.0
    assert res0["telemetry"].current_ma == 0.0
    assert res0["telemetry"].sensor_health["ina219"] == "OK (Relay Off)"
    assert oled_path.exists()
    assert len(res0["oled_lines"]) >= 4

    # Enqueue RUN/STOP for ST-01 (motor station) via DB Command Queue
    db.enqueue_command("ST-01", config.CMD_RUN_STOP, db_path=db_path, now=t0)
    res1 = daemon.tick(now=t0 + timedelta(seconds=1), elapsed_sec=1.0, monotonic_now=2.0)

    # Mandatory Relay-first -> NPN-second sequence verified
    assert res1["relay_active"] is True
    assert res1["motor_active"] is True
    assert driver.get_state_snapshot()["sequence_log"][:2] == ["RELAY_ON", "NPN_ON"]
    assert res1["telemetry"].bus_voltage_v > 4.5
    assert res1["telemetry"].current_ma > 100.0

    # Inject over-temperature fault -> safety interlock must trip NPN OFF first, then Relay OFF
    db.enqueue_command("ST-01", config.CMD_INJECT_OVER_TEMP, db_path=db_path, now=t0)
    res_temp = daemon.tick(now=t0 + timedelta(seconds=2), elapsed_sec=1.0, monotonic_now=3.0)
    assert res_temp["safety_trip"] is True
    assert res_temp["motor_active"] is False
    assert res_temp["relay_active"] is False
    seq = driver.get_state_snapshot()["sequence_log"]
    assert seq[-2:] == ["NPN_OFF", "RELAY_OFF"]

    # Clear fault + Supervisor safety reset + restart -> motor resumes cleanly
    db.enqueue_command("ST-01", config.CMD_CLEAR_FAULTS, db_path=db_path, now=t0)
    db.enqueue_command("ST-01", config.CMD_RESET_SAFETY_INTERLOCK, db_path=db_path, now=t0)
    db.enqueue_command("ST-01", config.CMD_RUN_STOP, db_path=db_path, now=t0)
    res_clear = daemon.tick(now=t0 + timedelta(seconds=3), elapsed_sec=1.0, monotonic_now=5.0)
    assert res_clear["safety_trip"] is False
    assert res_clear["relay_active"] is True
    assert res_clear["motor_active"] is True

    # Inject over-current fault -> safety interlock must also trip NPN OFF + Relay OFF
    db.enqueue_command("ST-01", config.CMD_INJECT_OVER_CURRENT, db_path=db_path, now=t0)
    res_cur = daemon.tick(now=t0 + timedelta(seconds=4), elapsed_sec=1.0, monotonic_now=6.0)
    assert res_cur["safety_trip"] is True
    assert res_cur["motor_active"] is False
    assert res_cur["relay_active"] is False

    # Clear fault, reset safety interlock, restart, and advance 18s (total ~20s at 360x -> 2.0h) -> OVERDUE
    db.enqueue_command("ST-01", config.CMD_CLEAR_FAULTS, db_path=db_path, now=t0)
    db.enqueue_command("ST-01", config.CMD_RESET_SAFETY_INTERLOCK, db_path=db_path, now=t0)
    db.enqueue_command("ST-01", config.CMD_RUN_STOP, db_path=db_path, now=t0)
    res_od = daemon.tick(now=t0 + timedelta(seconds=22), elapsed_sec=18.0, monotonic_now=24.0)
    assert res_od["eval_results"]["ST-01"]["status"] == config.STATUS_OVERDUE
    assert driver.get_state_snapshot()["leds"]["ST-01"] == (1, 0, 0)

    # Simulate physical DONE button -> WO Awaiting Verification, LED Blue (0, 0, 1)
    driver.push_button_event("ST-01", config.CMD_DONE)
    res_done = daemon.tick(now=t0 + timedelta(seconds=23), elapsed_sec=1.0, monotonic_now=25.0)
    assert res_done["eval_results"]["ST-01"]["status"] == config.STATUS_AWAITING_VERIFICATION
    assert driver.get_state_snapshot()["leds"]["ST-01"] == (0, 0, 1)

    with db.get_connection(db_path) as conn:
        telemetry_count = conn.execute("SELECT COUNT(*) FROM Sensor_Telemetry").fetchone()[0]
        assert telemetry_count >= 6
        hb = conn.execute(
            "SELECT last_heartbeat FROM Station_State WHERE machine_id = 'ST-01'"
        ).fetchone()["last_heartbeat"]
        assert hb is not None
