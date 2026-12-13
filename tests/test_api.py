"""End-to-end ASGI tests for the Starlette REST API (api.py)."""

from __future__ import annotations

import asyncio
import json

import api
import config
import db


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

    async def run():
        await app(scope, receive, send)

    asyncio.run(run())
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    raw_body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, raw_body


def test_api_overview_work_orders_and_assets(tmp_path, monkeypatch):
    db_path = tmp_path / "api_test.db"
    monkeypatch.setattr(config, "DB_PATH", db_path)
    test_app = api.create_app()

    st_ov, body_ov = _asgi_request(test_app, "GET", "/api/overview")
    assert st_ov == 200
    ov = json.loads(body_ov)
    assert len(ov["stations"]) == 3
    names = {u["name"] for u in ov["technicians"]}
    assert {"Tripti", "Ambika", "Rituraj"}.issubset(names)

    # Open preventive WO, assign Ambika (TECH-01), submit completion, verify by Tripti
    st_open, body_open = _asgi_request(test_app, "POST", "/api/work-orders/open", {"plan_id": "PL-01"})
    assert st_open == 200
    wo_id = json.loads(body_open)["work_order_id"]

    st_asg, _ = _asgi_request(test_app, "POST", f"/api/work-orders/{wo_id}/assign", {"technician_id": "TECH-01"})
    assert st_asg == 200

    st_sub, _ = _asgi_request(test_app, "POST", f"/api/work-orders/{wo_id}/submit", {"submitted_by": "Ambika", "work_notes": "Lubricated hook"})
    assert st_sub == 200

    st_ver, body_ver = _asgi_request(
        test_app,
        "POST",
        f"/api/work-orders/{wo_id}/verify",
        {
            "verified_by": "Tripti",
            "work_done": "Verified hook lubrication",
            "labour_hours": 0.5,
            "labour_rate": 250.0,
            "parts_cost": 100.0,
            "verifier_role": "Supervisor",
        },
    )
    assert st_ver == 200
    assert json.loads(body_ver)["total_cost"] == 225.0

    st_kpi, body_kpi = _asgi_request(test_app, "GET", "/api/kpis")
    assert st_kpi == 200
    assert json.loads(body_kpi)["maintenance_cost_total"] == 225.0

    st_csv, body_csv = _asgi_request(test_app, "GET", "/api/export/kpis")
    assert st_csv == 200
    assert b"maintenance_cost_inr" in body_csv
