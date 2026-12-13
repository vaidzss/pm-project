"""Realistic local hardware simulator for Windows/desktop development and testing."""

from __future__ import annotations

import math
import random
import threading
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

import config
from hardware.base import HardwareInterface, TelemetryReading


class MockHardwareDriver(HardwareInterface):
    """Simulates GPIO RGB LEDs, Relay+NPN motor sequencing, buzzer, sensors, and OLED."""

    def __init__(
        self,
        oled_preview_path: Path | None = None,
        sequence_delay_sec: float | None = None,
        seed: int = 42,
    ) -> None:
        self._oled_preview_path = oled_preview_path or config.OLED_PREVIEW_PATH
        self._sequence_delay_sec = (
            config.MOTOR_RELAY_SEQUENCE_DELAY_SEC
            if sequence_delay_sec is None
            else float(sequence_delay_sec)
        )
        self._rng = random.Random(seed)
        self._actuator_lock = threading.Lock()
        self._button_lock = threading.Lock()
        self._leds: dict[str, tuple[int, int, int]] = {
            mid: (0, 0, 0) for mid in config.STATION_IDS
        }
        self._pending_buttons: list[tuple[str, str]] = []
        self._pending_rfid: list[str] = []
        self._relay_active = False
        self._motor_active = False
        self._motor_duty = 0.0
        self._buzzer_active = False
        self._beep_events: list[dict[str, Any]] = []
        self._oled_lines: list[str] = []
        self._tick_counter = 0
        self._ambient_temp_c = 26.5
        self._fault_over_temp = False
        self._fault_over_current = False
        self._override_current_ma: float | None = None
        self._failed_sensors: set[str] = set()
        self._sequence_log: list[str] = []
        self._sequence_timestamps: list[tuple[str, float]] = []
        self._initialized = False

    def setup(self) -> None:
        with self._actuator_lock:
            self._relay_active = False
            self._motor_active = False
            self._motor_duty = 0.0
            self._buzzer_active = False
            for mid in config.STATION_IDS:
                self._leds[mid] = (0, 0, 0)
            self._initialized = True

    def cleanup(self) -> None:
        self.set_motor_and_relay(False)
        with self._actuator_lock:
            self._buzzer_active = False
            for mid in config.STATION_IDS:
                self._leds[mid] = (0, 0, 0)
            self._initialized = False

    def push_button_event(self, machine_id: str, command: str) -> None:
        """Simulate a physical button press directly (used in integration tests)."""
        with self._button_lock:
            self._pending_buttons.append((machine_id, command))

    def push_rfid_scan(self, tag_uid: str) -> None:
        """Simulate an RFID card tap directly (used in mock mode and tests)."""
        with self._button_lock:
            self._pending_rfid.append(tag_uid)

    def inject_fault(
        self,
        over_temp: bool | None = None,
        over_current: bool | None = None,
        current_ma_override: float | None = None,
    ) -> None:
        """Inject or clear simulated thermal / over-current fault conditions."""
        if over_temp is not None:
            self._fault_over_temp = over_temp
        if over_current is not None:
            self._fault_over_current = over_current
        if current_ma_override is not None:
            self._override_current_ma = float(current_ma_override)

    def inject_sensor_failure(self, sensor_name: str, failed: bool = True) -> None:
        """Simulate an unplugged/broken sensor ('ina219', 'mpu6050', 'ds18b20', 'oled')."""
        key = sensor_name.lower()
        if failed:
            self._failed_sensors.add(key)
        else:
            self._failed_sensors.discard(key)

    def clear_faults(self) -> None:
        self._fault_over_temp = False
        self._fault_over_current = False
        self._override_current_ma = None
        self._failed_sensors.clear()

    def poll_buttons(self) -> list[tuple[str, str]]:
        with self._button_lock:
            events = list(self._pending_buttons)
            self._pending_buttons.clear()
            return events

    def poll_rfid(self) -> list[str]:
        with self._button_lock:
            uids = list(self._pending_rfid)
            self._pending_rfid.clear()
            return uids

    def set_station_led(self, machine_id: str, r: int, g: int, b: int) -> None:
        with self._actuator_lock:
            self._leds[machine_id] = (1 if r else 0, 1 if g else 0, 1 if b else 0)

    def set_motor_and_relay(self, motor_on: bool) -> tuple[bool, bool]:
        """Enforce mandatory Relay/NPN sequencing on state transitions."""
        with self._actuator_lock:
            if motor_on and not (self._relay_active and self._motor_active):
                # Motor ON sequence: energize Relay (GPIO7) -> sleep 0.05s -> NPN (GPIO18) ON
                self._relay_active = True
                self._sequence_log.append("RELAY_ON")
                self._sequence_timestamps.append(("RELAY_ON", time.monotonic()))
                if self._sequence_delay_sec > 0:
                    time.sleep(self._sequence_delay_sec)
                self._motor_active = True
                self._motor_duty = config.MOTOR_PWM_DUTY
                self._sequence_log.append("NPN_ON")
                self._sequence_timestamps.append(("NPN_ON", time.monotonic()))
            elif not motor_on and (self._relay_active or self._motor_active):
                # Motor OFF / Safety Trip sequence: NPN (GPIO18) OFF -> sleep 0.05s -> Relay (GPIO7) OFF
                self._motor_active = False
                self._motor_duty = 0.0
                self._sequence_log.append("NPN_OFF")
                self._sequence_timestamps.append(("NPN_OFF", time.monotonic()))
                if self._sequence_delay_sec > 0:
                    time.sleep(self._sequence_delay_sec)
                self._relay_active = False
                self._sequence_log.append("RELAY_OFF")
                self._sequence_timestamps.append(("RELAY_OFF", time.monotonic()))

            return self._relay_active, self._motor_active

    def beep(self, count: int = 1, duration_sec: float = 0.08, gap_sec: float = 0.08) -> None:
        capped_dur = min(max(0.01, float(duration_sec)), config.BUZZER_MAX_PULSE_SEC)
        with self._actuator_lock:
            self._buzzer_active = True
            self._beep_events.append(
                {
                    "count": count,
                    "duration_sec": capped_dur,
                    "gap_sec": gap_sec,
                    "timestamp": time.time(),
                }
            )
            self._buzzer_active = False

    def read_telemetry(self, any_station_running: bool) -> TelemetryReading:
        self._tick_counter += 1
        phase = self._tick_counter * 0.45

        # DS18B20 temperature simulation
        if "ds18b20" in self._failed_sensors:
            temp_c = None
            ds_health = "UNAVAILABLE"
        else:
            target_temp = 39.5 if (self._motor_active or any_station_running) else 26.5
            self._ambient_temp_c += (target_temp - self._ambient_temp_c) * 0.12
            temp_c = round(self._ambient_temp_c + self._rng.uniform(-0.25, 0.25), 2)
            if self._fault_over_temp:
                temp_c = round(config.MAX_TEMP_C + 14.5 + self._rng.uniform(0.0, 1.5), 2)
            ds_health = "OK"

        # INA219 simulation
        if "ina219" in self._failed_sensors:
            bus_voltage_v = None
            current_ma = None
            power_mw = None
            ina_health = "UNAVAILABLE"
        elif not self._relay_active:
            bus_voltage_v = 0.0
            current_ma = 0.0
            power_mw = 0.0
            ina_health = "OK (Relay Off)"
        else:
            bus_voltage_v = round(5.02 + self._rng.uniform(-0.04, 0.04), 3)
            if self._override_current_ma is not None:
                current_ma = round(self._override_current_ma, 1)
            elif self._fault_over_current:
                current_ma = round(config.HARD_OVERCURRENT_MA + 250.0 + self._rng.uniform(0.0, 50.0), 1)
            elif self._motor_active:
                base_ma = 360.0 * max(0.2, self._motor_duty)
                current_ma = round(
                    base_ma + 22.0 * math.sin(phase) + self._rng.uniform(-10.0, 10.0),
                    1,
                )
            else:
                current_ma = round(self._rng.uniform(0.0, 1.5), 1)
            power_mw = round(bus_voltage_v * current_ma, 1)
            ina_health = "OK"

        # MPU6050 simulation
        if "mpu6050" in self._failed_sensors:
            accel_rms_g = None
            gyro_rms_dps = None
            mpu_health = "UNAVAILABLE"
        else:
            if self._motor_active or any_station_running:
                accel_rms_g = round(
                    0.24 + 0.06 * abs(math.sin(phase * 1.7)) + self._rng.uniform(-0.02, 0.03),
                    3,
                )
                gyro_rms_dps = round(
                    18.5 + 4.5 * abs(math.cos(phase * 1.3)) + self._rng.uniform(-1.2, 1.2),
                    2,
                )
            else:
                accel_rms_g = round(0.015 + self._rng.uniform(0.0, 0.01), 3)
                gyro_rms_dps = round(0.4 + self._rng.uniform(0.0, 0.3), 2)
            mpu_health = "OK"

        oled_health = "UNAVAILABLE" if "oled" in self._failed_sensors else "OK (Virtual)"
        rfid_health = (
            "DISABLED"
            if not config.RFID_ENABLED
            else ("UNAVAILABLE" if "rfid" in self._failed_sensors else "OK (Mock)")
        )

        return TelemetryReading(
            temp_c=temp_c,
            current_ma=current_ma,
            bus_voltage_v=bus_voltage_v,
            power_mw=power_mw,
            accel_rms_g=accel_rms_g,
            gyro_rms_dps=gyro_rms_dps,
            sensor_health={
                "ds18b20": ds_health,
                "ina219": ina_health,
                "mpu6050": mpu_health,
                "oled": oled_health,
                "rfid": rfid_health,
            },
        )

    def render_oled(self, lines: list[str]) -> str | None:
        self._oled_lines = list(lines[:5])
        if "oled" in self._failed_sensors:
            return None
        try:
            img = Image.new("RGB", (config.OLED_WIDTH * 2, config.OLED_HEIGHT * 2), (8, 12, 20))
            draw = ImageDraw.Draw(img)
            font = ImageFont.load_default()
            draw.rectangle([(0, 0), (config.OLED_WIDTH * 2 - 1, 24)], fill=(14, 24, 38))
            y = 4
            for idx, text in enumerate(self._oled_lines):
                color = (255, 210, 64) if idx == 0 else (120, 235, 255)
                draw.text((6, y), text[:24], fill=color, font=font)
                y += 22
            draw.rectangle([(0, 0), (config.OLED_WIDTH * 2 - 1, config.OLED_HEIGHT * 2 - 1)], outline=(50, 90, 120))
            self._oled_preview_path.parent.mkdir(parents=True, exist_ok=True)
            img.save(self._oled_preview_path)
            return str(self._oled_preview_path)
        except Exception:
            return None

    def get_state_snapshot(self) -> dict[str, Any]:
        with self._actuator_lock:
            return {
                "mode": "mock",
                "initialized": self._initialized,
                "leds": dict(self._leds),
                "relay_active": self._relay_active,
                "motor_active": self._motor_active,
                "motor_duty": self._motor_duty,
                "buzzer_active": self._buzzer_active,
                "oled_lines": list(self._oled_lines),
                "beep_count": len(self._beep_events),
                "sequence_log": list(self._sequence_log),
                "sequence_timestamps": list(self._sequence_timestamps),
                "fault_over_temp": self._fault_over_temp,
                "fault_over_current": self._fault_over_current,
            }
