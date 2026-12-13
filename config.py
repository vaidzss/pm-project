"""Central configuration for the IoT Preventive Maintenance System.

All BCM GPIO pin numbers, I2C addresses, safety limits, timing constants,
and runtime mode flags live here. No pin numbers or thresholds should be
hardcoded in business logic, drivers, or UI modules.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("PM_DB_PATH", str(BASE_DIR / "pm_system.db")))
OLED_PREVIEW_PATH = Path(
    os.getenv("PM_OLED_PREVIEW_PATH", str(BASE_DIR / ".oled_preview.png"))
)

# Runtime Mode: "mock" (local simulator) or "rpi" (Raspberry Pi 3 B+ GPIO/I2C/1-Wire)
HARDWARE_MODE = os.getenv("HARDWARE_MODE", "rpi").strip().lower()

# Time acceleration factor for accumulated operating hours.
# 1.0 = real wall-clock hours; 360.0 = 10 real seconds per 1.0 simulated hour.
TIME_SCALE = float(os.getenv("PM_TIME_SCALE", "360.0"))

# Daemon loop & health constants
DAEMON_TICK_SEC = 1.0
STALE_TIMEOUT_SEC = 10.0
TELEMETRY_RETENTION_ROWS = 5000
OLED_CYCLE_SEC = 3.0
BUZZER_OVERDUE_INTERVAL_SEC = 15.0
BUTTON_BOUNCE_SEC = 0.25

# Hardware electrical polarity & actuator configuration
RGB_COMMON_ANODE = False
RELAY_PIN = 7  # BCM GPIO7 (Physical Pin 26) - SPI must remain disabled
RELAY_ACTIVE_LOW = True
MOTOR_NPN_PIN = 18  # BCM GPIO18 (Physical Pin 12) - Low-side NPN BJT via 1k resistor
MOTOR_PWM_DUTY = 1.0  # 1.0 = full saturation ON so NPN BJT does not overheat
MOTOR_RELAY_SEQUENCE_DELAY_SEC = 0.05  # Mandatory relay/NPN staging delay
MOTOR_MIN_TOGGLE_INTERVAL_SEC = 1.0  # Cooldown to prevent relay chatter/arcing
MOTOR_INRUSH_GRACE_SEC = 0.5  # Startup surge grace window (except hard short-circuit)
MAX_CONTINUOUS_MOTOR_RUN_SEC = 300.0  # Auto-stop timeout to protect NPN on demo table
MOTOR_STATION_ID = "ST-01"
BUZZER_PIN = 15  # BCM GPIO15 (Physical Pin 10) - Active-HIGH via NPN; disable serial console
BUZZER_MAX_PULSE_SEC = 0.3  # Hard cap on single buzzer pulse duration

# I2C Bus (GPIO2 = SDA [Pin 3], GPIO3 = SCL [Pin 5])
I2C_BUS_ID = 1
MPU6050_ADDR = 0x68
INA219_ADDR = 0x40
INA219_SHUNT_OHMS = 0.1
OLED_ADDR = 0x3C
OLED_WIDTH = 128
OLED_HEIGHT = 64

# RFID-RC522 (SPI0 CE0 + GPIO14 RST; requires dtoverlay=spi0-1cs so GPIO7 remains free for Relay)
RFID_ENABLED = True
RFID_SPI_BUS = 0
RFID_SPI_DEVICE = 0  # /dev/spidev0.0 (CE0 = GPIO8, Pin 24)
RFID_SPI_MAX_SPEED_HZ = 1_000_000
RFID_RST_PIN = 14  # BCM GPIO14 (Physical Pin 8)
RFID_DEBOUNCE_SEC = 2.0
RFID_OLED_HOLD_SEC = 3.0
RFID_DEFAULT_TAGS: tuple[tuple[str, str, str], ...] = (
    ("E1:E9:16:06", "ALL", "Master All-Machines Card"),
)

# 1-Wire Bus
DS18B20_PIN = 4  # BCM GPIO4 (Physical Pin 7) with 4.7k pull-up resistor
W1_DEVICES_GLOB = "/sys/bus/w1/devices/28-*/w1_slave"

# Safety interlock limits
MAX_TEMP_C = 60.0
MAX_MOTOR_CURRENT_MA = 600.0  # Sustained over-current threshold (2 consecutive samples post-grace)
HARD_OVERCURRENT_MA = 1200.0  # Immediate short-circuit cutoff (even during inrush grace)
MAX_CURRENT_MA = MAX_MOTOR_CURRENT_MA

# Maintenance scheduling defaults
DEFAULT_WARNING_THRESHOLD = 0.75
DEFAULT_LABOUR_RATE = 250.0  # INR/hr default technician rate

# Status constants
STATUS_NORMAL = "NORMAL"
STATUS_DUE_SOON = "DUE_SOON"
STATUS_OVERDUE = "OVERDUE"
STATUS_AWAITING_VERIFICATION = "AWAITING_VERIFICATION"

STATUS_PRIORITY = {
    STATUS_NORMAL: 0,
    STATUS_DUE_SOON: 1,
    STATUS_OVERDUE: 2,
}

# RGB LED color mapping (R, G, B) in logical 0/1 form
LED_COLORS: dict[str, tuple[int, int, int]] = {
    STATUS_NORMAL: (0, 1, 0),
    STATUS_DUE_SOON: (1, 1, 0),
    STATUS_OVERDUE: (1, 0, 0),
    STATUS_AWAITING_VERIFICATION: (0, 0, 1),
}

# Work Order lifecycle states
WO_OPEN = "Open"
WO_ASSIGNED = "Assigned"
WO_IN_PROGRESS = "In Progress"
WO_AWAITING_VERIFICATION = "Awaiting Verification"
WO_DEFERRED = "Deferred"
WO_COMPLETED = "Completed"
WO_CANCELLED = "Cancelled"

ACTIVE_WO_STATUSES = (
    WO_OPEN,
    WO_ASSIGNED,
    WO_IN_PROGRESS,
    WO_AWAITING_VERIFICATION,
    WO_DEFERRED,
)

# Command queue constants
CMD_RUN_STOP = "RUN_STOP"
CMD_DONE = "DONE"
CMD_INJECT_OVER_TEMP = "INJECT_OVER_TEMP"
CMD_INJECT_OVER_CURRENT = "INJECT_OVER_CURRENT"
CMD_CLEAR_FAULTS = "CLEAR_FAULTS"
CMD_RESET_SAFETY_INTERLOCK = "RESET_SAFETY_INTERLOCK"
CMD_MUTE_BUZZER = "MUTE_BUZZER"
CMD_UNMUTE_BUZZER = "UNMUTE_BUZZER"
CMD_SIMULATE_RFID = "SIMULATE_RFID"


@dataclass(frozen=True)
class StationPinout:
    """BCM GPIO mapping for a single manufacturing station."""

    machine_id: str
    display_name: str
    led_r: int
    led_g: int
    led_b: int
    btn_run_stop: int
    btn_done: int


STATION_PINOUTS: dict[str, StationPinout] = {
    "ST-01": StationPinout(
        machine_id="ST-01",
        display_name="Lockstitch",
        led_r=22,  # Pin 15
        led_g=17,  # Pin 11
        led_b=27,  # Pin 13
        btn_run_stop=19,  # Pin 35
        btn_done=5,  # Pin 29
    ),
    "ST-02": StationPinout(
        machine_id="ST-02",
        display_name="Overlock",
        led_r=25,  # Pin 22
        led_g=23,  # Pin 16
        led_b=24,  # Pin 18
        btn_run_stop=6,  # Pin 31
        btn_done=26,  # Pin 37
    ),
    "ST-03": StationPinout(
        machine_id="ST-03",
        display_name="Cutting",
        led_r=21,  # Pin 40
        led_g=12,  # Pin 32
        led_b=20,  # Pin 38
        btn_run_stop=16,  # Pin 36
        btn_done=13,  # Pin 33
    ),
}

STATION_IDS: tuple[str, ...] = tuple(STATION_PINOUTS.keys())
