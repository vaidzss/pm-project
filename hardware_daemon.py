"""Background 1 Hz hardware daemon separating GPIO/I2C/1-Wire I/O from API/UI.

Transactions are kept strictly short: SQLite connections are NEVER held open
across time.sleep(0.05) relay delays, I2C sensor reads, or OLED rendering.
"""

from __future__ import annotations

import atexit
import logging
import signal
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import config
import db
import scheduler
from hardware import HardwareInterface, create_driver
from hardware.mock_driver import MockHardwareDriver

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("hardware_daemon")


class HardwareDaemon:
    """Coordinates 1 Hz button polling, runtime accumulation, sensors, interlocks, LEDs, and OLED."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        mode: str | None = None,
        driver: HardwareInterface | None = None,
        time_scale: float | None = None,
    ) -> None:
        self.db_path = db.resolve_db_path(db_path)
        self.mode = (mode or config.HARDWARE_MODE).strip().lower()
        self.driver = driver if driver is not None else create_driver(self.mode)
        self.time_scale = config.TIME_SCALE if time_scale is None else float(time_scale)

        self._running = False
        self._stopped = False
        self._previous_pm_statuses: dict[str, str] = {}
        self._last_overdue_beep_ts: float = 0.0
        self._oled_station_idx: int = 0
        self._last_oled_switch_ts: float = 0.0
        self._last_tick_mono: float | None = None

        # Hardware protection state
        self._safety_latched: bool = False
        self._latched_reasons: list[str] = []
        self._motor_energized_mono: float | None = None
        self._last_motor_toggle_mono: float | None = None
        self._overcurrent_streak: int = 0

        # RFID debounce & temporary OLED summary state
        self._last_rfid_seen: dict[str, float] = {}
        self._rfid_oled_until_mono: float = 0.0
        self._rfid_oled_lines: list[str] = []

    def start(self) -> None:
        """Initialize database, enforce safe boot state (all motors/relays OFF), and setup driver."""
        db.init_db(self.db_path, seed=True)
        self.driver.setup()
        self.driver.set_motor_and_relay(False)
        self._stopped = False

        def _boot_reset(conn) -> None:
            now_iso = db.utc_iso()
            # Safe Boot State: reboot after power loss must NEVER auto-start any motor
            conn.execute(
                """
                UPDATE Station_State
                SET is_running = 0, motor_active = 0, relay_active = 0, updated_at = ?
                """,
                (now_iso,),
            )
            saved_trip = db.get_system_state(
                conn, "safety_trip", {"active": False, "reasons": []}
            )
            if isinstance(saved_trip, dict) and saved_trip.get("active"):
                self._safety_latched = True
                self._latched_reasons = list(saved_trip.get("reasons", []))

        db.run_with_retry(_boot_reset, self.db_path)
        self._running = True
        logger.info("Hardware daemon started in '%s' mode (DB: %s)", self.mode, self.db_path)

    def stop(self) -> None:
        """Idempotent fail-safe shutdown: power down all hardware and clear DB run flags."""
        if self._stopped:
            return
        self._stopped = True
        self._running = False
        try:
            self.driver.cleanup()
        except Exception as exc:
            logger.warning("Driver cleanup error: %s", exc)

        try:
            def _clear_db_run(conn) -> None:
                conn.execute(
                    """
                    UPDATE Station_State
                    SET is_running = 0, motor_active = 0, relay_active = 0, updated_at = ?
                    """,
                    (db.utc_iso(),),
                )

            if self.db_path.exists():
                db.run_with_retry(_clear_db_run, self.db_path, max_attempts=3)
        except Exception as exc:
            logger.warning("Failed to clear SQLite run state on shutdown: %s", exc)
        logger.info("Hardware daemon stopped safely.")

    def _process_commands(
        self,
        conn,
        events: list[tuple[str, str]],
        now: datetime,
        mono_now: float,
    ) -> tuple[list[int], list[str]]:
        """Process queued/button commands inside DB transaction; return (beeps, simulated_rfid_uids)."""
        beeps_to_play: list[int] = []
        sim_rfids: list[str] = []
        for machine_id, command in events:
            if command == config.CMD_RUN_STOP:
                if machine_id in config.STATION_IDS or self._station_exists(conn, machine_id):
                    if machine_id == config.MOTOR_STATION_ID:
                        if self._safety_latched:
                            logger.warning(
                                "Blocked RUN/STOP on %s: safety interlock is latched until Supervisor reset.",
                                machine_id,
                            )
                            beeps_to_play.append(2)
                            continue
                        if (
                            self._last_motor_toggle_mono is not None
                            and (mono_now - self._last_motor_toggle_mono)
                            < config.MOTOR_MIN_TOGGLE_INTERVAL_SEC
                        ):
                            logger.warning(
                                "Ignored rapid RUN/STOP bounce on %s (cooldown %.1fs).",
                                machine_id,
                                config.MOTOR_MIN_TOGGLE_INTERVAL_SEC,
                            )
                            continue
                        self._last_motor_toggle_mono = mono_now

                    scheduler.toggle_run_stop(conn, machine_id, now=now)
                    beeps_to_play.append(1)
            elif command == config.CMD_DONE:
                if machine_id in config.STATION_IDS or self._station_exists(conn, machine_id):
                    scheduler.submit_done(
                        conn,
                        machine_id,
                        submitted_by="Station Button",
                        now=now,
                    )
                    beeps_to_play.append(1)
            elif command == config.CMD_SIMULATE_RFID:
                if machine_id:
                    sim_rfids.append(machine_id)
            elif command == config.CMD_INJECT_OVER_TEMP:
                if isinstance(self.driver, MockHardwareDriver):
                    self.driver.inject_fault(over_temp=True)
            elif command == config.CMD_INJECT_OVER_CURRENT:
                if isinstance(self.driver, MockHardwareDriver):
                    self.driver.inject_fault(over_current=True)
            elif command == config.CMD_CLEAR_FAULTS:
                if isinstance(self.driver, MockHardwareDriver):
                    self.driver.clear_faults()
            elif command == config.CMD_RESET_SAFETY_INTERLOCK:
                # Supervisor reset handled outside/pre-checked via driver telemetry
                reading = self.driver.read_telemetry(any_station_running=False)
                if reading.temp_c is not None and reading.temp_c >= config.MAX_TEMP_C:
                    self._latched_reasons = [
                        f"Temp still unsafe ({reading.temp_c:.1f}C >= {config.MAX_TEMP_C:.1f}C)"
                    ]
                    logger.warning("Cannot reset safety interlock: %s", self._latched_reasons)
                else:
                    self._safety_latched = False
                    self._latched_reasons = []
                    self._overcurrent_streak = 0
                    logger.info("Safety interlock reset by Supervisor.")
            elif command == config.CMD_MUTE_BUZZER:
                if machine_id == "ALL":
                    conn.execute("UPDATE Station_State SET buzzer_muted = 1")
                else:
                    conn.execute(
                        "UPDATE Station_State SET buzzer_muted = 1 WHERE machine_id = ?",
                        (machine_id,),
                    )
            elif command == config.CMD_UNMUTE_BUZZER:
                if machine_id == "ALL":
                    conn.execute("UPDATE Station_State SET buzzer_muted = 0")
                else:
                    conn.execute(
                        "UPDATE Station_State SET buzzer_muted = 0 WHERE machine_id = ?",
                        (machine_id,),
                    )
        return beeps_to_play, sim_rfids

    @staticmethod
    def _station_exists(conn, machine_id: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM Station_State WHERE machine_id = ?",
            (machine_id,),
        ).fetchone()
        return row is not None

    def tick(
        self,
        now: datetime | None = None,
        elapsed_sec: float | None = None,
        monotonic_now: float | None = None,
    ) -> dict[str, Any]:
        """Execute one 1 Hz cycle using short SQLite transactions separated from hardware I/O."""
        current_time = now if now is not None else db.utc_now()
        mono_now = monotonic_now if monotonic_now is not None else time.monotonic()

        if elapsed_sec is not None:
            dt_sec = float(elapsed_sec)
        elif self._last_tick_mono is not None:
            dt_sec = max(0.0, min(5.0, mono_now - self._last_tick_mono))
        else:
            dt_sec = config.DAEMON_TICK_SEC
        self._last_tick_mono = mono_now

        # Poll non-blocking hardware button & RFID queues before opening DB
        button_events = self.driver.poll_buttons()
        hw_rfid_uids = self.driver.poll_rfid() if config.RFID_ENABLED else []

        # --- PHASE A: Short SQLite transaction (commands, runtime accumulation, rule evaluation) ---
        def _phase_a_schedule(conn) -> dict[str, Any]:
            queued_rows = db.fetch_pending_commands(conn)
            queued_events = [(r["machine_id"], r["command"]) for r in queued_rows]
            for r in queued_rows:
                db.mark_command_processed(conn, int(r["cmd_id"]))

            beeps_cmd, sim_rfids = self._process_commands(
                conn, button_events + queued_events, current_time, mono_now
            )

            active_machines = conn.execute(
                "SELECT machine_id FROM Machine_Master WHERE active_flag = 1 ORDER BY machine_id ASC"
            ).fetchall()
            active_ids = [r["machine_id"] for r in active_machines]

            for mid in active_ids:
                scheduler.accumulate_runtime(
                    conn,
                    mid,
                    elapsed_real_seconds=dt_sec,
                    time_scale=self.time_scale,
                    now=current_time,
                )

            eval_results = scheduler.evaluate_all_stations(conn, now=current_time)

            state_rows = conn.execute(
                "SELECT * FROM Station_State ORDER BY machine_id ASC"
            ).fetchall()
            state_by_id = {r["machine_id"]: dict(r) for r in state_rows}

            # Process RFID taps with per-UID debounce
            rfid_scans: list[dict[str, Any]] = []
            for raw_uid in hw_rfid_uids + sim_rfids:
                norm_uid = db.normalize_uid(raw_uid)
                last_seen = self._last_rfid_seen.get(norm_uid)
                if last_seen is not None and (mono_now - last_seen) < config.RFID_DEBOUNCE_SEC:
                    continue
                self._last_rfid_seen[norm_uid] = mono_now
                scan_rec = db.record_rfid_scan(conn, norm_uid, now=current_time)
                rfid_scans.append(scan_rec)
                beeps_cmd.append(1)

            motor_station_state = state_by_id.get(config.MOTOR_STATION_ID)
            motor_requested = (
                motor_station_state is not None
                and int(motor_station_state["is_running"]) == 1
                and not self._safety_latched
            )

            timeout_note: str | None = None
            if (
                motor_requested
                and self._motor_energized_mono is not None
                and (mono_now - self._motor_energized_mono) >= config.MAX_CONTINUOUS_MOTOR_RUN_SEC
            ):
                motor_requested = False
                self._motor_energized_mono = None
                timeout_note = (
                    f"Auto-stopped {config.MOTOR_STATION_ID} after "
                    f"{config.MAX_CONTINUOUS_MOTOR_RUN_SEC:.0f}s max continuous run."
                )
                logger.warning(timeout_note)
                conn.execute(
                    "UPDATE Station_State SET is_running = 0, updated_at = ? WHERE machine_id = ?",
                    (db.utc_iso(current_time), config.MOTOR_STATION_ID),
                )
                state_by_id[config.MOTOR_STATION_ID]["is_running"] = 0

            return {
                "active_ids": active_ids,
                "eval_results": eval_results,
                "state_by_id": state_by_id,
                "motor_requested": motor_requested,
                "timeout_note": timeout_note,
                "beeps_cmd": beeps_cmd,
                "rfid_scans": rfid_scans,
            }

        phase_a = db.run_with_retry(_phase_a_schedule, self.db_path)

        active_ids: list[str] = phase_a["active_ids"]
        eval_results: dict[str, Any] = phase_a["eval_results"]
        state_by_id: dict[str, dict[str, Any]] = phase_a["state_by_id"]
        motor_requested: bool = phase_a["motor_requested"]
        timeout_note: str | None = phase_a["timeout_note"]

        # --- PHASE B: Hardware I/O (OUTSIDE any SQLite lock!) ---
        for cnt in phase_a["beeps_cmd"]:
            self.driver.beep(count=cnt)

        entered_due_soon = False
        for mid, res in eval_results.items():
            prev = self._previous_pm_statuses.get(mid)
            curr_pm = res["pm_status"]
            if prev != config.STATUS_DUE_SOON and curr_pm == config.STATUS_DUE_SOON:
                entered_due_soon = True
            self._previous_pm_statuses[mid] = curr_pm

        was_motor_on = self._motor_energized_mono is not None
        relay_active, motor_active = self.driver.set_motor_and_relay(motor_requested)
        if motor_active and not was_motor_on:
            self._motor_energized_mono = mono_now
            self._overcurrent_streak = 0
        elif not motor_active:
            self._motor_energized_mono = None
            self._overcurrent_streak = 0

        any_station_running = any(
            int(state_by_id[mid]["is_running"]) == 1
            for mid in active_ids
            if mid in state_by_id
        )

        reading = self.driver.read_telemetry(any_station_running=any_station_running)

        trip_reasons: list[str] = []
        if reading.temp_c is not None and reading.temp_c >= config.MAX_TEMP_C:
            trip_reasons.append(
                f"Over-Temp {reading.temp_c:.1f}C >= {config.MAX_TEMP_C:.1f}C"
            )

        if motor_active:
            if (
                reading.current_ma is None
                or reading.sensor_health.get("ina219") == "UNAVAILABLE"
            ):
                trip_reasons.append("INA219 sensor fault while motor running")
            else:
                if reading.current_ma >= config.HARD_OVERCURRENT_MA:
                    trip_reasons.append(
                        f"Hard Over-Current {reading.current_ma:.0f}mA >= {config.HARD_OVERCURRENT_MA:.0f}mA"
                    )
                else:
                    inrush_elapsed = (
                        (mono_now - self._motor_energized_mono)
                        if self._motor_energized_mono is not None
                        else config.MOTOR_INRUSH_GRACE_SEC
                    )
                    if inrush_elapsed >= config.MOTOR_INRUSH_GRACE_SEC:
                        if reading.current_ma >= config.MAX_MOTOR_CURRENT_MA:
                            self._overcurrent_streak += 1
                            if self._overcurrent_streak >= 2:
                                trip_reasons.append(
                                    f"Sustained Over-Current {reading.current_ma:.0f}mA >= "
                                    f"{config.MAX_MOTOR_CURRENT_MA:.0f}mA (2 samples)"
                                )
                        else:
                            self._overcurrent_streak = 0

        newly_tripped = len(trip_reasons) > 0
        if newly_tripped:
            self._safety_latched = True
            self._latched_reasons = list(trip_reasons)
            self._motor_energized_mono = None
            self._overcurrent_streak = 0
            relay_active, motor_active = self.driver.set_motor_and_relay(False)

        safety_trip = self._safety_latched
        if safety_trip and not trip_reasons:
            trip_reasons = list(self._latched_reasons)

        # Drive per-station RGB LEDs
        for mid, res in eval_results.items():
            r_val, g_val, b_val = res["led"]
            self.driver.set_station_led(mid, r_val, g_val, b_val)

        # Buzzer notifications
        any_unmuted_overdue = any(
            eval_results[mid]["status"] == config.STATUS_OVERDUE
            and mid in state_by_id
            and int(state_by_id[mid]["buzzer_muted"]) == 0
            for mid in eval_results
        )
        any_unmuted_due_soon = any(
            eval_results[mid]["pm_status"] == config.STATUS_DUE_SOON
            and mid in state_by_id
            and int(state_by_id[mid]["buzzer_muted"]) == 0
            for mid in eval_results
        )

        if entered_due_soon and any_unmuted_due_soon:
            self.driver.beep(count=2)
        elif any_unmuted_overdue and (
            (mono_now - self._last_overdue_beep_ts) >= config.BUZZER_OVERDUE_INTERVAL_SEC
        ):
            self.driver.beep(count=3)
            self._last_overdue_beep_ts = mono_now

        # Update temporary RFID OLED summary if a card was scanned this tick
        rfid_scans: list[dict[str, Any]] = phase_a["rfid_scans"]
        if rfid_scans:
            latest_scan = rfid_scans[-1]
            target = latest_scan["target"]
            short_map = {
                config.STATUS_NORMAL: "NORM",
                config.STATUS_DUE_SOON: "DUE ",
                config.STATUS_OVERDUE: "OVRD",
                config.STATUS_AWAITING_VERIFICATION: "WAIT",
            }
            if target == "ALL":
                summary_lines = [
                    f"RFID: {latest_scan['tag_uid']}",
                    "ALL MACHINES SUMMARY",
                ]
                for mid in active_ids[:3]:
                    st_r = state_by_id.get(mid, {})
                    st_ev = eval_results.get(mid, {})
                    st_code = short_map.get(st_ev.get("status", ""), "NORM")
                    hrs_v = float(st_r.get("accumulated_hours", 0.0))
                    summary_lines.append(f"{mid} {st_code} {hrs_v:.2f}h")
            elif target in state_by_id:
                st_r = state_by_id[target]
                st_ev = eval_results.get(target, {})
                run_s = "RUN" if int(st_r.get("is_running", 0)) == 1 else "STOP"
                summary_lines = [
                    f"RFID: {latest_scan['label'][:15]}",
                    f"{target} | {run_s}",
                    f"PM: {st_ev.get('status', 'NORMAL')[:16]}",
                    f"Runtime: {float(st_r.get('accumulated_hours', 0.0)):.2f}h",
                ]
            else:
                summary_lines = [
                    "RFID UNREGISTERED",
                    f"UID: {latest_scan['tag_uid']}",
                    "Register in UI",
                ]
            self._rfid_oled_lines = summary_lines
            self._rfid_oled_until_mono = mono_now + config.RFID_OLED_HOLD_SEC

        # Cycle 0.96" SSD1306 OLED screen (isolated from failures & outside DB lock)
        oled_lines: list[str] = []
        oled_preview: str | None = None
        if mono_now < self._rfid_oled_until_mono and self._rfid_oled_lines:
            oled_lines = list(self._rfid_oled_lines)
            try:
                oled_preview = self.driver.render_oled(oled_lines)
            except Exception as exc:
                logger.warning("OLED render raised exception (non-fatal): %s", exc)
                oled_preview = None
        elif active_ids:
            if (mono_now - self._last_oled_switch_ts) >= config.OLED_CYCLE_SEC:
                self._oled_station_idx = (self._oled_station_idx + 1) % len(active_ids)
                self._last_oled_switch_ts = mono_now
            self._oled_station_idx %= len(active_ids)
            disp_id = active_ids[self._oled_station_idx]
            st_row = state_by_id.get(disp_id)
            st_eval = eval_results.get(disp_id, {})
            run_txt = (
                "RUN"
                if (
                    st_row
                    and int(st_row["is_running"]) == 1
                    and not (disp_id == config.MOTOR_STATION_ID and safety_trip)
                )
                else "STOP"
            )
            hrs_val = float(st_row["accumulated_hours"]) if st_row else 0.0
            pm_txt = st_eval.get("status", config.STATUS_NORMAL)
            if pm_txt == config.STATUS_AWAITING_VERIFICATION:
                pm_txt = "AWAIT_VERIF"

            temp_txt = f"{reading.temp_c:.1f}C" if reading.temp_c is not None else "--"
            cur_txt = f"{reading.current_ma:.0f}mA" if reading.current_ma is not None else "--"
            vib_txt = f"{reading.accel_rms_g:.2f}g" if reading.accel_rms_g is not None else "--"

            oled_lines = [
                f"{disp_id} | {run_txt}",
                f"Runtime: {hrs_val:.2f} hrs",
                f"PM: {pm_txt}",
                f"T:{temp_txt} I:{cur_txt}",
                f"Vib:{vib_txt}" + (" TRIP!" if safety_trip else ""),
            ]
            try:
                oled_preview = self.driver.render_oled(oled_lines)
            except Exception as exc:
                logger.warning("OLED render raised exception (non-fatal): %s", exc)
                oled_preview = None

        now_iso = db.utc_iso(current_time)

        # --- PHASE C: Short SQLite transaction (persist telemetry, heartbeat, safety state) ---
        def _phase_c_persist(conn) -> None:
            if newly_tripped:
                conn.execute(
                    "UPDATE Station_State SET is_running = 0, updated_at = ? WHERE machine_id = ?",
                    (now_iso, config.MOTOR_STATION_ID),
                )

            for mid in active_ids:
                is_motor_station = mid == config.MOTOR_STATION_ID
                conn.execute(
                    """
                    UPDATE Station_State
                    SET motor_active = ?, relay_active = ?, last_heartbeat = ?
                    WHERE machine_id = ?
                    """,
                    (
                        1 if (is_motor_station and motor_active) else 0,
                        1 if (is_motor_station and relay_active) else 0,
                        now_iso,
                        mid,
                    ),
                )

            conn.execute(
                """
                INSERT INTO Sensor_Telemetry (
                    timestamp, machine_id, temp_c, current_ma, bus_voltage_v,
                    power_mw, accel_rms_g, gyro_rms_dps, safety_trip
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now_iso,
                    config.MOTOR_STATION_ID,
                    reading.temp_c,
                    reading.current_ma,
                    reading.bus_voltage_v,
                    reading.power_mw,
                    reading.accel_rms_g,
                    reading.gyro_rms_dps,
                    1 if safety_trip else 0,
                ),
            )
            db.prune_telemetry(conn, config.TELEMETRY_RETENTION_ROWS)

            db.set_system_state(conn, "hardware_mode", self.mode, current_time)
            db.set_system_state(conn, "sensor_health", reading.sensor_health, current_time)
            db.set_system_state(
                conn,
                "safety_trip",
                {
                    "active": safety_trip,
                    "reasons": trip_reasons,
                    "timeout_note": timeout_note,
                },
                current_time,
            )
            db.set_system_state(
                conn,
                "oled_frame",
                {"lines": oled_lines, "preview_path": oled_preview},
                current_time,
            )

        db.run_with_retry(_phase_c_persist, self.db_path)

        return {
            "timestamp": now_iso,
            "eval_results": eval_results,
            "telemetry": reading,
            "relay_active": relay_active,
            "motor_active": motor_active,
            "safety_trip": safety_trip,
            "trip_reasons": trip_reasons,
            "oled_lines": oled_lines,
            "rfid_scans": rfid_scans,
        }

    def run_forever(self) -> None:
        """Run the 1 Hz hardware daemon until interrupted."""
        self.start()
        try:
            while self._running:
                loop_start = time.monotonic()
                try:
                    self.tick(monotonic_now=loop_start)
                except Exception as exc:
                    logger.exception("Error during daemon tick: %s", exc)
                elapsed = time.monotonic() - loop_start
                sleep_for = max(0.05, config.DAEMON_TICK_SEC - elapsed)
                time.sleep(sleep_for)
        finally:
            self.stop()


def main() -> None:
    daemon = HardwareDaemon()
    atexit.register(daemon.stop)

    def _handle_sig(_signum, _frame) -> None:
        daemon._running = False
        daemon.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, _handle_sig)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_sig)

    daemon.run_forever()


if __name__ == "__main__":
    main()
