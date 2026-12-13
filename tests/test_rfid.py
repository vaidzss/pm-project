"""Tests for RFID-RC522 parsing, registry lookup, debounce, OLED summary, and /api/rfid endpoints."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

import api
import config
import db
from hardware.mock_driver import MockHardwareDriver
from hardware.rpi_driver import parse_rc522_anticollision
from hardware_daemon import HardwareDaemon


def _asgi_request(app, method: str, path: str, body: dict | None = None):
    payload = json.dumps(body).encode("utf-8") if body is not None else b""
    headers = [(b"content-type", b"application/json")] if body is not None else []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8000),
    }

    sent = []

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    async def send(msg):
        sent.append(msg)

    asyncio.run(app(scope, receive, send))
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    raw_body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, raw_body


def test_rc522_anticollision_bcc_and_uid_formatting():
    # E1 ^ E9 ^ 16 ^ 06 = 18
    valid = [0xE1, 0xE9, 0x16, 0x06, 0xE1 ^ 0xE9 ^ 0x16 ^ 0x06]
    assert parse_rc522_anticollision(valid) == "E1:E9:16:06"

    # Bad BCC checksum must be rejected
    bad_bcc = [0xE1, 0xE9, 0x16, 0x06, 0x00]
    assert parse_rc522_anticollision(bad_bcc) is None

    # Short frame must be rejected
    assert parse_rc522_anticollision([0xE1, 0xE9, 0x16]) is None


def test_rfid_registry_seed_lookup_and_unknown_tag(tmp_path):
    db_path = tmp_path / "rfid_reg.db"
    db.init_db(db_path, seed=True)

    with db.get_connection(db_path) as conn:
        found = db.lookup_rfid_tag(conn, "e1e91606")
        assert found is not None
        assert found["tag_uid"] == "E1:E9:16:06"
        assert found["target"] == "ALL"
        assert found["label"] == "Master All-Machines Card"

        # Unknown tag still logs safely as UNKNOWN without crashing
        unk = db.record_rfid_scan(conn, "AA:BB:CC:DD")
        assert unk["known"] is False
        assert unk["target"] == "UNKNOWN"
        assert unk["label"] == "Unregistered Tag"
        assert unk["tag_uid"] == "AA:BB:CC:DD"

        # Register a station-specific tag
        reg = db.register_rfid_tag(conn, "11:22:33:44", "ST-02", "Overlock Operator Card")
        assert reg["target"] == "ST-02"
        rec2 = db.record_rfid_scan(conn, "11:22:33:44")
        assert rec2["known"] is True
        assert rec2["target"] == "ST-02"


def test_daemon_rfid_debounce_beep_and_oled_summary(tmp_path):
    db_path = tmp_path / "rfid_daemon.db"
    oled_path = tmp_path / "rfid_oled.png"
    driver = MockHardwareDriver(oled_preview_path=oled_path, sequence_delay_sec=0.0)
    daemon = HardwareDaemon(db_path=db_path, mode="mock", driver=driver, time_scale=360.0)
    daemon.start()

    t0 = datetime(2026, 4, 1, 10, 0, 0, tzinfo=timezone.utc)
    try:
        # First tap of Master card at mono=10.0 -> logs 1 scan, 1 beep, OLED shows ALL MACHINES SUMMARY
        driver.push_rfid_scan("E1:E9:16:06")
        res1 = daemon.tick(now=t0, elapsed_sec=1.0, monotonic_now=10.0)
        assert len(res1["rfid_scans"]) == 1
        assert res1["rfid_scans"][0]["target"] == "ALL"
        assert driver.get_state_snapshot()["beep_count"] == 1
        assert "ALL MACHINES SUMMARY" in res1["oled_lines"]
        assert any(line.startswith("ST-01") for line in res1["oled_lines"])
        assert any(line.startswith("ST-02") for line in res1["oled_lines"])
        assert any(line.startswith("ST-03") for line in res1["oled_lines"])

        # Rapid duplicate tap at mono=11.0 (< 2.0s debounce) -> ignored, beep count unchanged
        driver.push_rfid_scan("E1:E9:16:06")
        res2 = daemon.tick(now=t0 + timedelta(seconds=1), elapsed_sec=1.0, monotonic_now=11.0)
        assert res2["rfid_scans"] == []
        assert driver.get_state_snapshot()["beep_count"] == 1

        # Tap after >= 2.0s debounce at mono=12.5 via Hardware_Command_Queue -> accepted!
        db.enqueue_command("E1:E9:16:06", config.CMD_SIMULATE_RFID, db_path=db_path, now=t0)
        res3 = daemon.tick(now=t0 + timedelta(seconds=2), elapsed_sec=1.0, monotonic_now=12.5)
        assert len(res3["rfid_scans"]) == 1
        assert driver.get_state_snapshot()["beep_count"] == 2

        with db.get_connection(db_path) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM RFID_Scan_Log").fetchone()[0]
            assert cnt == 2
    finally:
        daemon.stop()


def test_api_rfid_latest_and_tags_endpoints(tmp_path, monkeypatch):
    db_path = tmp_path / "rfid_api.db"
    oled_path = tmp_path / "rfid_api_oled.png"
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "OLED_PREVIEW_PATH", oled_path)

    driver = MockHardwareDriver(oled_preview_path=oled_path, sequence_delay_sec=0.0)
    daemon = HardwareDaemon(db_path=db_path, mode="mock", driver=driver, time_scale=360.0)
    daemon.start()

    test_app = api.create_app()
    t0 = datetime(2026, 4, 1, 11, 0, 0, tzinfo=timezone.utc)
    try:
        # Before any scan: scan is None
        st0, body0 = _asgi_request(test_app, "GET", "/api/rfid/latest")
        assert st0 == 200
        assert json.loads(body0) == {"scan": None, "stations": []}

        # Tap E1:E9:16:06 -> ALL -> returns all 3 stations with full telemetry/PM snapshot
        driver.push_rfid_scan("E1:E9:16:06")
        daemon.tick(now=t0, elapsed_sec=1.0, monotonic_now=10.0)

        st1, body1 = _asgi_request(test_app, "GET", "/api/rfid/latest")
        assert st1 == 200
        payload = json.loads(body1)
        assert payload["scan"]["tag_uid"] == "E1:E9:16:06"
        assert payload["scan"]["target"] == "ALL"
        assert len(payload["stations"]) == 3
        required_keys = {
            "station_id",
            "name",
            "state",
            "runtime_hours",
            "hours_to_next_pm",
            "temp_c",
            "vibration_rms",
            "current_ma",
            "open_work_orders",
            "last_maintenance",
        }
        for st_obj in payload["stations"]:
            assert required_keys.issubset(st_obj.keys())

        # GET & POST /api/rfid/tags
        st_tags, body_tags = _asgi_request(test_app, "GET", "/api/rfid/tags")
        assert st_tags == 200
        assert any(t["tag_uid"] == "E1:E9:16:06" for t in json.loads(body_tags)["items"])

        st_reg, body_reg = _asgi_request(
            test_app,
            "POST",
            "/api/rfid/tags",
            {"tag_uid": "A1:B2:C3:D4", "target": "ST-01", "label": "Lockstitch Tech Card"},
        )
        assert st_reg == 200
        assert json.loads(body_reg)["target"] == "ST-01"
    finally:
        daemon.stop()
