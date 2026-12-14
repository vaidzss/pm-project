"""Raspberry Pi 3 B+ hardware driver (GPIO via gpiozero, I2C via smbus2, OLED via luma.oled).

All Linux/Pi-only packages are imported lazily inside this module so Windows local
execution and tests never fail on missing Raspberry Pi libraries.
"""

from __future__ import annotations

import glob
import logging
import math
import queue
import struct
import threading
import time
from typing import Any

import config
from hardware.base import HardwareInterface, TelemetryReading

logger = logging.getLogger(__name__)


def decode_ina219_registers(
    bus_voltage_bytes: bytes | list[int],
    shunt_voltage_bytes: bytes | list[int],
    shunt_ohms: float = config.INA219_SHUNT_OHMS,
) -> tuple[float, float, float]:
    """Decode big-endian INA219 Bus Voltage (0x02) and Shunt Voltage (0x01) bytes.

    - Bus Voltage (0x02): bits [15:3] * 4 mV/LSB -> Volts.
    - Shunt Voltage (0x01): signed 16-bit two's complement * 10 uV/LSB (0.01 mV/LSB).
      I (mA) = V_shunt (mV) / R_shunt (Ohms).
    Returns (bus_voltage_v, current_ma, power_mw).
    """
    if shunt_ohms <= 0:
        raise ValueError("shunt_ohms must be positive")
    raw_bus = struct.unpack(">H", bytes(bus_voltage_bytes[:2]))[0]
    raw_shunt = struct.unpack(">h", bytes(shunt_voltage_bytes[:2]))[0]

    bus_voltage_v = round(((raw_bus >> 3) * 0.004), 3)
    shunt_mv = raw_shunt * 0.01
    current_ma = round(shunt_mv / float(shunt_ohms), 1)
    power_mw = round(bus_voltage_v * abs(current_ma), 1)
    return bus_voltage_v, current_ma, power_mw


def decode_mpu6050_registers(
    raw_14_bytes: bytes | list[int],
) -> tuple[float, float]:
    """Decode 14 big-endian bytes from MPU6050 ACCEL_XOUT_H (0x3B..0x48).

    Subtracts 1.0g static gravity from acceleration magnitude so a stationary
    sensor reads ~0.0g dynamic vibration.
    Returns (accel_rms_g, gyro_rms_dps).
    """
    if len(raw_14_bytes) < 14:
        raise ValueError("MPU6050 frame must contain 14 bytes")
    ax_raw, ay_raw, az_raw, _temp_raw, gx_raw, gy_raw, gz_raw = struct.unpack(
        ">hhhhhhh", bytes(raw_14_bytes[:14])
    )
    ax = ax_raw / 16384.0
    ay = ay_raw / 16384.0
    az = az_raw / 16384.0
    gx = gx_raw / 131.0
    gy = gy_raw / 131.0
    gz = gz_raw / 131.0

    accel_mag = math.sqrt(ax * ax + ay * ay + az * az)
    accel_rms_g = round(abs(accel_mag - 1.0), 3)
    gyro_rms_dps = round(math.sqrt((gx * gx + gy * gy + gz * gz) / 3.0), 2)
    return accel_rms_g, gyro_rms_dps


def parse_rc522_anticollision(rx_bytes: bytes | list[int]) -> str | None:
    """Validate 5-byte RC522 anticollision response [UID0..UID3, BCC] and format UID.

    Checks XOR BCC checksum (uid0 ^ uid1 ^ uid2 ^ uid3 == bcc) and returns
    uppercase colon-separated hex (e.g. 'E1:E9:16:06'), or None if invalid.
    """
    if not rx_bytes or len(rx_bytes) < 5:
        return None
    u0, u1, u2, u3, bcc = (int(b) & 0xFF for b in rx_bytes[:5])
    if (u0 ^ u1 ^ u2 ^ u3) != bcc:
        return None
    return f"{u0:02X}:{u1:02X}:{u2:02X}:{u3:02X}"


class RpiHardwareDriver(HardwareInterface):
    """Real Raspberry Pi 3 B+ GPIO, I2C (MPU6050/INA219/SSD1306), and 1-Wire (DS18B20) driver."""

    # MPU6050 registers
    _MPU_PWR_MGMT_1 = 0x6B
    _MPU_ACCEL_XOUT_H = 0x3B

    # INA219 registers
    _INA_REG_CONFIG = 0x00
    _INA_REG_SHUNTVOLTAGE = 0x01
    _INA_REG_BUSVOLTAGE = 0x02
    _INA_REG_POWER = 0x03
    _INA_REG_CURRENT = 0x04
    _INA_REG_CALIBRATION = 0x05

    # RC522 registers & commands
    _RC_COMMAND_REG = 0x01
    _RC_COMM_IRQ_REG = 0x04
    _RC_ERROR_REG = 0x06
    _RC_FIFO_DATA_REG = 0x09
    _RC_FIFO_LEVEL_REG = 0x0A
    _RC_BIT_FRAMING_REG = 0x0D
    _RC_MODE_REG = 0x11
    _RC_TX_CONTROL_REG = 0x14
    _RC_TX_ASK_REG = 0x15
    _RC_RF_CFG_REG = 0x26
    _RC_TMODE_REG = 0x2A
    _RC_TPRESCALER_REG = 0x2B
    _RC_TRELOAD_H_REG = 0x2C
    _RC_TRELOAD_L_REG = 0x2D
    _RC_VERSION_REG = 0x37
    _RC_PCD_IDLE = 0x00
    _RC_PCD_TRANSCEIVE = 0x0C
    _RC_PCD_RESETPHASE = 0x0F
    _RC_VALID_VERSIONS = (0x82, 0x91, 0x92)

    def __init__(self) -> None:
        self._event_queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._rfid_queue: queue.Queue[str] = queue.Queue(maxsize=16)
        self._actuator_lock = threading.Lock()
        self._ds_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._buzzer_queue: queue.Queue[tuple[int, float, float]] = queue.Queue(maxsize=8)

        self._leds: dict[str, tuple[Any, Any, Any]] = {}
        self._led_states: dict[str, tuple[int, int, int]] = {
            mid: (0, 0, 0) for mid in config.STATION_IDS
        }
        self._buttons: list[Any] = []
        self._relay: Any = None
        self._motor_npn: Any = None
        self._buzzer: Any = None
        self._bus: Any = None
        self._oled: Any = None
        self._spi: Any = None
        self._rfid_rst: Any = None
        self._relay_active = False
        self._motor_active = False
        self._oled_lines: list[str] = []
        self._mpu_ready = False
        self._ina_ready = False
        self._oled_ready = False
        self._rfid_ready = False

        self._cached_temp_c: float | None = None
        self._cached_ds_status: str = "UNAVAILABLE"
        self._ds_thread: threading.Thread | None = None
        self._buzzer_thread: threading.Thread | None = None
        self._rfid_thread: threading.Thread | None = None

    def setup(self) -> None:
        from gpiozero import Button, Device, DigitalOutputDevice, LED, PWMOutputDevice

        # Gracefully configure pin factory: prefer lgpio if installed, else default fallback
        try:
            from gpiozero.pins.lgpio import LGPIOFactory

            Device.pin_factory = LGPIOFactory()
        except Exception as exc:
            logger.warning(
                "lgpio pin factory unavailable (%s); falling back to gpiozero default factory.",
                exc,
            )

        self._stop_event.clear()
        active_high_led = not config.RGB_COMMON_ANODE

        with self._actuator_lock:
            # Initialize EVERY output pin explicitly OFF first so nothing glitches at startup
            for mid, pinout in config.STATION_PINOUTS.items():
                led_r = LED(pinout.led_r, active_high=active_high_led, initial_value=False)
                led_g = LED(pinout.led_g, active_high=active_high_led, initial_value=False)
                led_b = LED(pinout.led_b, active_high=active_high_led, initial_value=False)
                self._leds[mid] = (led_r, led_g, led_b)
                self._led_states[mid] = (0, 0, 0)

                btn_run = Button(
                    pinout.btn_run_stop,
                    pull_up=True,
                    bounce_time=config.BUTTON_BOUNCE_SEC,
                )
                btn_done = Button(
                    pinout.btn_done,
                    pull_up=True,
                    bounce_time=config.BUTTON_BOUNCE_SEC,
                )

                btn_run.when_pressed = self._make_btn_callback(mid, config.CMD_RUN_STOP)
                btn_done.when_pressed = self._make_btn_callback(mid, config.CMD_DONE)
                self._buttons.extend([btn_run, btn_done])

            # Relay: IN on GPIO7, active-LOW by default -> initial_value=False keeps coil de-energized
            self._relay = DigitalOutputDevice(
                config.RELAY_PIN,
                active_high=not config.RELAY_ACTIVE_LOW,
                initial_value=False,
            )

            # DC Motor Switch: Low-side NPN BJT on GPIO18 (active-HIGH) -> initial_value=0.0 OFF
            self._motor_npn = PWMOutputDevice(
                config.MOTOR_NPN_PIN,
                active_high=True,
                initial_value=0.0,
                frequency=1000,
            )

            # Active 5V Buzzer: Low-side NPN transistor on GPIO15 (active-HIGH) -> OFF
            self._buzzer = DigitalOutputDevice(
                config.BUZZER_PIN,
                active_high=True,
                initial_value=False,
            )
            self._relay_active = False
            self._motor_active = False

        self._init_i2c_devices()
        if config.RFID_ENABLED:
            self._init_rc522(DigitalOutputDevice)

        # Non-blocking background DS18B20 1-Wire worker (750ms conversion never stalls 1 Hz loop)
        self._ds_thread = threading.Thread(
            target=self._ds18b20_poll_loop,
            name="ds18b20-poller",
            daemon=True,
        )
        self._ds_thread.start()

        # Non-blocking bounded-pulse buzzer worker
        self._buzzer_thread = threading.Thread(
            target=self._buzzer_worker_loop,
            name="buzzer-worker",
            daemon=True,
        )
        self._buzzer_thread.start()

        # Fast 10 Hz background RC522 RFID polling thread so brief taps are never missed
        if config.RFID_ENABLED and self._rfid_ready:
            self._rfid_thread = threading.Thread(
                target=self._rfid_poll_loop,
                name="rc522-poller",
                daemon=True,
            )
            self._rfid_thread.start()

    def _make_btn_callback(self, machine_id: str, command: str):
        # Callback runs in gpiozero background thread: ONLY enqueue event, never touch SQLite/motor!
        def _callback() -> None:
            self._event_queue.put((machine_id, command))

        return _callback

    def _init_i2c_devices(self) -> None:
        try:
            import smbus2

            self._bus = smbus2.SMBus(config.I2C_BUS_ID)
        except Exception as exc:
            logger.warning("Failed to open I2C bus %s: %s", config.I2C_BUS_ID, exc)
            self._bus = None

        if self._bus is not None:
            self._init_mpu6050()
            self._init_ina219()

        try:
            from luma.core.interface.serial import i2c
            from luma.oled.device import ssd1306

            serial = i2c(port=config.I2C_BUS_ID, address=config.OLED_ADDR)
            self._oled = ssd1306(
                serial,
                width=config.OLED_WIDTH,
                height=config.OLED_HEIGHT,
            )
            self._oled_ready = True
        except Exception as exc:
            logger.warning("SSD1306 OLED (0x%02X) unavailable: %s", config.OLED_ADDR, exc)
            self._oled_ready = False

    def _init_mpu6050(self) -> None:
        try:
            self._bus.write_byte_data(config.MPU6050_ADDR, self._MPU_PWR_MGMT_1, 0x00)
            self._mpu_ready = True
        except Exception as exc:
            logger.warning("MPU6050 (0x%02X) unavailable: %s", config.MPU6050_ADDR, exc)
            self._mpu_ready = False

    def _init_ina219(self) -> None:
        try:
            # Current_LSB = 0.0001 A (0.1 mA/bit) -> cal = trunc(0.04096 / (0.0001 * R_shunt))
            cal_val = int(0.04096 / (0.0001 * float(config.INA219_SHUNT_OHMS)))
            self._write_word_be(config.INA219_ADDR, self._INA_REG_CALIBRATION, cal_val)
            # Config: 32V range, +/-320mV PGA, 12-bit bus & shunt ADC, continuous
            self._write_word_be(config.INA219_ADDR, self._INA_REG_CONFIG, 0x399F)
            self._ina_ready = True
        except Exception as exc:
            logger.warning("INA219 (0x%02X) unavailable: %s", config.INA219_ADDR, exc)
            self._ina_ready = False

    def _write_word_be(self, addr: int, reg: int, value: int) -> None:
        msb = (value >> 8) & 0xFF
        lsb = value & 0xFF
        self._bus.write_i2c_block_data(addr, reg, [msb, lsb])

    def _read_bytes(self, addr: int, reg: int, length: int) -> bytes:
        return bytes(self._bus.read_i2c_block_data(addr, reg, length))

    def _rc522_write_reg(self, reg: int, val: int) -> None:
        self._spi.xfer2([((reg << 1) & 0x7E), val & 0xFF])

    def _rc522_read_reg(self, reg: int) -> int:
        resp = self._spi.xfer2([(((reg << 1) & 0x7E) | 0x80), 0x00])
        return int(resp[1]) & 0xFF

    def _init_rc522(self, digital_output_cls) -> None:
        try:
            import spidev

            self._rfid_rst = digital_output_cls(
                config.RFID_RST_PIN,
                active_high=True,
                initial_value=False,
            )
            time.sleep(0.01)
            self._rfid_rst.on()
            time.sleep(0.05)

            spi = spidev.SpiDev()
            spi.open(config.RFID_SPI_BUS, config.RFID_SPI_DEVICE)
            spi.max_speed_hz = config.RFID_SPI_MAX_SPEED_HZ
            spi.mode = 0
            self._spi = spi

            # Soft reset
            self._rc522_write_reg(self._RC_COMMAND_REG, self._RC_PCD_RESETPHASE)
            time.sleep(0.05)

            version = self._rc522_read_reg(self._RC_VERSION_REG)
            if version not in self._RC_VALID_VERSIONS:
                logger.warning(
                    "RC522 unexpected VersionReg 0x%02X (expected 0x82/0x91/0x92); RFID disabled.",
                    version,
                )
                self._rfid_ready = False
                return

            # Timer & RF initialization
            self._rc522_write_reg(self._RC_TMODE_REG, 0x8D)
            self._rc522_write_reg(self._RC_TPRESCALER_REG, 0x3E)
            self._rc522_write_reg(self._RC_TRELOAD_L_REG, 30)
            self._rc522_write_reg(self._RC_TRELOAD_H_REG, 0)
            self._rc522_write_reg(self._RC_TX_ASK_REG, 0x40)
            self._rc522_write_reg(self._RC_MODE_REG, 0x3D)
            self._rc522_write_reg(self._RC_RF_CFG_REG, 0x70)

            tx_ctrl = self._rc522_read_reg(self._RC_TX_CONTROL_REG)
            if (tx_ctrl & 0x03) != 0x03:
                self._rc522_write_reg(self._RC_TX_CONTROL_REG, tx_ctrl | 0x03)

            self._rfid_ready = True
            logger.info("RC522 RFID initialized on /dev/spidev%d.%d (VersionReg=0x%02X)",
                        config.RFID_SPI_BUS, config.RFID_SPI_DEVICE, version)
        except Exception as exc:
            logger.warning("RC522 RFID unavailable (%s); continuing without RFID.", exc)
            self._rfid_ready = False

    def _rc522_transceive(self, tx_data: list[int], tx_bits: int = 0) -> list[int] | None:
        self._rc522_write_reg(self._RC_COMMAND_REG, self._RC_PCD_IDLE)
        self._rc522_write_reg(self._RC_COMM_IRQ_REG, 0x7F)
        self._rc522_write_reg(self._RC_FIFO_LEVEL_REG, 0x80)  # flush FIFO

        for b in tx_data:
            self._rc522_write_reg(self._RC_FIFO_DATA_REG, b)

        self._rc522_write_reg(self._RC_BIT_FRAMING_REG, tx_bits & 0x07)
        self._rc522_write_reg(self._RC_COMMAND_REG, self._RC_PCD_TRANSCEIVE)
        self._rc522_write_reg(self._RC_BIT_FRAMING_REG, (tx_bits & 0x07) | 0x80)

        deadline = time.monotonic() + 0.025
        irq = 0
        while time.monotonic() < deadline:
            irq = self._rc522_read_reg(self._RC_COMM_IRQ_REG)
            if irq & 0x31:  # RxIRq (0x20), IdleIRq (0x10), or TimerIRq (0x01)
                break

        self._rc522_write_reg(self._RC_BIT_FRAMING_REG, tx_bits & 0x07)
        if not (irq & 0x30):
            return None
        if self._rc522_read_reg(self._RC_ERROR_REG) & 0x1B:
            return None

        fifo_len = min(16, self._rc522_read_reg(self._RC_FIFO_LEVEL_REG))
        return [self._rc522_read_reg(self._RC_FIFO_DATA_REG) for _ in range(fifo_len)]

    def _poll_rfid_once(self) -> list[str]:
        """Single non-blocking WUPA + anticollision read on SPI0."""
        if not config.RFID_ENABLED or not self._rfid_ready or self._spi is None:
            return []
        try:
            atqa = self._rc522_transceive([0x52], tx_bits=7)
            if not atqa or len(atqa) < 2:
                return []
            anticol = self._rc522_transceive([0x93, 0x20], tx_bits=0)
            uid = parse_rc522_anticollision(anticol or [])
            return [uid] if uid else []
        except Exception as exc:
            logger.warning("RC522 poll error (%s); continuing.", exc)
            return []

    def _rfid_poll_loop(self) -> None:
        while not self._stop_event.is_set():
            uids = self._poll_rfid_once()
            for uid in uids:
                try:
                    self._rfid_queue.put_nowait(uid)
                except queue.Full:
                    pass
            self._stop_event.wait(0.1)

    def poll_rfid(self) -> list[str]:
        """Return all buffered RFID UIDs captured by the 10 Hz RC522 background poller."""
        if not config.RFID_ENABLED or not self._rfid_ready:
            return []
        if self._rfid_thread is None or not self._rfid_thread.is_alive():
            return self._poll_rfid_once()
        uids: list[str] = []
        while True:
            try:
                uids.append(self._rfid_queue.get_nowait())
            except queue.Empty:
                break
        return uids

    def cleanup(self) -> None:
        self._stop_event.set()
        try:
            self.set_motor_and_relay(False)
        except Exception:
            pass

        with self._actuator_lock:
            if self._buzzer is not None:
                try:
                    self._buzzer.off()
                except Exception:
                    pass
            for mid, rgb in self._leds.items():
                for ch in rgb:
                    try:
                        ch.off()
                    except Exception:
                        pass
                self._led_states[mid] = (0, 0, 0)

            for dev in (self._buzzer, self._motor_npn, self._relay):
                if dev is not None:
                    try:
                        dev.close()
                    except Exception:
                        pass
            for rgb in self._leds.values():
                for ch in rgb:
                    try:
                        ch.close()
                    except Exception:
                        pass
            for btn in self._buttons:
                try:
                    btn.close()
                except Exception:
                    pass
            if self._bus is not None:
                try:
                    self._bus.close()
                except Exception:
                    pass
            if self._spi is not None:
                try:
                    self._spi.close()
                except Exception:
                    pass
            if self._rfid_rst is not None:
                try:
                    self._rfid_rst.off()
                    self._rfid_rst.close()
                except Exception:
                    pass

    def poll_buttons(self) -> list[tuple[str, str]]:
        events: list[tuple[str, str]] = []
        while True:
            try:
                events.append(self._event_queue.get_nowait())
            except queue.Empty:
                break
        return events

    def set_station_led(self, machine_id: str, r: int, g: int, b: int) -> None:
        with self._actuator_lock:
            rgb = self._leds.get(machine_id)
            if rgb is None:
                return
            vals = (1 if r else 0, 1 if g else 0, 1 if b else 0)
            for device, flag in zip(rgb, vals):
                if flag:
                    device.on()
                else:
                    device.off()
            self._led_states[machine_id] = vals

    def set_motor_and_relay(self, motor_on: bool) -> tuple[bool, bool]:
        """Thread-safe mandatory sequencing:
        - ON:  Relay ON -> sleep(0.05) -> NPN ON
        - OFF: NPN OFF -> sleep(0.05) -> Relay OFF
        """
        with self._actuator_lock:
            if motor_on and not (self._relay_active and self._motor_active):
                if self._relay is not None:
                    self._relay.on()
                self._relay_active = True
                time.sleep(config.MOTOR_RELAY_SEQUENCE_DELAY_SEC)
                if self._motor_npn is not None:
                    self._motor_npn.value = max(0.0, min(1.0, float(config.MOTOR_PWM_DUTY)))
                self._motor_active = True
            elif not motor_on and (self._relay_active or self._motor_active):
                if self._motor_npn is not None:
                    self._motor_npn.value = 0.0
                self._motor_active = False
                time.sleep(config.MOTOR_RELAY_SEQUENCE_DELAY_SEC)
                if self._relay is not None:
                    self._relay.off()
                self._relay_active = False

            return self._relay_active, self._motor_active

    def beep(self, count: int = 1, duration_sec: float = 0.08, gap_sec: float = 0.08) -> None:
        if self._buzzer is None or self._stop_event.is_set():
            return
        capped_dur = min(max(0.01, float(duration_sec)), config.BUZZER_MAX_PULSE_SEC)
        try:
            self._buzzer_queue.put_nowait((max(1, min(5, int(count))), capped_dur, max(0.02, float(gap_sec))))
        except queue.Full:
            pass

    def _buzzer_worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                count, duration_sec, gap_sec = self._buzzer_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            for idx in range(count):
                if self._stop_event.is_set():
                    break
                with self._actuator_lock:
                    if self._buzzer is not None and not self._stop_event.is_set():
                        self._buzzer.on()
                self._stop_event.wait(duration_sec)
                with self._actuator_lock:
                    if self._buzzer is not None:
                        self._buzzer.off()
                if idx < count - 1 and not self._stop_event.is_set():
                    self._stop_event.wait(gap_sec)

    def _read_ds18b20_once(self) -> tuple[float | None, str]:
        try:
            device_files = sorted(glob.glob(config.W1_DEVICES_GLOB))
            if not device_files:
                return None, "UNAVAILABLE"
            with open(device_files[0], "r", encoding="utf-8") as fh:
                lines = fh.read().splitlines()
            if len(lines) < 2 or not lines[0].strip().endswith("YES"):
                return None, "UNAVAILABLE"
            pos = lines[1].find("t=")
            if pos == -1:
                return None, "UNAVAILABLE"
            temp_c = float(lines[1][pos + 2 :]) / 1000.0
            return round(temp_c, 2), "OK"
        except Exception as exc:
            logger.warning("DS18B20 read failed: %s", exc)
            return None, "UNAVAILABLE"

    def _ds18b20_poll_loop(self) -> None:
        while not self._stop_event.is_set():
            temp_c, status = self._read_ds18b20_once()
            with self._ds_lock:
                self._cached_temp_c = temp_c
                self._cached_ds_status = status
            self._stop_event.wait(1.0)

    def _read_ina219(self) -> tuple[float | None, float | None, float | None, str]:
        if self._bus is None:
            return None, None, None, "UNAVAILABLE"
        if not self._ina_ready:
            self._init_ina219()
        if not self._ina_ready:
            return None, None, None, "UNAVAILABLE"
        try:
            bus_bytes = self._read_bytes(config.INA219_ADDR, self._INA_REG_BUSVOLTAGE, 2)
            shunt_bytes = self._read_bytes(config.INA219_ADDR, self._INA_REG_SHUNTVOLTAGE, 2)
            bus_voltage_v, current_ma, power_mw = decode_ina219_registers(
                bus_bytes, shunt_bytes, shunt_ohms=config.INA219_SHUNT_OHMS
            )

            if not self._relay_active:
                # Relay NO disconnects 5V supply -> ~0V / ~0mA is normal idle state
                return (
                    max(0.0, current_ma),
                    max(0.0, bus_voltage_v),
                    max(0.0, power_mw),
                    "OK (Relay Off)",
                )
            return current_ma, bus_voltage_v, power_mw, "OK"
        except Exception as exc:
            logger.warning("INA219 read failed: %s", exc)
            self._ina_ready = False
            return None, None, None, "UNAVAILABLE"

    def _read_mpu6050(self) -> tuple[float | None, float | None, str]:
        if self._bus is None:
            return None, None, "UNAVAILABLE"
        if not self._mpu_ready:
            self._init_mpu6050()
        if not self._mpu_ready:
            return None, None, "UNAVAILABLE"
        try:
            raw = self._read_bytes(config.MPU6050_ADDR, self._MPU_ACCEL_XOUT_H, 14)
            accel_rms_g, gyro_rms_dps = decode_mpu6050_registers(raw)
            return accel_rms_g, gyro_rms_dps, "OK"
        except Exception as exc:
            logger.warning("MPU6050 read failed: %s", exc)
            self._mpu_ready = False
            return None, None, "UNAVAILABLE"

    def read_telemetry(self, any_station_running: bool) -> TelemetryReading:
        with self._ds_lock:
            temp_c = self._cached_temp_c
            ds_status = self._cached_ds_status

        current_ma, bus_voltage_v, power_mw, ina_status = self._read_ina219()
        accel_rms_g, gyro_rms_dps, mpu_status = self._read_mpu6050()

        return TelemetryReading(
            temp_c=temp_c,
            current_ma=current_ma,
            bus_voltage_v=bus_voltage_v,
            power_mw=power_mw,
            accel_rms_g=accel_rms_g,
            gyro_rms_dps=gyro_rms_dps,
            sensor_health={
                "ds18b20": ds_status,
                "ina219": ina_status,
                "mpu6050": mpu_status,
                "oled": "OK" if self._oled_ready else "UNAVAILABLE",
                "rfid": "DISABLED" if not config.RFID_ENABLED else ("OK" if self._rfid_ready else "UNAVAILABLE"),
            },
        )

    def render_oled(self, lines: list[str]) -> str | None:
        self._oled_lines = list(lines[:5])
        if not self._oled_ready or self._oled is None:
            return None
        try:
            from luma.core.render import canvas
            from PIL import ImageFont

            font = ImageFont.load_default()
            with canvas(self._oled) as draw:
                y = 0
                for text in self._oled_lines:
                    draw.text((0, y), text[:21], fill="white", font=font)
                    y += 12
            return "SSD1306"
        except Exception as exc:
            logger.warning("SSD1306 render failed: %s", exc)
            self._oled_ready = False
            return None

    def get_state_snapshot(self) -> dict[str, Any]:
        with self._actuator_lock:
            return {
                "mode": "rpi",
                "leds": dict(self._led_states),
                "relay_active": self._relay_active,
                "motor_active": self._motor_active,
                "oled_lines": list(self._oled_lines),
            }
