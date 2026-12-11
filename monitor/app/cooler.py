"""CPU cooling fan via MOSFET on BCM GPIO21 (physical pin 40).

Wiring (IRLZ44N / logic-level N-MOSFET):
  Gate   → BCM GPIO21 / phys pin 40
  Drain  → минус (чёрный) кулера
  Source → GND Raspberry Pi
  Плюс (красный) кулера → +5V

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

FAN_BCM = int(os.environ.get("COOLER_BCM", "21"))


class CoolerFan:
    def __init__(self, pin: int = FAN_BCM) -> None:
        self.pin = pin
        self._lock = threading.Lock()
        self._on = False
        self._ready = False
        self._error: Optional[str] = None
        self._last_pinctrl: Optional[str] = None

    def status(self) -> dict:
        with self._lock:
            return {
                "cooler_on": self._on,
                "cooler_gpio_bcm": self.pin,
                "cooler_ready": self._ready,
                "cooler_error": self._error,
                "cooler_pinctrl": self._last_pinctrl,
            }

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
                drive_high = bool(on)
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
                log.info("Cooler fan %s (%s)", "ON" if self._on else "OFF", got)
                return True
            except FileNotFoundError:
                self._error = "pinctrl not found (sudo apt install raspi-utils)"
                log.warning(self._error)
                return False
            except Exception as exc:
                self._error = str(exc)
                log.warning("Cooler fan set failed: %s", exc)
                return False


cooler = CoolerFan()
