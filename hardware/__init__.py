"""Hardware abstraction package with factory for mock and Raspberry Pi drivers."""

from __future__ import annotations

import config
from hardware.base import HardwareInterface, TelemetryReading


def create_driver(mode: str | None = None) -> HardwareInterface:
    """Instantiate the configured hardware driver ('mock' or 'rpi')."""
    selected = (mode or config.HARDWARE_MODE).strip().lower()
    if selected == "mock":
        from hardware.mock_driver import MockHardwareDriver

        return MockHardwareDriver()
    if selected == "rpi":
        from hardware.rpi_driver import RpiHardwareDriver

        return RpiHardwareDriver()
    raise ValueError(f"Unsupported HARDWARE_MODE '{selected}'. Expected 'mock' or 'rpi'.")


__all__ = ["HardwareInterface", "TelemetryReading", "create_driver"]
