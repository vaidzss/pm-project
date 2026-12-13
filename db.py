"""SQLite WAL persistence layer and schema management for the PM system."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar

import config

T = TypeVar("T")


def utc_now() -> datetime:
    """Return timezone-aware current UTC datetime."""
    return datetime.now(timezone.utc)


def utc_iso(dt: datetime | None = None) -> str:
    """Serialize a UTC datetime to ISO-8601 string."""
    target = dt if dt is not None else utc_now()
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    return target.astimezone(timezone.utc).isoformat()


def parse_utc(value: str | datetime) -> datetime:
    """Parse an ISO-8601 timestamp string or datetime into aware UTC datetime."""
    if isinstance(value, datetime):
        return (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    """Return resolved Path to the SQLite database file."""
    return Path(db_path) if db_path is not None else config.DB_PATH


@contextmanager
def get_connection(db_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    """Open a WAL-mode SQLite connection with foreign keys and row dict access."""
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=10000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def run_with_retry(
    operation: Callable[[sqlite3.Connection], T],
    db_path: str | Path | None = None,
    max_attempts: int = 5,
    base_delay_sec: float = 0.05,
) -> T:
    """Execute a DB operation with bounded retry on transient SQLite lock/busy errors."""
    last_exc: Exception | None = None
    for attempt in range(max(1, max_attempts)):
        try:
            with get_connection(db_path) as conn:
                return operation(conn)
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if ("locked" in msg or "busy" in msg) and attempt < max_attempts - 1:
                last_exc = exc
                time.sleep(base_delay_sec * (2**attempt))
                continue
            raise
    assert last_exc is not None
    raise last_exc


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS Machine_Master (
    machine_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    department TEXT NOT NULL,
    location TEXT NOT NULL,
    installation_date TEXT NOT NULL,
    responsible_dept TEXT NOT NULL,
    active_flag INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS Maintenance_Plan (
    plan_id TEXT PRIMARY KEY,
    machine_id TEXT NOT NULL,
    activity TEXT NOT NULL,
    hour_interval REAL,
    day_interval REAL,
    warning_threshold REAL NOT NULL DEFAULT 0.75,
    last_service_date TEXT NOT NULL,
    hours_at_last_service REAL NOT NULL DEFAULT 0.0,
    active_flag INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (machine_id) REFERENCES Machine_Master(machine_id)
);

CREATE TABLE IF NOT EXISTS Runtime_Log (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    machine_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    run_state INTEGER NOT NULL,
    runtime_increment REAL NOT NULL DEFAULT 0.0,
    FOREIGN KEY (machine_id) REFERENCES Machine_Master(machine_id)
);

CREATE TABLE IF NOT EXISTS Technician_Master (
    technician_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    skill TEXT NOT NULL,
    role TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS Work_Order (
    work_order_id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    due_at TEXT NOT NULL,
    assigned_to TEXT,
    priority TEXT NOT NULL DEFAULT 'High',
    status TEXT NOT NULL DEFAULT 'Open',
    work_notes TEXT DEFAULT '',
    deferral_reason TEXT,
    deferred_by TEXT,
    revised_due_date TEXT,
    cancel_reason TEXT,
    cancelled_by TEXT,
    completed_on_time INTEGER,
    FOREIGN KEY (plan_id) REFERENCES Maintenance_Plan(plan_id),
    FOREIGN KEY (assigned_to) REFERENCES Technician_Master(technician_id)
);

CREATE TABLE IF NOT EXISTS Maintenance_History (
    history_id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id TEXT NOT NULL,
    work_order_id TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    runtime_at_service REAL NOT NULL,
    work_done TEXT NOT NULL,
    verified_by TEXT NOT NULL,
    was_on_time INTEGER NOT NULL,
    FOREIGN KEY (plan_id) REFERENCES Maintenance_Plan(plan_id),
    FOREIGN KEY (work_order_id) REFERENCES Work_Order(work_order_id)
);

CREATE TABLE IF NOT EXISTS Cost_Record (
    cost_id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_order_id TEXT NOT NULL,
    labour_hours REAL NOT NULL DEFAULT 0.0,
    labour_rate REAL NOT NULL DEFAULT 0.0,
    parts_cost REAL NOT NULL DEFAULT 0.0,
    total_cost REAL NOT NULL DEFAULT 0.0,
    FOREIGN KEY (work_order_id) REFERENCES Work_Order(work_order_id)
);

CREATE TABLE IF NOT EXISTS Station_State (
    machine_id TEXT PRIMARY KEY,
    is_running INTEGER NOT NULL DEFAULT 0,
    accumulated_hours REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT 'NORMAL',
    led_r INTEGER NOT NULL DEFAULT 0,
    led_g INTEGER NOT NULL DEFAULT 1,
    led_b INTEGER NOT NULL DEFAULT 0,
    motor_active INTEGER NOT NULL DEFAULT 0,
    relay_active INTEGER NOT NULL DEFAULT 0,
    buzzer_muted INTEGER NOT NULL DEFAULT 0,
    last_heartbeat TEXT,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (machine_id) REFERENCES Machine_Master(machine_id)
);

CREATE TABLE IF NOT EXISTS Sensor_Telemetry (
    telemetry_id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    machine_id TEXT NOT NULL,
    temp_c REAL,
    current_ma REAL,
    bus_voltage_v REAL,
    power_mw REAL,
    accel_rms_g REAL,
    gyro_rms_dps REAL,
    safety_trip INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (machine_id) REFERENCES Machine_Master(machine_id)
);

CREATE TABLE IF NOT EXISTS Hardware_Command_Queue (
    cmd_id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    machine_id TEXT NOT NULL,
    command TEXT NOT NULL,
    processed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS System_State (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS RFID_Tag_Registry (
    tag_uid TEXT PRIMARY KEY,
    target TEXT NOT NULL CHECK(target IN ('ALL', 'ST-01', 'ST-02', 'ST-03')),
    label TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS RFID_Scan_Log (
    scan_id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    tag_uid TEXT NOT NULL,
    target TEXT NOT NULL,
    label TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_telemetry_ts ON Sensor_Telemetry(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_runtime_machine_ts ON Runtime_Log(machine_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_wo_plan_status ON Work_Order(plan_id, status);
CREATE INDEX IF NOT EXISTS idx_cmd_processed ON Hardware_Command_Queue(processed, cmd_id);
CREATE INDEX IF NOT EXISTS idx_rfid_scan_id ON RFID_Scan_Log(scan_id DESC);
"""


def init_db(db_path: str | Path | None = None, seed: bool = True) -> None:
    """Initialize all database tables and optionally seed demo stations/plans."""
    with get_connection(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        if seed:
            seed_initial_data(conn)


def seed_initial_data(conn: sqlite3.Connection, now: datetime | None = None) -> None:
    """Populate default 3-station apparel prototype data if tables are empty."""
    now_iso = utc_iso(now)

    existing_machines = conn.execute("SELECT COUNT(*) FROM Machine_Master").fetchone()[0]
    if existing_machines == 0:
        machines = [
            (
                "ST-01",
                "Lockstitch Sewing Machine",
                "Lockstitch",
                "Sewing Line A",
                "Bay 1",
                now_iso,
                "Maintenance",
                1,
            ),
            (
                "ST-02",
                "Overlock Machine",
                "Overlock",
                "Sewing Line A",
                "Bay 2",
                now_iso,
                "Maintenance",
                1,
            ),
            (
                "ST-03",
                "Cutting Machine",
                "Rotary Cutter",
                "Cutting Room",
                "Bay 3",
                now_iso,
                "Maintenance",
                1,
            ),
        ]
        conn.executemany(
            """
            INSERT INTO Machine_Master (
                machine_id, name, type, department, location,
                installation_date, responsible_dept, active_flag
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            machines,
        )

    existing_plans = conn.execute("SELECT COUNT(*) FROM Maintenance_Plan").fetchone()[0]
    if existing_plans == 0:
        plans = [
            (
                "PL-01",
                "ST-01",
                "Hook & Feed-Dog Lubrication",
                2.0,
                None,
                config.DEFAULT_WARNING_THRESHOLD,
                now_iso,
                0.0,
                1,
            ),
            (
                "PL-02",
                "ST-02",
                "Looper Cleaning & Blade Inspection",
                3.0,
                None,
                config.DEFAULT_WARNING_THRESHOLD,
                now_iso,
                0.0,
                1,
            ),
            (
                "PL-03",
                "ST-03",
                "Blade Sharpening & Guard Calibration",
                4.0,
                7.0,
                config.DEFAULT_WARNING_THRESHOLD,
                now_iso,
                0.0,
                1,
            ),
        ]
        conn.executemany(
            """
            INSERT INTO Maintenance_Plan (
                plan_id, machine_id, activity, hour_interval, day_interval,
                warning_threshold, last_service_date, hours_at_last_service, active_flag
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            plans,
        )

    existing_techs = conn.execute("SELECT COUNT(*) FROM Technician_Master").fetchone()[0]
    if existing_techs == 0:
        techs = [
            ("SUP-01", "Tripti", "Maintenance Lead & Compliance", "Supervisor"),
            ("TECH-01", "Ambika", "Lockstitch & Overlock PM", "Technician"),
            ("TECH-02", "Rituraj", "Cutting & Electrical", "Technician"),
            ("ADM-01", "Tripti", "Plant Engineering", "Admin"),
            ("OPR-01", "Rituraj", "Line Operations", "Operator"),
        ]
        conn.executemany(
            "INSERT INTO Technician_Master (technician_id, name, skill, role) VALUES (?, ?, ?, ?)",
            techs,
        )

    # Ensure every active machine has a Station_State row
    machine_rows = conn.execute("SELECT machine_id FROM Machine_Master").fetchall()
    for row in machine_rows:
        conn.execute(
            """
            INSERT OR IGNORE INTO Station_State (
                machine_id, is_running, accumulated_hours, status,
                led_r, led_g, led_b, motor_active, relay_active,
                buzzer_muted, last_heartbeat, updated_at
            ) VALUES (?, 0, 0.0, 'NORMAL', 0, 1, 0, 0, 0, 0, NULL, ?)
            """,
            (row["machine_id"], now_iso),
        )

    # Always ensure default RFID tags exist in RFID_Tag_Registry
    for tag_uid, target, label in config.RFID_DEFAULT_TAGS:
        conn.execute(
            """
            INSERT OR IGNORE INTO RFID_Tag_Registry (tag_uid, target, label)
            VALUES (?, ?, ?)
            """,
            (normalize_uid(tag_uid), target, label),
        )


def normalize_uid(tag_uid: str) -> str:
    """Normalize an RFID UID to uppercase colon-separated hex (e.g. 'E1:E9:16:06')."""
    cleaned = "".join(ch for ch in str(tag_uid).upper() if ch in "0123456789ABCDEF")
    if len(cleaned) >= 2 and len(cleaned) % 2 == 0:
        return ":".join(cleaned[i : i + 2] for i in range(0, len(cleaned), 2))
    return str(tag_uid).strip().upper()


def lookup_rfid_tag(conn: sqlite3.Connection, tag_uid: str) -> dict[str, Any] | None:
    """Lookup a tag UID in RFID_Tag_Registry."""
    norm = normalize_uid(tag_uid)
    row = conn.execute(
        "SELECT tag_uid, target, label FROM RFID_Tag_Registry WHERE tag_uid = ?",
        (norm,),
    ).fetchone()
    return dict(row) if row is not None else None


def register_rfid_tag(
    conn: sqlite3.Connection,
    tag_uid: str,
    target: str,
    label: str,
) -> dict[str, Any]:
    """Register or update an RFID card in RFID_Tag_Registry."""
    norm_uid = normalize_uid(tag_uid)
    clean_target = str(target).strip().upper()
    clean_label = str(label).strip()
    if not norm_uid or ":" not in norm_uid:
        raise ValueError("Invalid RFID tag UID (expected hex bytes such as E1:E9:16:06).")
    if clean_target not in ("ALL", *config.STATION_IDS):
        raise ValueError(f"Invalid RFID target '{clean_target}'. Must be ALL or a station ID.")
    if not clean_label:
        raise ValueError("Card label is required.")

    conn.execute(
        """
        INSERT INTO RFID_Tag_Registry (tag_uid, target, label)
        VALUES (?, ?, ?)
        ON CONFLICT(tag_uid) DO UPDATE SET
            target = excluded.target,
            label = excluded.label
        """,
        (norm_uid, clean_target, clean_label),
    )
    return {"tag_uid": norm_uid, "target": clean_target, "label": clean_label}


def record_rfid_scan(
    conn: sqlite3.Connection,
    tag_uid: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Record an RFID tap into RFID_Scan_Log, resolving target/label from registry."""
    norm_uid = normalize_uid(tag_uid)
    reg = lookup_rfid_tag(conn, norm_uid)
    known = reg is not None
    target = reg["target"] if reg else "UNKNOWN"
    label = reg["label"] if reg else "Unregistered Tag"
    ts_iso = utc_iso(now)

    cur = conn.execute(
        """
        INSERT INTO RFID_Scan_Log (timestamp, tag_uid, target, label)
        VALUES (?, ?, ?, ?)
        """,
        (ts_iso, norm_uid, target, label),
    )
    return {
        "scan_id": int(cur.lastrowid),
        "timestamp": ts_iso,
        "tag_uid": norm_uid,
        "target": target,
        "label": label,
        "known": known,
    }


def enqueue_command(
    machine_id: str,
    command: str,
    db_path: str | Path | None = None,
    now: datetime | None = None,
) -> int:
    """Enqueue a simulated hardware button or fault command for the daemon."""
    def _insert(conn: sqlite3.Connection) -> int:
        cur = conn.execute(
            """
            INSERT INTO Hardware_Command_Queue (created_at, machine_id, command, processed)
            VALUES (?, ?, ?, 0)
            """,
            (utc_iso(now), machine_id, command),
        )
        return int(cur.lastrowid)

    return run_with_retry(_insert, db_path)


def fetch_pending_commands(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Fetch unprocessed queued hardware commands in FIFO order."""
    return conn.execute(
        """
        SELECT cmd_id, created_at, machine_id, command
        FROM Hardware_Command_Queue
        WHERE processed = 0
        ORDER BY cmd_id ASC
        """
    ).fetchall()


def mark_command_processed(conn: sqlite3.Connection, cmd_id: int) -> None:
    """Mark a queued hardware command as processed."""
    conn.execute(
        "UPDATE Hardware_Command_Queue SET processed = 1 WHERE cmd_id = ?",
        (cmd_id,),
    )


def set_system_state(
    conn: sqlite3.Connection,
    key: str,
    value: Any,
    now: datetime | None = None,
) -> None:
    """Upsert JSON-serializable operational metadata in System_State."""
    payload = value if isinstance(value, str) else json.dumps(value)
    conn.execute(
        """
        INSERT INTO System_State (key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value = excluded.value,
            updated_at = excluded.updated_at
        """,
        (key, payload, utc_iso(now)),
    )


def get_system_state(
    conn: sqlite3.Connection,
    key: str,
    default: Any = None,
) -> Any:
    """Retrieve and JSON-decode a System_State entry."""
    row = conn.execute("SELECT value FROM System_State WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    raw = row["value"]
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw


def prune_telemetry(
    conn: sqlite3.Connection,
    keep_rows: int = config.TELEMETRY_RETENTION_ROWS,
) -> None:
    """Keep only the newest N telemetry rows to protect Pi SD card storage."""
    conn.execute(
        """
        DELETE FROM Sensor_Telemetry
        WHERE telemetry_id NOT IN (
            SELECT telemetry_id
            FROM Sensor_Telemetry
            ORDER BY telemetry_id DESC
            LIMIT ?
        )
        """,
        (keep_rows,),
    )
