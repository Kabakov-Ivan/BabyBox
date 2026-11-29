"""CPU cooling fan via MOSFET on BCM GPIO18 (physical pin 12).

Wiring (AMP-X015 / 3-pin N-MOSFET module):
  1 Gate  → BCM GPIO18 / phys pin 12  (через 220Ω, если модуль без него)
  2 Drain → минус (чёрный) кулера
  3 Source → GND Raspberry Pi
  Плюс (красный) кулера → +5V (phys pin 2 или 4)

Active-high: GPIO high → MOSFET открыт → кулер ON.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
from typing import Optional

log = logging.getLogger(__name__)

FAN_BCM = int(os.environ.get("COOLER_BCM", "18"))
FAN_ACTIVE_HIGH = os.environ.get("COOLER_ACTIVE_HIGH", "1") != "0"


class CoolerFan:
    def __init__(self, pin: int = FAN_BCM) -> None:
        self.pin = pin
        self._lock = threading.Lock()
        self._on = False
        self._ready = False
        self._active_high = FAN_ACTIVE_HIGH
        self._error: Optional[str] = None
        self._last_pinctrl: Optional[str] = None

    def status(self) -> dict:
        with self._lock:
            return {
                "cooler_on": self._on,
                "cooler_gpio_bcm": self.pin,
                "cooler_ready": self._ready,
                "cooler_active_high": self._active_high,
                "cooler_error": self._error,
                "cooler_pinctrl": self._last_pinctrl,
            }

    def set_active_high(self, active_high: bool) -> None:
        with self._lock:
            self._active_high = bool(active_high)

    def is_on(self) -> bool:
        with self._lock:
            return self._on

    def _pinctrl(self, *args: str) -> str:
        return subprocess.check_output(
            ["pinctrl", *args],
            text=True,
            stderr=subprocess.STDOUT,
            timeout=0.8,
        )

    @staticmethod
    def _parse_level(out: str) -> Optional[int]:
        match = re.search(r"level=(\d)", out)
        if match:
            return int(match.group(1))
        if re.search(r"\|\s*hi\b", out, re.IGNORECASE):
            return 1
        if re.search(r"\|\s*lo\b", out, re.IGNORECASE):
            return 0
        return None

    def set(self, on: bool) -> bool:
        with self._lock:
            try:
                active_high = self._active_high
                drive_high = on if active_high else (not on)
                # op = output, pn = no pull, dh/dl = drive high/low
                self._pinctrl("set", str(self.pin), "op", "pn", "dh" if drive_high else "dl")
                got = self._pinctrl("get", str(self.pin)).strip()
                self._last_pinctrl = got
                level = self._parse_level(got)
                self._ready = True
                self._on = bool(on)
                self._error = None
                if level is not None:
                    expected = 1 if drive_high else 0
                    if level != expected:
                        self._error = f"GPIO{self.pin} не переключился (pinctrl: {got})"
                        log.warning(self._error)
                        return False
                log.info(
                    "Cooler fan %s (drive=%s, active_high=%s, %s)",
                    "ON" if self._on else "OFF",
                    "HIGH" if drive_high else "LOW",
                    active_high,
                    got,
                )
                return True
            except FileNotFoundError:
                self._error = "pinctrl not found (sudo apt install raspi-utils)"
                log.warning(self._error)
                return False
            except Exception as exc:
                self._error = str(exc)
                log.warning("Cooler fan set failed: %s", exc)
                return False

    def read(self) -> Optional[bool]:
        try:
            out = self._pinctrl("get", str(self.pin))
            level = self._parse_level(out)
            if level is None:
                return None
            with self._lock:
                active_high = self._active_high
                on = bool(level) if active_high else (not bool(level))
                self._on = on
                self._last_pinctrl = out.strip()
                self._error = None
            return on
        except Exception as exc:
            with self._lock:
                self._error = str(exc)
            return None


cooler = CoolerFan()
