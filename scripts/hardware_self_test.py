"""Interactive hardware self-test CLI for Raspberry Pi 3 B+ circuit verification.

Tests each subsystem one by one using exact BCM pins from config.py:
  1. I2C bus scan (0x3C OLED, 0x40 INA219, 0x68 MPU6050)
  2. DS18B20 1-Wire temperature sensor (GPIO4)
  3. MPU6050 accelerometer/gyroscope read (0x68)
  4. SSD1306 OLED 128x64 test display (0x3C)
  5. Station 1-3 RGB LEDs (individual R, G, B channel verification)
  6. Station 1-3 physical pushbuttons (RUN/STOP and DONE)
  7. Active 5V Buzzer (GPIO15)
  8. Safe Motor + Relay + INA219 staged test:
     - Energizes Relay (GPIO7) first -> verifies click
     - Reads INA219 bus voltage (~5V) while Motor NPN (GPIO18) is OFF
     - Engages Motor NPN (GPIO18) for 2 seconds and prints live INA219 current draw
     - Shuts down Motor NPN (GPIO18) FIRST -> 0.05s -> de-energizes Relay (GPIO7)
"""

from __future__ import annotations

import argparse
import atexit
import glob
import math
import signal
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import config  # noqa: E402
from hardware.rpi_driver import decode_ina219_registers, decode_mpu6050_registers  # noqa: E402

_ACTIVE_CLEANUPS: list = []


def _run_emergency_cleanup() -> None:
    while _ACTIVE_CLEANUPS:
        fn = _ACTIVE_CLEANUPS.pop()
        try:
            fn()
        except Exception:
            pass


def _register_signals() -> None:
    atexit.register(_run_emergency_cleanup)

    def _sig_handler(_signum, _frame) -> None:
        print("\n[ABORT] Signal received - forcing all actuators OFF...")
        _run_emergency_cleanup()
        sys.exit(1)

    signal.signal(signal.SIGINT, _sig_handler)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _sig_handler)


def prompt_enter(message: str = "Press Enter to continue...") -> None:
    try:
        input(f"  {message}")
    except EOFError:
        pass


def check_i2c_scan() -> None:
    print("\n[1/8] I2C Bus Scan (GPIO2 SDA, GPIO3 SCL)")
    import smbus2

    expected = {
        config.OLED_ADDR: "SSD1306 OLED",
        config.INA219_ADDR: "INA219 Current/Voltage Monitor",
        config.MPU6050_ADDR: "MPU6050 Accel/Gyro",
    }
    found: list[int] = []
    with smbus2.SMBus(config.I2C_BUS_ID) as bus:
        for addr in range(0x03, 0x78):
            try:
                bus.read_byte(addr)
                found.append(addr)
            except OSError:
                continue

    print(f"  Detected I2C addresses: {[hex(a) for a in found]}")
    for addr, label in expected.items():
        status = "FOUND" if addr in found else "MISSING"
        print(f"  - {hex(addr)} ({label}): {status}")


def check_ds18b20() -> None:
    print(f"\n[2/8] DS18B20 1-Wire Temperature Sensor (GPIO{config.DS18B20_PIN})")
    files = sorted(glob.glob(config.W1_DEVICES_GLOB))
    if not files:
        print(f"  FAIL: No 1-Wire device found matching {config.W1_DEVICES_GLOB}")
        return
    with open(files[0], "r", encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    if len(lines) >= 2 and lines[0].strip().endswith("YES") and "t=" in lines[1]:
        temp_c = float(lines[1].split("t=")[1]) / 1000.0
        print(f"  PASS: {files[0]} -> {temp_c:.2f} C")
    else:
        print(f"  FAIL: Invalid CRC or reading from {files[0]}: {lines}")


def check_mpu6050() -> None:
    print(f"\n[3/8] MPU6050 Read Test (0x{config.MPU6050_ADDR:02X})")
    import smbus2

    with smbus2.SMBus(config.I2C_BUS_ID) as bus:
        bus.write_byte_data(config.MPU6050_ADDR, 0x6B, 0x00)
        time.sleep(0.05)
        raw = bus.read_i2c_block_data(config.MPU6050_ADDR, 0x3B, 14)

    accel_rms_g, gyro_rms_dps = decode_mpu6050_registers(raw)
    print(f"  Dynamic Vibration RMS (minus 1.0g gravity): {accel_rms_g:.3f} g")
    print(f"  Gyro RMS: {gyro_rms_dps:.2f} dps")


def check_oled() -> None:
    print(f"\n[4/8] SSD1306 OLED Test (0x{config.OLED_ADDR:02X}, {config.OLED_WIDTH}x{config.OLED_HEIGHT})")
    from luma.core.interface.serial import i2c
    from luma.core.render import canvas
    from luma.oled.device import ssd1306
    from PIL import ImageFont

    serial = i2c(port=config.I2C_BUS_ID, address=config.OLED_ADDR)
    device = ssd1306(serial, width=config.OLED_WIDTH, height=config.OLED_HEIGHT)
    font = ImageFont.load_default()
    with canvas(device) as draw:
        draw.text((0, 0), "PM SYSTEM SELF-TEST", fill="white", font=font)
        draw.text((0, 16), "SSD1306 0x3C OK", fill="white", font=font)
        draw.text((0, 32), f"MODE: {config.HARDWARE_MODE.upper()}", fill="white", font=font)
        draw.text((0, 48), "RPi 3 B+ Ready", fill="white", font=font)
    print("  OLED test pattern displayed. Check screen.")
    prompt_enter("Press Enter after verifying OLED...")


def check_rgb_leds() -> None:
    print("\n[5/8] Station RGB LED Channel Test")
    from gpiozero import LED

    active_high = not config.RGB_COMMON_ANODE
    for mid, pinout in config.STATION_PINOUTS.items():
        print(
            f"  Testing {mid} ({pinout.display_name}) - "
            f"R=GPIO{pinout.led_r}, G=GPIO{pinout.led_g}, B=GPIO{pinout.led_b}"
        )
        leds = {
            "RED": LED(pinout.led_r, active_high=active_high, initial_value=False),
            "GREEN": LED(pinout.led_g, active_high=active_high, initial_value=False),
            "BLUE": LED(pinout.led_b, active_high=active_high, initial_value=False),
        }
        try:
            for color_name, dev in leds.items():
                print(f"    -> {mid} {color_name} ON")
                dev.on()
                time.sleep(0.7)
                dev.off()
        finally:
            for dev in leds.values():
                dev.close()


def check_buttons(timeout_sec: float = 10.0) -> None:
    print("\n[6/8] Station Pushbutton Test (active-LOW to GND, internal pull-up)")
    from gpiozero import Button

    for mid, pinout in config.STATION_PINOUTS.items():
        for label, pin in (
            ("RUN/STOP", pinout.btn_run_stop),
            ("DONE", pinout.btn_done),
        ):
            btn = Button(pin, pull_up=True, bounce_time=config.BUTTON_BOUNCE_SEC)
            try:
                print(f"  Press {mid} {label} button (GPIO{pin}) within {timeout_sec:.0f}s...")
                pressed = btn.wait_for_press(timeout=timeout_sec)
                print(f"    -> {'PASS (pressed)' if pressed else 'TIMEOUT (not pressed)'}")
            finally:
                btn.close()


def check_buzzer() -> None:
    print(f"\n[7/8] Active 5V Buzzer Test (GPIO{config.BUZZER_PIN}, active-HIGH via NPN)")
    from gpiozero import DigitalOutputDevice

    buzzer = DigitalOutputDevice(config.BUZZER_PIN, active_high=True, initial_value=False)
    try:
        for idx in range(2):
            buzzer.on()
            time.sleep(0.12)
            buzzer.off()
            if idx == 0:
                time.sleep(0.12)
        print("  Buzzer pulsed twice.")
    finally:
        buzzer.close()


def _ina_read_bus_and_current(bus) -> tuple[float, float]:
    cal_val = int(0.04096 / (0.0001 * float(config.INA219_SHUNT_OHMS)))
    bus.write_i2c_block_data(config.INA219_ADDR, 0x05, [(cal_val >> 8) & 0xFF, cal_val & 0xFF])
    bus.write_i2c_block_data(config.INA219_ADDR, 0x00, [0x39, 0x9F])
    time.sleep(0.02)
    bus_bytes = bytes(bus.read_i2c_block_data(config.INA219_ADDR, 0x02, 2))
    shunt_bytes = bytes(bus.read_i2c_block_data(config.INA219_ADDR, 0x01, 2))
    bus_v, cur_ma, _ = decode_ina219_registers(
        bus_bytes, shunt_bytes, shunt_ohms=config.INA219_SHUNT_OHMS
    )
    return bus_v, cur_ma


def check_motor_and_relay() -> None:
    print(
        f"\n[8/8] Relay (GPIO{config.RELAY_PIN}, active_low={config.RELAY_ACTIVE_LOW}) + "
        f"Motor NPN (GPIO{config.MOTOR_NPN_PIN}) + INA219 (0x{config.INA219_ADDR:02X}) Test"
    )
    import smbus2
    from gpiozero import DigitalOutputDevice, PWMOutputDevice

    relay = DigitalOutputDevice(
        config.RELAY_PIN,
        active_high=not config.RELAY_ACTIVE_LOW,
        initial_value=False,
    )
    motor_npn = PWMOutputDevice(
        config.MOTOR_NPN_PIN,
        active_high=True,
        initial_value=0.0,
        frequency=1000,
    )

    def _safe_motor_off() -> None:
        try:
            motor_npn.value = 0.0
            time.sleep(config.MOTOR_RELAY_SEQUENCE_DELAY_SEC)
            relay.off()
        finally:
            motor_npn.close()
            relay.close()

    _ACTIVE_CLEANUPS.append(_safe_motor_off)

    try:
        with smbus2.SMBus(config.I2C_BUS_ID) as bus:
            v_idle, i_idle = _ina_read_bus_and_current(bus)
            print(f"  0. Idle (Relay OFF, NPN OFF): Bus={v_idle:.3f}V, Current={i_idle:.1f}mA")

            print(f"  1. Energizing Relay (GPIO{config.RELAY_PIN}) -> listen for click...")
            relay.on()
            time.sleep(config.MOTOR_RELAY_SEQUENCE_DELAY_SEC)
            v_relay, i_relay = _ina_read_bus_and_current(bus)
            print(
                f"  2. Relay ON, Motor NPN OFF: Bus={v_relay:.3f}V (expect ~5V), "
                f"Current={i_relay:.1f}mA"
            )

            print(
                f"  3. Engaging Motor NPN (GPIO{config.MOTOR_NPN_PIN}, duty={config.MOTOR_PWM_DUTY}) for 2s..."
            )
            motor_npn.value = max(0.0, min(1.0, float(config.MOTOR_PWM_DUTY)))
            for step in range(4):
                time.sleep(0.5)
                v_run, i_run = _ina_read_bus_and_current(bus)
                print(
                    f"     t={(step + 1) * 0.5:.1f}s -> Bus={v_run:.3f}V, Current={i_run:.1f}mA"
                )

            print("  4. Safe shutdown: Motor NPN OFF first -> 0.05s -> Relay OFF...")
            motor_npn.value = 0.0
            time.sleep(config.MOTOR_RELAY_SEQUENCE_DELAY_SEC)
            relay.off()
            v_off, i_off = _ina_read_bus_and_current(bus)
            print(f"  5. Shutdown complete: Bus={v_off:.3f}V, Current={i_off:.1f}mA")
    finally:
        _run_emergency_cleanup()


def main() -> None:
    _register_signals()
    parser = argparse.ArgumentParser(description="Raspberry Pi 3 B+ PM System Hardware Self-Test")
    parser.add_argument(
        "--skip-buttons",
        action="store_true",
        help="Skip interactive pushbutton press prompts",
    )
    args = parser.parse_args()

    print("=== Raspberry Pi 3 B+ Hardware Self-Test ===")
    print(f"Configured HARDWARE_MODE={config.HARDWARE_MODE}, RELAY_PIN=GPIO{config.RELAY_PIN}, RELAY_ACTIVE_LOW={config.RELAY_ACTIVE_LOW}")

    steps = [
        ("I2C Scan", check_i2c_scan),
        ("DS18B20 1-Wire", check_ds18b20),
        ("MPU6050", check_mpu6050),
        ("SSD1306 OLED", check_oled),
        ("RGB LEDs", check_rgb_leds),
    ]
    if not args.skip_buttons:
        steps.append(("Pushbuttons", check_buttons))
    steps.extend(
        [
            ("Buzzer", check_buzzer),
            ("Motor + Relay + INA219", check_motor_and_relay),
        ]
    )

    for name, fn in steps:
        try:
            fn()
        except Exception as exc:
            print(f"  [ERROR] {name} failed: {exc}")

    print("\nSelf-test sequence finished.")


if __name__ == "__main__":
    main()
