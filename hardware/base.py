"""Abstract hardware interface and shared telemetry structures."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class TelemetryReading:
    """Snapshot of all physical or simulated sensors for one daemon tick."""

    temp_c: float | None = None
    current_ma: float | None = None
    bus_voltage_v: float | None = None
    power_mw: float | None = None
    accel_rms_g: float | None = None
    gyro_rms_dps: float | None = None
    sensor_health: dict[str, str] = field(default_factory=dict)


class HardwareInterface(ABC):
    """Hardware abstraction layer implemented by MockHardwareDriver and RpiHardwareDriver."""

    @abstractmethod
    def setup(self) -> None:
        """Initialize GPIO, I2C, 1-Wire, or simulator resources."""

    @abstractmethod
    def cleanup(self) -> None:
        """Safely power down actuators (NPN first, then Relay) and release resources."""

    @abstractmethod
    def poll_buttons(self) -> list[tuple[str, str]]:
        """Return buffered physical button events as (machine_id, command) tuples."""

    def poll_rfid(self) -> list[str]:
        """Non-blocking poll returning any detected RFID UID strings (e.g. 'E1:E9:16:06')."""
        return []

    @abstractmethod
    def set_station_led(self, machine_id: str, r: int, g: int, b: int) -> None:
        """Set logical RGB state (0 or 1 per channel) for a station's RGB LED."""

    @abstractmethod
    def set_motor_and_relay(self, motor_on: bool) -> tuple[bool, bool]:
        """Safely transition Relay and Motor NPN with mandatory sequencing delay.

        Returns (relay_active, motor_active).
        """

    @abstractmethod
    def beep(self, count: int = 1, duration_sec: float = 0.08, gap_sec: float = 0.08) -> None:
        """Pulse the 5V active buzzer count times."""

    @abstractmethod
    def read_telemetry(self, any_station_running: bool) -> TelemetryReading:
        """Read DS18B20, INA219, and MPU6050 gracefully without raising on sensor loss."""

    @abstractmethod
    def render_oled(self, lines: list[str]) -> str | None:
        """Render lines onto the 128x64 SSD1306 OLED (or virtual OLED preview)."""

    @abstractmethod
    def get_state_snapshot(self) -> dict[str, Any]:
        """Return current hardware state snapshot for diagnostics and tests."""
