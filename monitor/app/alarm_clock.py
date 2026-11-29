"""Alarm clock scheduler for BabyBox.

Persisted in /home/admin/Save_BabyBox/alarm_clock/alarm_clock.jsonl
Sound: monitor/sounds/alarm-clock.mp3 on the Pi speakers.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Optional

log = logging.getLogger(__name__)

ALARM_SOUND = "alarm-clock.mp3"
SNOOZE_MINUTES = 5
POLL_SEC = 0.5


class AlarmClock:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ringing = False
        self._snooze_until: Optional[float] = None
        self._enabled = False
        self._hour: Optional[int] = None
        self._minute: Optional[int] = None
        self._last_fired_date: Optional[str] = None
        self._sound = ALARM_SOUND
        self._error: Optional[str] = None
        self._audio = None

    def _audio_player(self):
        if self._audio is None:
            from lullaby_player import LullabyPlayer

            self._audio = LullabyPlayer()
        return self._audio

    def start_loop(self) -> None:
        self.refresh_from_disk()
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="alarm-clock",
            daemon=True,
        )
        self._thread.start()

    def refresh_from_disk(self) -> None:
        try:
            import settings_store

            row = settings_store.load_alarm_clock() or {}
        except Exception:
            row = {}
        with self._lock:
            self._enabled = bool(row.get("enabled")) and row.get("hour") is not None
            try:
                self._hour = int(row["hour"]) if row.get("hour") is not None else None
                self._minute = int(row["minute"]) if row.get("minute") is not None else None
            except (TypeError, ValueError):
                self._hour = None
                self._minute = None
                self._enabled = False
            self._last_fired_date = row.get("last_fired_date")
            self._sound = row.get("sound") or ALARM_SOUND

    def status(self) -> dict[str, Any]:
        with self._lock:
            hh = self._hour
            mm = self._minute
            return {
                "alarm_enabled": self._enabled and hh is not None and mm is not None,
                "alarm_hour": hh,
                "alarm_minute": mm,
                "alarm_time": (
                    f"{hh:02d}:{mm:02d}" if hh is not None and mm is not None else None
                ),
                "alarm_ringing": self._ringing,
                "alarm_snooze_until": self._snooze_until,
                "alarm_sound": self._sound,
                "alarm_error": self._error,
            }

    def set_alarm(self, hour: int, minute: int, *, enabled: bool = True) -> dict[str, Any]:
        import settings_store

        # New/updated alarm may fire later today — clear last_fired marker.
        row = settings_store.save_alarm_clock(
            enabled=enabled,
            hour=hour,
            minute=minute,
            last_fired_date=None,
            keep_last_fired=False,
        )
        with self._lock:
            self._enabled = bool(row.get("enabled"))
            self._hour = row.get("hour")
            self._minute = row.get("minute")
            self._last_fired_date = None
            self._snooze_until = None
            if not self._enabled and self._ringing:
                self._stop_ringing_locked()
        return self.status()

    def delete_alarm(self) -> dict[str, Any]:
        import settings_store

        settings_store.clear_alarm_clock()
        with self._lock:
            self._enabled = False
            self._hour = None
            self._minute = None
            self._last_fired_date = None
            self._snooze_until = None
            if self._ringing:
                self._stop_ringing_locked()
        return self.status()

    def dismiss(self) -> dict[str, Any]:
        today = datetime.now().astimezone().date().isoformat()
        with self._lock:
            hour = self._hour if self._hour is not None else 0
            minute = self._minute if self._minute is not None else 0
            enabled = self._enabled
            self._snooze_until = None
            self._last_fired_date = today
            self._stop_ringing_locked()
        if enabled:
            try:
                import settings_store

                settings_store.save_alarm_clock(
                    enabled=True,
                    hour=hour,
                    minute=minute,
                    last_fired_date=today,
                )
            except Exception as exc:
                log.warning("Could not persist alarm dismiss: %s", exc)
        return self.status()

    def snooze(self, minutes: int = SNOOZE_MINUTES) -> dict[str, Any]:
        until = time.time() + max(1, int(minutes)) * 60
        with self._lock:
            self._snooze_until = until
            self._stop_ringing_locked()
        log.info("Alarm snoozed until %s", datetime.fromtimestamp(until).strftime("%H:%M:%S"))
        return self.status()

    def _stop_ringing_locked(self) -> None:
        self._ringing = False
        try:
            self._audio_player().stop()
        except Exception:
            pass
        try:
            import oled_status

            oled_status.set_alarm(False)
        except Exception:
            pass

    def _start_ringing(self) -> None:
        with self._lock:
            if self._ringing:
                return
            self._ringing = True
            self._error = None
        # Stop lullaby so alarm owns the speakers.
        try:
            from lullaby_player import lullaby

            lullaby.stop()
        except Exception:
            pass
        try:
            import oled_status

            oled_status.set_lullaby(False)
            oled_status.set_alarm(True)
        except Exception:
            pass
        ok = self._audio_player().start(self._sound or ALARM_SOUND)
        if not ok:
            with self._lock:
                self._error = self._audio_player().status().get("lullaby_error") or "Нет звука будильника"
            log.warning("Alarm sound failed: %s", self._error)
        else:
            log.info("Alarm ringing")

    def _loop(self) -> None:
        log.info("Alarm clock loop started")
        while not self._stop.wait(POLL_SEC):
            try:
                self.refresh_from_disk()
                now = datetime.now().astimezone()
                today = now.date().isoformat()
                with self._lock:
                    enabled = self._enabled
                    hour = self._hour
                    minute = self._minute
                    last_fired = self._last_fired_date
                    snooze_until = self._snooze_until
                    ringing = self._ringing

                if ringing:
                    continue

                # Snooze wake-up.
                if snooze_until is not None and time.time() >= snooze_until:
                    with self._lock:
                        self._snooze_until = None
                    self._start_ringing()
                    continue

                if not enabled or hour is None or minute is None:
                    continue
                if snooze_until is not None and time.time() < snooze_until:
                    continue
                if last_fired == today:
                    continue
                if now.hour == hour and now.minute == minute:
                    with self._lock:
                        self._last_fired_date = today
                    try:
                        import settings_store

                        settings_store.save_alarm_clock(
                            enabled=True,
                            hour=hour,
                            minute=minute,
                            last_fired_date=today,
                        )
                    except Exception:
                        pass
                    self._start_ringing()
            except Exception:
                log.exception("Alarm loop error")


alarm_clock = AlarmClock()
