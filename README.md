# IoT Preventive Maintenance Scheduling & Compliance Management System

Production-clean, deterministic rule-based Preventive Maintenance (PM) scheduling, work-order compliance verification, and live IoT telemetry platform targeting a **Raspberry Pi 3 B+** (Python 3), with a full **Windows/Desktop mock hardware simulator** for end-to-end local verification before deployment.

---

## 1. Architecture Overview

- **Two-process SQLite WAL architecture**:
  - `hardware_daemon.py`: Runs at 1 Hz. Polls physical GPIO buttons (or `Hardware_Command_Queue` in mock mode), accumulates scaled runtime hours, evaluates deterministic PM intervals, auto-creates duplicate-free Work Orders, samples sensors (`DS18B20`, `INA219`, `MPU6050`), enforces hardware safety interlocks, drives per-station RGB LEDs, cycles the 0.96" `SSD1306` OLED, and updates `last_heartbeat`.
  - `api.py` + `frontend/`: Lightweight Starlette/Uvicorn REST API serving the built React Atelier dashboard (`frontend/dist`) on port `8000` over SQLite (`PRAGMA journal_mode=WAL;`, `busy_timeout=10000`). (`app.py` also remains available as an optional Streamlit UI.)
- **Zero-rewrite Hardware Abstraction**:
  - `hardware/mock_driver.py`: Desktop simulator with realistic sensor waveforms, virtual OLED PNG/text buffer, fault injection, and DB command queue support.
  - `hardware/rpi_driver.py`: Raspberry Pi 3 B+ driver using `gpiozero` (`lgpio`), pure-`smbus2` register reads for `MPU6050` (`0x68`) and `INA219` (`0x40`), `luma.oled` for `SSD1306` (`0x3C`), and Linux 1-Wire sysfs for `DS18B20` (`GPIO4`).

---

## 2. Raspberry Pi 3 B+ Wiring & BCM Pinout

| Subsystem | Signal / Device | BCM GPIO | Physical Pin | Notes |
|---|---|---|---|---|
| **I2C Bus** | SDA / SCL | GPIO2 / GPIO3 | Pin 3 / Pin 5 | MPU6050 (`0x68`), INA219 (`0x40`), SSD1306 (`0x3C`) |
| **1-Wire** | DS18B20 Data | GPIO4 | Pin 7 | 4.7 kOhm pull-up to 3.3V |
| **ST-01 Lockstitch** | RGB LED (R / G / B) | GPIO22 / 17 / 27 | Pin 15 / 11 / 13 | 330 Ohm per channel |
| **ST-01 Lockstitch** | RUN/STOP / DONE | GPIO19 / GPIO5 | Pin 35 / Pin 29 | Wired to GND (internal pull-up) |
| **ST-02 Overlock** | RGB LED (R / G / B) | GPIO25 / 23 / 24 | Pin 22 / 16 / 18 | 330 Ohm per channel |
| **ST-02 Overlock** | RUN/STOP / DONE | GPIO6 / GPIO26 | Pin 31 / Pin 37 | Wired to GND (internal pull-up) |
| **ST-03 Cutting** | RGB LED (R / G / B) | GPIO21 / 12 / 20 | Pin 40 / 32 / 38 | 330 Ohm per channel |
| **ST-03 Cutting** | RUN/STOP / DONE | GPIO16 / GPIO13 | Pin 36 / Pin 33 | Wired to GND (internal pull-up) |
| **Relay Module** | IN (Active-LOW) | GPIO7 | Pin 26 | VCC=5V (Pin 2), GND=Pin 6; COM=ext 5V(+), NO->INA219->Motor(+); freed by `dtoverlay=spi0-1cs` |
| **RFID-RC522** | SPI0 CE0 / RST | GPIO8 (CE0) / GPIO14 (RST) | Pin 24 / Pin 8 | `MOSI=GPIO10(19)`, `MISO=GPIO9(21)`, `SCK=GPIO11(23)`; pure `spidev` + `gpiozero` |
| **Motor NPN Switch** | Base (via 1 kOhm) | GPIO18 | Pin 12 | Motor(-) to Collector, Emitter to GND, 1N4007 flyback across motor |
| **Active 5V Buzzer** | NPN Base (via 1 kOhm) | GPIO15 | Pin 10 | Powered by Pi 5V (Pin 4), Active-HIGH |

### Mandatory Motor + Relay Switching Sequence
- **Motor ON**: Energize Relay (`GPIO7`) -> `0.05s` delay -> Set Motor NPN (`GPIO18`) ON (`MOTOR_PWM_DUTY = 1.0` full saturation by default).
- **Motor OFF / Safety Trip**: Set Motor NPN (`GPIO18`) OFF -> `0.05s` delay -> De-energize Relay (`GPIO7`).
- When the Relay is OFF, `NO` disconnects the 5V motor supply, so `INA219` reads `~0V` and `~0mA`. This is treated as normal idle state (`OK (Relay Off)`), not an I2C failure.

---

## 3. Running Locally on Windows/macOS (Mock Mode)

1. Create and activate the virtual environment:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements-common.txt
   ```
2. Run the automated test suite:
   ```powershell
   pytest -v
   ```
3. Build the React frontend:
   ```powershell
   cd frontend
   npm install
   npm run build
   cd ..
   ```
4. Start the mock hardware daemon (Terminal 1):
   ```powershell
   python hardware_daemon.py
   ```
5. Start the API & React Atelier UI on `http://localhost:8000` (Terminal 2):
   ```powershell
   python api.py
   ```

---

## 4. Deploying onto Raspberry Pi 3 B+

### `raspi-config` Pre-Flight Checklist
Run `sudo raspi-config` -> **Interface Options**:
1. **I2C**: **Enable** (required for MPU6050 `0x68`, INA219 `0x40`, SSD1306 `0x3C`).
2. **1-Wire**: **Enable** (required for DS18B20 on `GPIO4`).
3. **SPI (with `dtoverlay=spi0-1cs`)**: **Enable** SPI for RFID-RC522 on `CE0` (`GPIO8`), AND add `dtoverlay=spi0-1cs` to `/boot/firmware/config.txt` (or `/boot/config.txt`) so SPI0 does **not** claim `CE1` (`GPIO7`, Pin 26), leaving `GPIO7` free for `RELAY_PIN = 7`.
4. **Serial Port**: **Disable** the login shell over serial (and serial port hardware) so `GPIO14` (Pin 8, RFID `RST`) and `GPIO15` (Pin 10, active 5V buzzer) are free and do not toggle during boot.

Reboot after updating `raspi-config`, then verify I2C & 1-Wire:
```bash
sudo apt-get update && sudo apt-get install -y i2c-tools python3-venv python3-lgpio
i2cdetect -y 1        # Expect 3c, 40, 68
ls /sys/bus/w1/devices/28-*
```

### Install & Run on Raspberry Pi
```bash
git clone <your-repo-url>
cd pm-project
python3 -m venv .venv --system-site-packages
source .venv/bin/activate
pip install -r requirements-rpi.txt

# 1. Run interactive hardware self-test first (frontend/dist is pre-built; Node.js not required on Pi)
python scripts/hardware_self_test.py

# 2. Switch HARDWARE_MODE = "rpi" in config.py (or export HARDWARE_MODE=rpi)
export HARDWARE_MODE=rpi

# 3. Start daemon & API/React dashboard (http://<pi-ip>:8000)
python hardware_daemon.py &
python api.py
```
