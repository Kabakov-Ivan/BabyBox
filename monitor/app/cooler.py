"""CPU cooling fan via MOSFET on BCM GPIO18.

Wiring (AMP-X015 / similar N-MOSFET):
  Fan red  → +5V
  Fan black → Drain
  Source   → GND
  Gate     → GPIO18 via 220Ω
  Gate–GND → 10kΩ pull-down

Active-high: GPIO high opens the MOSFET → fan ON.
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
        self._error: Optional[str] = None

    def status(self) -> dict:
        with self._lock:
            return {
                "cooler_on": self._on,
                "cooler_gpio_bcm": self.pin,
                "cooler_ready": self._ready,
                "cooler_error": self._error,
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

    def _ensure(self) -> None:
        if self._ready:
            return
        # Output low first so the fan stays off until explicitly enabled.
        self._pinctrl("set", str(self.pin), "op", "dl")
        self._ready = True
        self._error = None
        log.info("Cooler fan ready on BCM GPIO %s", self.pin)

    def set(self, on: bool) -> bool:
        with self._lock:
            try:
                self._ensure()
                drive_high = on if FAN_ACTIVE_HIGH else (not on)
                self._pinctrl("set", str(self.pin), "op", "dh" if drive_high else "dl")
                self._on = bool(on)
                self._error = None
                log.info("Cooler fan %s", "ON" if self._on else "OFF")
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
            self._ensure()
            out = self._pinctrl("get", str(self.pin))
            match = re.search(r"level=(\d)", out)
            if match:
                level = int(match.group(1))
            elif re.search(r"\|\s*hi\b", out, re.IGNORECASE):
                level = 1
            elif re.search(r"\|\s*lo\b", out, re.IGNORECASE):
                level = 0
            else:
                return None
            on = bool(level) if FAN_ACTIVE_HIGH else (not bool(level))
            with self._lock:
                self._on = on
                self._error = None
            return on
        except Exception as exc:
            with self._lock:
                self._error = str(exc)
            return None


cooler = CoolerFan()
