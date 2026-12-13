"""Preventive Maintenance & Compliance Dashboard for Apparel Manufacturing Equipment.

Communicates exclusively with SQLite (WAL mode) and Hardware_Command_Queue.
Never imports Raspberry Pi GPIO/I2C drivers or runs hardware polling loops inside Streamlit.
"""

from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import config
import db
import scheduler

st.set_page_config(
    page_title="Apparel Floor · PM & Compliance",
    page_icon="◆",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Ensure DB schema and seed data exist on clean startup
db.init_db(config.DB_PATH, seed=True)


CUSTOM_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap');

:root {
    --bg-canvas: #F6F7F9;
    --bg-surface: #FFFFFF;
    --border-subtle: #E5E7EB;
    --border-strong: #D1D5DB;
    --text-primary: #111827;
    --text-secondary: #4B5563;
    --text-muted: #6B7280;
    --accent: #0F766E;
    --accent-hover: #115E59;
}

html, body, [class*="css"] {
    font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
    color: var(--text-primary);
}

.stApp {
    background-color: var(--bg-canvas);
}

.block-container {
    padding: 2.2rem 2.6rem 3.5rem 2.6rem;
    max-width: 1420px;
}

/* Sidebar refinement */
section[data-testid="stSidebar"] {
    background-color: #FFFFFF;
    border-right: 1px solid var(--border-subtle);
}
section[data-testid="stSidebar"] .block-container {
    padding: 1.75rem 1.35rem;
}

/* Tactile, spacious buttons */
.stButton > button,
.stFormSubmitButton > button,
.stDownloadButton > button {
    font-family: 'Plus Jakarta Sans', sans-serif;
    font-weight: 600;
    font-size: 0.86rem;
    min-height: 2.65rem;
    padding: 0.55rem 1.15rem;
    border-radius: 10px;
    border: 1px solid var(--border-strong);
    background-color: #FFFFFF;
    color: var(--text-primary);
    box-shadow: 0 1px 2px rgba(17, 24, 39, 0.04);
    transition: all 0.16s ease;
}

.stButton > button:hover,
.stFormSubmitButton > button:hover,
.stDownloadButton > button:hover {
    border-color: #9CA3AF;
    background-color: #F9FAFB;
    color: #111827;
    transform: translateY(-1px);
    box-shadow: 0 3px 8px rgba(17, 24, 39, 0.06);
}

.stButton > button[kind="primary"],
.stFormSubmitButton > button[kind="primary"] {
    background-color: var(--accent);
    border-color: var(--accent);
    color: #FFFFFF;
}

.stButton > button[kind="primary"]:hover,
.stFormSubmitButton > button[kind="primary"]:hover {
    background-color: var(--accent-hover);
    border-color: var(--accent-hover);
    color: #FFFFFF;
}

/* Top header bar */
.pm-header {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 16px;
    background: var(--bg-surface);
    border: 1px solid var(--border-subtle);
    border-radius: 14px;
    padding: 20px 26px;
    margin-bottom: 24px;
    box-shadow: 0 1px 3px rgba(17, 24, 39, 0.04);
}
.pm-title {
    font-size: 1.42rem;
    font-weight: 700;
    letter-spacing: -0.02em;
    color: #111827;
    margin: 0;
}
.pm-subtitle {
    font-size: 0.86rem;
    color: #6B7280;
    margin-top: 4px;
}
.pm-meta-group {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: center;
}
.pm-chip {
    font-size: 0.78rem;
    font-weight: 600;
    padding: 6px 12px;
    border-radius: 999px;
    background: #F3F4F6;
    color: #374151;
    border: 1px solid #E5E7EB;
}
.pm-chip-user {
    background: #F0FDFA;
    color: #0F766E;
    border-color: #CCFBF1;
}

/* Station cards */
.station-card {
    background: var(--bg-surface);
    border: 1px solid var(--border-subtle);
    border-radius: 14px;
    padding: 22px 24px;
    margin-bottom: 16px;
    box-shadow: 0 1px 3px rgba(17, 24, 39, 0.04);
}
.station-top {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
    margin-bottom: 18px;
}
.station-code {
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.76rem;
    font-weight: 600;
    color: #6B7280;
    letter-spacing: 0.04em;
}
.station-title {
    font-size: 1.12rem;
    font-weight: 700;
    color: #111827;
    margin: 3px 0;
}
.station-place {
    font-size: 0.82rem;
    color: #6B7280;
}
.status-badge {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 5px 11px;
    border-radius: 999px;
    font-size: 0.74rem;
    font-weight: 600;
    white-space: nowrap;
}
.status-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    display: inline-block;
}
.station-stats {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 14px;
    margin-bottom: 16px;
}
.stat-tile {
    background: #F9FAFB;
    border: 1px solid #F3F4F6;
    border-radius: 10px;
    padding: 12px 14px;
}
.stat-k {
    font-size: 0.74rem;
    font-weight: 500;
    color: #6B7280;
    margin-bottom: 4px;
}
.stat-v {
    font-family: 'IBM Plex Mono', monospace;
    font-size: 1.02rem;
    font-weight: 600;
    color: #111827;
}
.station-foot {
    display: flex;
    justify-content: space-between;
    font-size: 0.76rem;
    color: #6B7280;
    padding-top: 12px;
    border-top: 1px solid #F3F4F6;
}

/* Physical OLED module preview */
.oled-housing {
    background: #1F2937;
    border: 1px solid #374151;
    border-radius: 14px;
    padding: 18px 20px;
    max-width: 360px;
    box-shadow: 0 4px 12px rgba(17, 24, 39, 0.08);
}
.oled-tag {
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.70rem;
    color: #9CA3AF;
    letter-spacing: 0.06em;
    margin-bottom: 10px;
}
.oled-glass {
    background: #0B0F17;
    border-radius: 8px;
    padding: 14px 16px;
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.85rem;
    line-height: 1.55;
    color: #E5E7EB;
}

/* Surface wrapper for panels & charts */
.surface-panel {
    background: #FFFFFF;
    border: 1px solid #E5E7EB;
    border-radius: 14px;
    padding: 20px 22px;
    margin-bottom: 18px;
    box-shadow: 0 1px 3px rgba(17, 24, 39, 0.04);
}

/* KPI metrics */
div[data-testid="stMetric"] {
    background: #FFFFFF;
    border: 1px solid #E5E7EB;
    border-radius: 12px;
    padding: 16px 18px;
    box-shadow: 0 1px 2px rgba(17, 24, 39, 0.03);
}
div[data-testid="stMetricLabel"] {
    font-size: 0.80rem;
    font-weight: 600;
    color: #6B7280;
}
div[data-testid="stMetricValue"] {
    font-family: 'IBM Plex Mono', monospace;
    font-size: 1.48rem;
    font-weight: 600;
    color: #111827;
}

/* Spacious Tabs */
div[data-baseweb="tab-list"] {
    gap: 10px;
    margin-bottom: 18px;
    border-bottom: 1px solid #E5E7EB;
    padding-bottom: 4px;
}
button[data-baseweb="tab"] {
    font-family: 'Plus Jakarta Sans', sans-serif;
    font-weight: 600;
    font-size: 0.90rem;
    padding: 10px 16px;
    border-radius: 8px;
}

/* Progress bar polish */
div[data-testid="stProgress"] > div > div {
    background-color: #E5E7EB;
    border-radius: 999px;
}
div[data-testid="stProgress"] > div > div > div {
    background-color: #0F766E;
    border-radius: 999px;
}
</style>
"""

st.markdown(CUSTOM_CSS, unsafe_allow_html=True)

LED_STYLE_MAP = {
    (0, 1, 0): ("Normal", "#065F46", "#ECFDF5", "#A7F3D0", "#10B981"),
    (1, 1, 0): ("Due Soon", "#92400E", "#FFFBEB", "#FDE68A", "#F59E0B"),
    (1, 0, 0): ("Overdue", "#991B1B", "#FEF2F2", "#FECACA", "#EF4444"),
    (0, 0, 1): ("Awaiting Sign-off", "#1E40AF", "#EFF6FF", "#BFDBFE", "#3B82F6"),
}


def _spacer(px: int = 18) -> None:
    st.markdown(f"<div style='height:{px}px;'></div>", unsafe_allow_html=True)


def _load_df(query: str, params: tuple = ()) -> pd.DataFrame:
    with db.get_connection(config.DB_PATH) as conn:
        rows = conn.execute(query, params).fetchall()
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame([dict(r) for r in rows])


def _get_technicians() -> list[dict]:
    with db.get_connection(config.DB_PATH) as conn:
        rows = conn.execute(
            "SELECT * FROM Technician_Master ORDER BY name, role"
        ).fetchall()
    return [dict(r) for r in rows]


def _render_sidebar(technicians: list[dict]) -> tuple[str, str, bool]:
    st.sidebar.markdown("### Session & Controls")
    roles = ["Supervisor", "Technician", "Operator", "Admin"]
    selected_role = st.sidebar.selectbox("Role", roles, index=0)

    # Show matching users first, while keeping Tripti, Ambika, and Rituraj cleanly selectable
    matching_users = [t for t in technicians if t["role"] == selected_role]
    if not matching_users:
        matching_users = technicians
    seen_names: list[str] = []
    for t in matching_users + technicians:
        label = f"{t['name']} ({t['technician_id']})"
        if label not in seen_names:
            seen_names.append(label)

    selected_user_label = st.sidebar.selectbox("Active User", seen_names, index=0)
    actor_name = selected_user_label.split(" (")[0]

    _spacer_sb = st.sidebar.empty()
    _spacer_sb.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)

    with db.get_connection(config.DB_PATH) as conn:
        mode = db.get_system_state(conn, "hardware_mode", config.HARDWARE_MODE)
        sensor_health = db.get_system_state(conn, "sensor_health", {})
        safety_trip = db.get_system_state(
            conn, "safety_trip", {"active": False, "reasons": []}
        )

    st.sidebar.caption(
        f"Hardware: `{str(mode).upper()}` · Time Scale: `{config.TIME_SCALE:g}x`"
    )
    auto_refresh = st.sidebar.checkbox("Live Auto-Refresh (2s)", value=False)

    st.sidebar.divider()
    st.sidebar.markdown("**Buzzer Controls**")
    col_m1, col_m2 = st.sidebar.columns(2, gap="small")
    if col_m1.button("Mute", use_container_width=True):
        db.enqueue_command("ALL", config.CMD_MUTE_BUZZER, config.DB_PATH)
        st.toast("Buzzer muted.")
    if col_m2.button("Unmute", use_container_width=True):
        db.enqueue_command("ALL", config.CMD_UNMUTE_BUZZER, config.DB_PATH)
        st.toast("Buzzer unmuted.")

    st.sidebar.divider()
    st.sidebar.markdown("**Sensor Bus Status**")
    if sensor_health:
        for sensor_name, state in sensor_health.items():
            ok = str(state).startswith("OK")
            color = "#065F46" if ok else "#92400E"
            bg = "#ECFDF5" if ok else "#FFFBEB"
            st.sidebar.markdown(
                f"<div style='display:flex;justify-content:space-between;align-items:center;"
                f"font-size:0.79rem;padding:7px 10px;margin-bottom:6px;border-radius:8px;"
                f"background:#F9FAFB;border:1px solid #E5E7EB;'>"
                f"<span style='font-weight:600;color:#374151;'>{html.escape(sensor_name.upper())}</span>"
                f"<span style='font-family:IBM Plex Mono,monospace;font-size:0.72rem;"
                f"padding:2px 8px;border-radius:999px;background:{bg};color:{color};'>{html.escape(str(state))}</span>"
                f"</div>",
                unsafe_allow_html=True,
            )
    else:
        st.sidebar.caption("Waiting for hardware daemon...")

    if safety_trip.get("active"):
        st.sidebar.error(
            "Safety Trip Active:\n\n" + "\n".join(safety_trip.get("reasons", []))
        )
        if selected_role in ("Supervisor", "Admin"):
            if st.sidebar.button("Reset Safety Interlock", use_container_width=True):
                db.enqueue_command(
                    config.MOTOR_STATION_ID,
                    config.CMD_RESET_SAFETY_INTERLOCK,
                    config.DB_PATH,
                )
                st.toast("Safety interlock reset requested.")

    st.sidebar.divider()
    if st.sidebar.button("Refresh View", use_container_width=True):
        st.rerun()

    return selected_role, actor_name, auto_refresh


def _render_header_strip(role: str, actor_name: str) -> None:
    with db.get_connection(config.DB_PATH) as conn:
        mode = str(db.get_system_state(conn, "hardware_mode", config.HARDWARE_MODE)).upper()
    st.markdown(
        f"""
        <div class="pm-header">
            <div>
                <div class="pm-title">Preventive Maintenance &amp; Compliance</div>
                <div class="pm-subtitle">Apparel Floor Prototype · Deterministic Scheduling &amp; Verification Gate</div>
            </div>
            <div class="pm-meta-group">
                <span class="pm-chip pm-chip-user">{html.escape(actor_name)} · {html.escape(role)}</span>
                <span class="pm-chip">Mode: {html.escape(mode)}</span>
                <span class="pm-chip">Scale: {config.TIME_SCALE:g}x</span>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_stale_and_safety_banners(role: str) -> None:
    now = db.utc_now()
    with db.get_connection(config.DB_PATH) as conn:
        states = conn.execute(
            """
            SELECT s.*, m.name
            FROM Station_State s
            JOIN Machine_Master m ON m.machine_id = s.machine_id
            WHERE m.active_flag = 1
            ORDER BY s.machine_id
            """
        ).fetchall()
        safety_trip = db.get_system_state(
            conn, "safety_trip", {"active": False, "reasons": []}
        )

    stale_stations = []
    for row in states:
        if scheduler.is_station_stale(row["last_heartbeat"], now=now):
            if row["last_heartbeat"]:
                age = int((now - db.parse_utc(row["last_heartbeat"])).total_seconds())
                stale_stations.append(f"{row['machine_id']} ({age}s ago)")
            else:
                stale_stations.append(f"{row['machine_id']} (never connected)")

    if stale_stations:
        st.error(
            "**Hardware Disconnected / Stale Data** — No daemon heartbeat within "
            f"{config.STALE_TIMEOUT_SEC:.0f}s for: {', '.join(stale_stations)}. "
            "Start `python hardware_daemon.py` to resume live monitoring."
        )

    if safety_trip.get("active"):
        col_warn, col_btn = st.columns([4, 1.2], gap="medium")
        col_warn.warning(
            "**Safety Interlock Latched** — Motor NPN & Relay forced OFF: "
            + "; ".join(safety_trip.get("reasons", []))
        )
        if role in ("Supervisor", "Admin"):
            if col_btn.button("Reset Safety Interlock", key="banner_reset_safety", use_container_width=True):
                db.enqueue_command(
                    config.MOTOR_STATION_ID,
                    config.CMD_RESET_SAFETY_INTERLOCK,
                    config.DB_PATH,
                )
                st.toast("Safety interlock reset queued.")
        else:
            col_btn.info("Supervisor reset required")


def _render_live_board(role: str) -> None:
    now = db.utc_now()
    with db.get_connection(config.DB_PATH) as conn:
        stations = conn.execute(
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
        plans = conn.execute(
            "SELECT * FROM Maintenance_Plan WHERE active_flag = 1 ORDER BY plan_id"
        ).fetchall()
        oled_frame = db.get_system_state(conn, "oled_frame", {"lines": [], "preview_path": None})
        mode = db.get_system_state(conn, "hardware_mode", config.HARDWARE_MODE)

    plans_by_machine: dict[str, list] = {}
    for p in plans:
        plans_by_machine.setdefault(p["machine_id"], []).append(p)

    cols = st.columns(max(1, len(stations)), gap="large")
    for idx, st_row in enumerate(stations):
        mid = st_row["machine_id"]
        stale = scheduler.is_station_stale(st_row["last_heartbeat"], now=now)
        led_tuple = (int(st_row["led_r"]), int(st_row["led_g"]), int(st_row["led_b"]))
        led_text, txt_col, bg_col, bdr_col, dot_col = LED_STYLE_MAP.get(
            led_tuple, ("Unknown", "#374151", "#F3F4F6", "#D1D5DB", "#6B7280")
        )

        if stale:
            run_text = "Stale"
            run_color = "#B45309"
        elif int(st_row["is_running"]) == 1:
            run_text = "Running"
            run_color = "#047857"
        else:
            run_text = "Stopped"
            run_color = "#4B5563"

        hb_text = (
            f"Heartbeat {max(0, int((now - db.parse_utc(st_row['last_heartbeat'])).total_seconds()))}s ago"
            if st_row["last_heartbeat"]
            else "No heartbeat"
        )
        actuator_line = (
            f"Relay {'ON' if st_row['relay_active'] else 'OFF'} · NPN {'ON' if st_row['motor_active'] else 'OFF'}"
            if mid == config.MOTOR_STATION_ID
            else f"Buzzer {'Muted' if st_row['buzzer_muted'] else 'Armed'}"
        )

        with cols[idx]:
            st.markdown(
                f"""
                <div class="station-card" style="border-top: 4px solid {dot_col};">
                    <div class="station-top">
                        <div>
                            <div class="station-code">{html.escape(mid)} · {html.escape(st_row['type'])}</div>
                            <div class="station-title">{html.escape(st_row['name'])}</div>
                            <div class="station-place">{html.escape(st_row['department'])} · {html.escape(st_row['location'])}</div>
                        </div>
                        <span class="status-badge" style="color:{txt_col};background:{bg_col};border:1px solid {bdr_col};">
                            <span class="status-dot" style="background:{dot_col};"></span>
                            {led_text}
                        </span>
                    </div>
                    <div class="station-stats">
                        <div class="stat-tile">
                            <div class="stat-k">Machine State</div>
                            <div class="stat-v" style="color:{run_color};">{run_text}</div>
                        </div>
                        <div class="stat-tile">
                            <div class="stat-k">Operating Hours</div>
                            <div class="stat-v">{float(st_row['accumulated_hours']):.3f} h</div>
                        </div>
                    </div>
                    <div class="station-foot">
                        <span>{html.escape(hb_text)}</span>
                        <span>{html.escape(actuator_line)}</span>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )

            for p in plans_by_machine.get(mid, []):
                ev = scheduler.evaluate_plan_status(
                    p, float(st_row["accumulated_hours"]), now=now
                )
                pct = min(1.0, max(ev["hour_ratio"], ev["day_ratio"]))
                st.caption(f"**{p['activity']}** — {ev['summary']} ({pct * 100:.0f}%)")
                st.progress(pct)

            _spacer(8)
            if str(mode).lower() == "mock":
                b1, b2 = st.columns(2, gap="medium")
                if b1.button("Start / Stop", key=f"btn_rs_{mid}", use_container_width=True):
                    db.enqueue_command(mid, config.CMD_RUN_STOP, config.DB_PATH)
                    st.toast(f"Toggled {mid}.")
                if b2.button("Mark Done", key=f"btn_done_{mid}", use_container_width=True):
                    db.enqueue_command(mid, config.CMD_DONE, config.DB_PATH)
                    st.toast(f"Submitted physical DONE for {mid}.")

    _spacer(28)
    left_col, right_col = st.columns([1.0, 1.3], gap="large")

    with left_col:
        st.markdown("#### Local OLED Module (0x3C)")
        _spacer(6)
        lines = oled_frame.get("lines") or ["Waiting for daemon...", "", "", ""]
        oled_html = "<br>".join(html.escape(line).replace(" ", "&nbsp;") for line in lines)
        st.markdown(
            f"""
            <div class="oled-housing">
                <div class="oled-tag">SSD1306 · 128×64 I2C DISPLAY</div>
                <div class="oled-glass">{oled_html}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    with right_col:
        if str(mode).lower() == "mock":
            st.markdown("#### Circuit Fault Simulation")
            st.caption(
                f"Protection cutoffs: Temp ≥ {config.MAX_TEMP_C:.1f}°C · "
                f"Sustained Current ≥ {config.MAX_MOTOR_CURRENT_MA:.0f} mA · "
                f"Hard Short ≥ {config.HARD_OVERCURRENT_MA:.0f} mA"
            )
            _spacer(8)
            f1, f2, f3 = st.columns(3, gap="medium")
            if f1.button("Inject Over-Temp", use_container_width=True):
                db.enqueue_command(config.MOTOR_STATION_ID, config.CMD_INJECT_OVER_TEMP, config.DB_PATH)
                st.toast("Over-temp fault queued.")
            if f2.button("Inject Over-Current", use_container_width=True):
                db.enqueue_command(config.MOTOR_STATION_ID, config.CMD_INJECT_OVER_CURRENT, config.DB_PATH)
                st.toast("Over-current fault queued.")
            if f3.button("Clear Sim Faults", use_container_width=True):
                db.enqueue_command(config.MOTOR_STATION_ID, config.CMD_CLEAR_FAULTS, config.DB_PATH)
                st.toast("Simulated faults cleared.")
        else:
            st.markdown("#### Raspberry Pi Hardware Mode")
            st.info(
                "Running directly on Raspberry Pi 3 B+ GPIO/I2C/1-Wire hardware. "
                "Physical buttons control station state and completion."
            )


def _style_plotly(fig: go.Figure, title: str) -> go.Figure:
    fig.update_layout(
        title=dict(text=title, font=dict(size=14, color="#111827", family="Plus Jakarta Sans")),
        height=310,
        margin=dict(l=20, r=20, t=46, b=22),
        paper_bgcolor="#FFFFFF",
        plot_bgcolor="#FFFFFF",
        font=dict(color="#4B5563", size=11, family="Plus Jakarta Sans"),
        xaxis=dict(gridcolor="#F3F4F6", linecolor="#E5E7EB", showgrid=True),
        yaxis=dict(gridcolor="#F3F4F6", linecolor="#E5E7EB", showgrid=True),
        hovermode="x unified",
    )
    return fig


def _render_telemetry_tab() -> None:
    st.markdown("#### Sensor Telemetry")
    _spacer(8)
    df = _load_df(
        """
        SELECT timestamp, machine_id, temp_c, current_ma, bus_voltage_v,
               power_mw, accel_rms_g, gyro_rms_dps, safety_trip
        FROM Sensor_Telemetry
        ORDER BY telemetry_id DESC
        LIMIT 200
        """
    )
    if df.empty:
        st.info("No telemetry samples recorded yet. Start `python hardware_daemon.py` to stream data.")
        return

    df = df.iloc[::-1].reset_index(drop=True)
    latest = df.iloc[-1]

    k1, k2, k3, k4 = st.columns(4, gap="medium")
    k1.metric("Temperature (DS18B20)", f"{latest['temp_c']:.2f} °C" if pd.notna(latest["temp_c"]) else "Offline")
    k2.metric("Motor Current (INA219)", f"{latest['current_ma']:.1f} mA" if pd.notna(latest["current_ma"]) else "Offline")
    k3.metric("Bus Voltage (INA219)", f"{latest['bus_voltage_v']:.2f} V" if pd.notna(latest["bus_voltage_v"]) else "Offline")
    k4.metric("Vibration RMS (MPU6050)", f"{latest['accel_rms_g']:.3f} g" if pd.notna(latest["accel_rms_g"]) else "Offline")

    _spacer(18)
    c1, c2 = st.columns(2, gap="large")
    with c1:
        fig_temp = go.Figure()
        fig_temp.add_trace(
            go.Scatter(x=df["timestamp"], y=df["temp_c"], mode="lines", name="Temp (°C)", line=dict(color="#D97706", width=2.2))
        )
        fig_temp.add_hline(y=config.MAX_TEMP_C, line_dash="dash", line_color="#DC2626", annotation_text="Trip Limit")
        st.plotly_chart(_style_plotly(fig_temp, "Temperature (°C)"), use_container_width=True)

    with c2:
        fig_cur = go.Figure()
        fig_cur.add_trace(
            go.Scatter(x=df["timestamp"], y=df["current_ma"], mode="lines", name="Current (mA)", line=dict(color="#0F766E", width=2.2))
        )
        fig_cur.add_hline(y=config.MAX_MOTOR_CURRENT_MA, line_dash="dot", line_color="#D97706", annotation_text="Sustained Limit")
        fig_cur.add_hline(y=config.HARD_OVERCURRENT_MA, line_dash="dash", line_color="#DC2626", annotation_text="Hard Cutoff")
        st.plotly_chart(_style_plotly(fig_cur, "Motor Current (mA)"), use_container_width=True)

    _spacer(12)
    fig_vib = go.Figure()
    fig_vib.add_trace(
        go.Scatter(x=df["timestamp"], y=df["accel_rms_g"], mode="lines", name="Accel RMS (g)", line=dict(color="#2563EB", width=2.2))
    )
    fig_vib.add_trace(
        go.Scatter(x=df["timestamp"], y=df["gyro_rms_dps"], mode="lines", name="Gyro RMS (dps)", yaxis="y2", line=dict(color="#6B7280", width=1.6))
    )
    _style_plotly(fig_vib, "MPU6050 Vibration & Angular Velocity")
    fig_vib.update_layout(
        yaxis=dict(title="Accel RMS (g)", gridcolor="#F3F4F6"),
        yaxis2=dict(title="Gyro RMS (dps)", overlaying="y", side="right", showgrid=False),
    )
    st.plotly_chart(fig_vib, use_container_width=True)


def _render_work_orders_tab(role: str, actor_name: str, technicians: list[dict]) -> None:
    st.markdown("#### Work Orders & Verification Gate")
    st.caption(
        "Technician completion transitions a Work Order to 'Awaiting Verification' without resetting intervals. "
        "Only Supervisor/Admin sign-off closes the task and resets the maintenance clock."
    )
    _spacer(10)

    df = _load_df(
        """
        SELECT w.*, p.machine_id, p.activity, m.name AS machine_name,
               t.name AS assigned_name
        FROM Work_Order w
        JOIN Maintenance_Plan p ON p.plan_id = w.plan_id
        JOIN Machine_Master m ON m.machine_id = p.machine_id
        LEFT JOIN Technician_Master t ON t.technician_id = w.assigned_to
        ORDER BY w.created_at DESC
        """
    )

    if role in ("Supervisor", "Admin"):
        with st.expander("Open Scheduled Preventive Work Order (for DUE_SOON / active plans)"):
            with db.get_connection(config.DB_PATH) as conn:
                plan_rows = conn.execute(
                    "SELECT plan_id, machine_id, activity FROM Maintenance_Plan WHERE active_flag = 1 ORDER BY plan_id"
                ).fetchall()
            if plan_rows:
                plan_map = {
                    f"{p['plan_id']} | {p['machine_id']} — {p['activity']}": p["plan_id"]
                    for p in plan_rows
                }
                chosen_plan_lbl = st.selectbox("Select Plan", list(plan_map.keys()), key="open_pm_plan")
                if st.button("Open Preventive Work Order", key="btn_open_pm_wo"):
                    try:
                        with db.get_connection(config.DB_PATH) as conn:
                            new_wo = scheduler.open_preventive_work_order(conn, plan_map[chosen_plan_lbl])
                        st.success(f"Opened Work Order {new_wo}.")
                        st.rerun()
                    except scheduler.SchedulerError as exc:
                        st.error(str(exc))

    if df.empty:
        st.info("No Work Orders created yet. Run stations until due/overdue or open one above.")
        return

    all_statuses = [
        config.WO_OPEN,
        config.WO_ASSIGNED,
        config.WO_IN_PROGRESS,
        config.WO_AWAITING_VERIFICATION,
        config.WO_DEFERRED,
        config.WO_COMPLETED,
        config.WO_CANCELLED,
    ]
    selected_statuses = st.multiselect(
        "Filter by Status",
        all_statuses,
        default=[
            config.WO_OPEN,
            config.WO_ASSIGNED,
            config.WO_IN_PROGRESS,
            config.WO_AWAITING_VERIFICATION,
            config.WO_DEFERRED,
        ],
    )
    filtered = df[df["status"].isin(selected_statuses)] if selected_statuses else df
    display_cols = [
        "work_order_id",
        "machine_id",
        "activity",
        "status",
        "priority",
        "assigned_name",
        "due_at",
        "revised_due_date",
        "completed_on_time",
    ]
    st.dataframe(filtered[display_cols], use_container_width=True, hide_index=True)

    active_options = df[~df["status"].isin([config.WO_COMPLETED, config.WO_CANCELLED])]
    if active_options.empty:
        st.success("All Work Orders are currently closed or cancelled.")
        return

    _spacer(14)
    wo_labels = [
        f"{r['work_order_id']} | {r['machine_id']} — {r['activity']} [{r['status']}]"
        for _, r in active_options.iterrows()
    ]
    chosen_label = st.selectbox("Select Active Work Order", wo_labels)
    chosen_wo_id = chosen_label.split(" | ")[0]
    wo_row = active_options[active_options["work_order_id"] == chosen_wo_id].iloc[0]

    with st.expander("Audit Notes Log", expanded=False):
        st.code(wo_row["work_notes"] or "(none)", language="text")

    _spacer(10)
    act_cols = st.columns(3, gap="large")

    # 1. Technician Execution
    with act_cols[0]:
        with st.container(border=True):
            st.markdown("##### Technician Execution")
            # Deduplicate technician IDs cleanly for assignment dropdown
            tech_choices = {
                f"{t['name']} ({t['technician_id']} · {t['role']})": t["technician_id"]
                for t in technicians
            }
            chosen_tech = st.selectbox("Assign Technician", list(tech_choices.keys()))
            if st.button("Assign Technician", use_container_width=True):
                try:
                    with db.get_connection(config.DB_PATH) as conn:
                        scheduler.assign_work_order(conn, chosen_wo_id, tech_choices[chosen_tech])
                    st.success("Assigned.")
                    st.rerun()
                except scheduler.SchedulerError as exc:
                    st.error(str(exc))

            if wo_row["status"] in (config.WO_OPEN, config.WO_ASSIGNED, config.WO_DEFERRED):
                if st.button("Start Work (In Progress)", use_container_width=True):
                    try:
                        with db.get_connection(config.DB_PATH) as conn:
                            scheduler.start_work_order(conn, chosen_wo_id)
                        st.success("Marked In Progress.")
                        st.rerun()
                    except scheduler.SchedulerError as exc:
                        st.error(str(exc))

            if wo_row["status"] != config.WO_AWAITING_VERIFICATION:
                tech_notes = st.text_input("Completion Notes", key="tech_comp_notes")
                if st.button("Submit Completion (Awaiting Verification)", use_container_width=True):
                    try:
                        with db.get_connection(config.DB_PATH) as conn:
                            scheduler.submit_work_order_completion(
                                conn, chosen_wo_id, actor_name, tech_notes
                            )
                        st.success("Moved to Awaiting Verification.")
                        st.rerun()
                    except scheduler.SchedulerError as exc:
                        st.error(str(exc))

    # 2. Supervisor Verification Gate
    with act_cols[1]:
        with st.container(border=True):
            st.markdown("##### Supervisor Verification")
            is_sup = role in ("Supervisor", "Admin")
            if not is_sup:
                st.warning("Switch role to Supervisor or Admin to verify & close Work Orders.")
            elif wo_row["status"] != config.WO_AWAITING_VERIFICATION:
                st.info("Work Order must be in 'Awaiting Verification' before sign-off.")
            else:
                work_done = st.text_area(
                    "Verified Work Done *",
                    value=f"Completed {wo_row['activity']} and inspected safety guards.",
                )
                c_l1, c_l2, c_l3 = st.columns(3, gap="small")
                labour_hrs = c_l1.number_input("Labour Hrs", min_value=0.0, value=0.5, step=0.25)
                labour_rate = c_l2.number_input(
                    "Rate (₹/hr)", min_value=0.0, value=config.DEFAULT_LABOUR_RATE, step=25.0
                )
                parts_cost = c_l3.number_input("Parts (₹)", min_value=0.0, value=150.0, step=10.0)
                if st.button("Verify & Close Work Order", type="primary", use_container_width=True):
                    try:
                        with db.get_connection(config.DB_PATH) as conn:
                            res = scheduler.verify_and_approve_work_order(
                                conn,
                                chosen_wo_id,
                                verified_by=actor_name,
                                work_done=work_done,
                                labour_hours=labour_hrs,
                                labour_rate=labour_rate,
                                parts_cost=parts_cost,
                                verifier_role=role,
                            )
                        st.success(
                            f"Verified. On-time={res['was_on_time']}, Cost=₹{res['total_cost']:,.2f}, "
                            f"New Status={res['station_status']}"
                        )
                        st.rerun()
                    except scheduler.SchedulerError as exc:
                        st.error(str(exc))

    # 3. Deferral & Cancellation
    with act_cols[2]:
        with st.container(border=True):
            st.markdown("##### Deferral & Cancellation")
            if role not in ("Supervisor", "Admin"):
                st.warning("Supervisor or Admin authorization required.")
            else:
                def_reason = st.text_input("Deferral Reason *", key="def_reason")
                rev_date = st.date_input(
                    "Revised Due Date",
                    value=(datetime.now(timezone.utc) + timedelta(days=2)).date(),
                )
                if st.button("Defer Work Order", use_container_width=True):
                    try:
                        rev_dt = datetime.combine(
                            rev_date, datetime.max.time().replace(microsecond=0), tzinfo=timezone.utc
                        )
                        with db.get_connection(config.DB_PATH) as conn:
                            scheduler.defer_work_order(
                                conn,
                                chosen_wo_id,
                                deferred_by=actor_name,
                                deferral_reason=def_reason,
                                revised_due_date=rev_dt,
                                authorizer_role=role,
                            )
                        st.success("Work Order deferred; original due_at preserved.")
                        st.rerun()
                    except scheduler.SchedulerError as exc:
                        st.error(str(exc))

                st.divider()
                can_reason = st.text_input("Authorized Cancel Reason *", key="can_reason")
                if st.button("Cancel Work Order", use_container_width=True):
                    try:
                        with db.get_connection(config.DB_PATH) as conn:
                            scheduler.cancel_work_order(
                                conn,
                                chosen_wo_id,
                                cancelled_by=actor_name,
                                cancel_reason=can_reason,
                                authorizer_role=role,
                            )
                        st.success("Authorized cancellation recorded.")
                        st.rerun()
                    except scheduler.SchedulerError as exc:
                        st.error(str(exc))


def _render_assets_plans_tab(role: str) -> None:
    st.markdown("#### Machine Registry & Maintenance Plans")
    _spacer(8)
    machines_df = _load_df("SELECT * FROM Machine_Master ORDER BY machine_id")
    plans_df = _load_df("SELECT * FROM Maintenance_Plan ORDER BY plan_id")

    st.markdown("##### Registered Machines")
    st.dataframe(machines_df, use_container_width=True, hide_index=True)

    _spacer(14)
    st.markdown("##### Maintenance Plans")
    st.dataframe(plans_df, use_container_width=True, hide_index=True)

    if role not in ("Supervisor", "Admin"):
        st.info("Switch role to Supervisor or Admin to register, edit, or deactivate machines and plans.")
        return

    _spacer(18)
    c1, c2 = st.columns(2, gap="large")
    with c1:
        with st.form("add_machine_form"):
            st.markdown("##### Register New Machine")
            mid = st.text_input("Machine ID (e.g. ST-04)")
            mname = st.text_input("Name")
            mtype = st.text_input("Type", value="Sewing")
            mdept = st.text_input("Department", value="Sewing Line B")
            mloc = st.text_input("Location", value="Bay 4")
            mresp = st.text_input("Responsible Dept", value="Maintenance")
            submitted = st.form_submit_button("Add Machine")
            if submitted:
                if not mid.strip() or not mname.strip():
                    st.error("Machine ID and Name are required.")
                else:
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
                                (mid.strip(), mname.strip(), mtype.strip(), mdept.strip(), mloc.strip(), now_iso, mresp.strip()),
                            )
                            conn.execute(
                                """
                                INSERT INTO Station_State (
                                    machine_id, is_running, accumulated_hours, status,
                                    led_r, led_g, led_b, motor_active, relay_active,
                                    buzzer_muted, last_heartbeat, updated_at
                                ) VALUES (?, 0, 0.0, 'NORMAL', 0, 1, 0, 0, 0, 0, NULL, ?)
                                """,
                                (mid.strip(), now_iso),
                            )
                        st.success(f"Registered machine {mid.strip()}.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Could not add machine: {exc}")

        if not machines_df.empty:
            _spacer(12)
            with st.form("edit_machine_form"):
                st.markdown("##### Edit / Deactivate Machine")
                edit_mid = st.selectbox("Select Machine", machines_df["machine_id"].tolist(), key="edit_mid")
                cur_m = machines_df[machines_df["machine_id"] == edit_mid].iloc[0]
                em_name = st.text_input("Machine Name", value=str(cur_m["name"]), key="em_name")
                em_dept = st.text_input("Department", value=str(cur_m["department"]), key="em_dept")
                em_loc = st.text_input("Location", value=str(cur_m["location"]), key="em_loc")
                em_active = st.checkbox("Active", value=bool(cur_m["active_flag"]), key="em_active")
                if st.form_submit_button("Update Machine"):
                    try:
                        with db.get_connection(config.DB_PATH) as conn:
                            conn.execute(
                                """
                                UPDATE Machine_Master
                                SET name = ?, department = ?, location = ?, active_flag = ?
                                WHERE machine_id = ?
                                """,
                                (em_name.strip(), em_dept.strip(), em_loc.strip(), 1 if em_active else 0, edit_mid),
                            )
                        st.success(f"Updated {edit_mid}.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Could not update machine: {exc}")

    with c2:
        with st.form("add_plan_form"):
            st.markdown("##### Add / Update Maintenance Plan")
            machine_ids = machines_df["machine_id"].tolist() if not machines_df.empty else []
            pid = st.text_input("Plan ID (e.g. PL-04)")
            pmachine = st.selectbox("Machine", machine_ids)
            pact = st.text_input("Maintenance Activity")
            phours = st.number_input("Hour Interval (0 = none)", min_value=0.0, value=2.5, step=0.5)
            pdays = st.number_input("Day Interval (0 = none)", min_value=0.0, value=0.0, step=1.0)
            pwarn = st.slider("Warning Threshold", min_value=0.5, max_value=0.95, value=0.75, step=0.05)
            submitted_plan = st.form_submit_button("Save Plan")
            if submitted_plan:
                if not pid.strip() or not pact.strip() or (phours <= 0 and pdays <= 0):
                    st.error("Plan ID, Activity, and at least one positive interval are required.")
                else:
                    now_iso = db.utc_iso()
                    try:
                        with db.get_connection(config.DB_PATH) as conn:
                            cur_hrs = conn.execute(
                                "SELECT accumulated_hours FROM Station_State WHERE machine_id = ?",
                                (pmachine,),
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
                                (
                                    pid.strip(),
                                    pmachine,
                                    pact.strip(),
                                    phours if phours > 0 else None,
                                    pdays if pdays > 0 else None,
                                    pwarn,
                                    now_iso,
                                    base_hrs,
                                ),
                            )
                        st.success(f"Saved maintenance plan {pid.strip()}.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Could not save plan: {exc}")

        if not plans_df.empty:
            _spacer(12)
            with st.form("edit_plan_form"):
                st.markdown("##### Edit / Deactivate Plan")
                edit_pid = st.selectbox("Select Plan", plans_df["plan_id"].tolist(), key="edit_pid")
                cur_p = plans_df[plans_df["plan_id"] == edit_pid].iloc[0]
                ep_act = st.text_input("Activity", value=str(cur_p["activity"]), key="ep_act")
                ep_hrs = st.number_input(
                    "Hour Interval (0 = none)",
                    min_value=0.0,
                    value=float(cur_p["hour_interval"] or 0.0),
                    step=0.5,
                    key="ep_hrs",
                )
                ep_days = st.number_input(
                    "Day Interval (0 = none)",
                    min_value=0.0,
                    value=float(cur_p["day_interval"] or 0.0),
                    step=1.0,
                    key="ep_days",
                )
                ep_active = st.checkbox("Active", value=bool(cur_p["active_flag"]), key="ep_active")
                if st.form_submit_button("Update Plan"):
                    if not ep_act.strip() or (ep_hrs <= 0 and ep_days <= 0):
                        st.error("Activity and at least one positive interval required.")
                    else:
                        try:
                            with db.get_connection(config.DB_PATH) as conn:
                                conn.execute(
                                    """
                                    UPDATE Maintenance_Plan
                                    SET activity = ?, hour_interval = ?, day_interval = ?, active_flag = ?
                                    WHERE plan_id = ?
                                    """,
                                    (
                                        ep_act.strip(),
                                        ep_hrs if ep_hrs > 0 else None,
                                        ep_days if ep_days > 0 else None,
                                        1 if ep_active else 0,
                                        edit_pid,
                                    ),
                                )
                            st.success(f"Updated plan {edit_pid}.")
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Could not update plan: {exc}")


def _render_kpi_reports_tab() -> None:
    st.markdown("#### Compliance KPIs & Report Exports")
    _spacer(8)
    with db.get_connection(config.DB_PATH) as conn:
        kpis = scheduler.calculate_kpis(conn)

    counts = kpis["counts"]
    c1, c2, c3, c4, c5 = st.columns(5, gap="medium")
    c1.metric(
        "On-Time Compliance",
        f"{kpis['pm_on_time_compliance_pct']:.1f}%",
        f"{counts['completed_on_time']}/{counts['scheduled_due']} due",
    )
    c2.metric(
        "PM Completion Rate",
        f"{kpis['pm_completion_rate_pct']:.1f}%",
        f"{counts['completed_total']}/{counts['scheduled_total']} sched.",
    )
    c3.metric(
        "Overdue Task Rate",
        f"{kpis['overdue_task_rate_pct']:.1f}%",
        f"{counts['overdue_open']} currently overdue",
    )
    c4.metric(
        "Maintenance Cost",
        f"₹{kpis['maintenance_cost_total']:,.2f}",
        f"Labour ₹{kpis['labour_cost_total']:,.2f} · Parts ₹{kpis['parts_cost_total']:,.2f}",
    )
    c5.metric(
        "Operating Hours",
        f"{kpis['total_operating_hours']:.3f} h",
        f"{len(kpis['operating_hours_by_station'])} active stations",
    )

    _spacer(18)
    if kpis["operating_hours_by_station"]:
        hrs_df = pd.DataFrame(
            [
                {"Station": mid, "Operating Hours": hrs}
                for mid, hrs in kpis["operating_hours_by_station"].items()
            ]
        )
        fig = go.Figure(
            data=[
                go.Bar(
                    x=hrs_df["Station"],
                    y=hrs_df["Operating Hours"],
                    marker_color="#0F766E",
                    text=[f"{v:.2f} h" for v in hrs_df["Operating Hours"]],
                    textposition="auto",
                )
            ]
        )
        st.plotly_chart(
            _style_plotly(fig, "Accumulated Operating Hours by Station"),
            use_container_width=True,
        )

    _spacer(14)
    st.markdown("##### CSV Exports")
    kpi_export_df = pd.DataFrame(
        [
            {
                "pm_on_time_compliance_pct": kpis["pm_on_time_compliance_pct"],
                "pm_completion_rate_pct": kpis["pm_completion_rate_pct"],
                "overdue_task_rate_pct": kpis["overdue_task_rate_pct"],
                "maintenance_cost_inr": kpis["maintenance_cost_total"],
                "labour_cost_inr": kpis["labour_cost_total"],
                "parts_cost_inr": kpis["parts_cost_total"],
                "total_operating_hours": kpis["total_operating_hours"],
                **counts,
            }
        ]
    )
    wo_df = _load_df("SELECT * FROM Work_Order ORDER BY created_at DESC")
    hist_df = _load_df("SELECT * FROM Maintenance_History ORDER BY completed_at DESC")
    cost_df = _load_df("SELECT * FROM Cost_Record ORDER BY cost_id DESC")

    d1, d2, d3, d4 = st.columns(4, gap="medium")
    d1.download_button(
        "KPI Summary CSV",
        kpi_export_df.to_csv(index=False).encode("utf-8"),
        "pm_kpi_summary.csv",
        "text/csv",
        use_container_width=True,
    )
    d2.download_button(
        "Work Orders CSV",
        wo_df.to_csv(index=False).encode("utf-8"),
        "work_orders.csv",
        "text/csv",
        use_container_width=True,
    )
    d3.download_button(
        "Audit History CSV",
        hist_df.to_csv(index=False).encode("utf-8"),
        "maintenance_history.csv",
        "text/csv",
        use_container_width=True,
    )
    d4.download_button(
        "Cost Records CSV",
        cost_df.to_csv(index=False).encode("utf-8"),
        "cost_records.csv",
        "text/csv",
        use_container_width=True,
    )


def _render_audit_tab() -> None:
    st.markdown("#### Immutable Audit History & Runtime Log")
    _spacer(8)
    hist_df = _load_df(
        """
        SELECT h.history_id, p.machine_id, h.plan_id, h.work_order_id,
               h.completed_at, h.runtime_at_service, h.work_done,
               h.verified_by, h.was_on_time, c.total_cost AS total_cost_inr
        FROM Maintenance_History h
        JOIN Maintenance_Plan p ON p.plan_id = h.plan_id
        LEFT JOIN Cost_Record c ON c.work_order_id = h.work_order_id
        ORDER BY h.history_id DESC
        """
    )
    st.markdown("##### Verified Maintenance Audit Trail")
    if hist_df.empty:
        st.info("No verified maintenance services recorded yet.")
    else:
        st.dataframe(hist_df, use_container_width=True, hide_index=True)

    _spacer(16)
    st.markdown("##### Recent Runtime Log (Last 50 Events)")
    rt_df = _load_df(
        """
        SELECT log_id, machine_id, timestamp, run_state, runtime_increment
        FROM Runtime_Log
        ORDER BY log_id DESC
        LIMIT 50
        """
    )
    if rt_df.empty:
        st.info("No runtime transitions logged yet.")
    else:
        st.dataframe(rt_df, use_container_width=True, hide_index=True)


def _render_main_tabs(role: str, actor_name: str, technicians: list[dict]) -> None:
    _render_stale_and_safety_banners(role)

    tabs = st.tabs(
        [
            "Live Stations",
            "Telemetry",
            "Work Orders",
            "Assets & Plans",
            "Compliance KPIs",
            "Audit Trail",
        ]
    )

    with tabs[0]:
        _render_live_board(role)
    with tabs[1]:
        _render_telemetry_tab()
    with tabs[2]:
        _render_work_orders_tab(role, actor_name, technicians)
    with tabs[3]:
        _render_assets_plans_tab(role)
    with tabs[4]:
        _render_kpi_reports_tab()
    with tabs[5]:
        _render_audit_tab()


@st.fragment(run_every=2)
def _render_live_fragment(role: str, actor_name: str, technicians: list[dict]) -> None:
    _render_main_tabs(role, actor_name, technicians)


def main() -> None:
    technicians = _get_technicians()
    role, actor_name, auto_refresh = _render_sidebar(technicians)
    _render_header_strip(role, actor_name)

    if auto_refresh:
        _render_live_fragment(role, actor_name, technicians)
    else:
        _render_main_tabs(role, actor_name, technicians)


if __name__ == "__main__":
    main()
