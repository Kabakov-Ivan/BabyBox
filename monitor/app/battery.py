"""ADS1115 A0 → battery percent for the top bar.

Wiring (ADDR to GND, address 0x48):
  10 kΩ from battery+ to A0, 20 kΩ from A0 to battery−.
  V_a0 = Vbat * 20/30, so Vbat = V_a0 * 1.5.

Percent is from a single-cell Li-ion voltage curve (about 3.2–4.2 V).
Capacity (6000 mAh) does not change that curve.
"""

from __future__ import annotations

import fcntl
import logging
import os
import threading
import time
from typing import Optional

log = logging.getLogger(__name__)

I2C_SLAVE = 0x0703
ADS_ADDR = int(os.environ.get("BABYBOX_BATTERY_ADDR", "0x48"), 0)
I2C_BUS = int(os.environ.get("BABYBOX_I2C_BUS", "1"))
# Single-shot, AIN0 vs GND, PGA ±4.096 V (125 µV/LSB), 128 SPS, comparator off.
ADS_CONFIG = 0xC383
PGA_FULL_SCALE = 4.096

R_HIGH = float(os.environ.get("BABYBOX_BATTERY_R_HIGH", "10000"))
R_LOW = float(os.environ.get("BABYBOX_BATTERY_R_LOW", "20000"))

# Resting voltage → percent for a 1S Li-ion cell.
_CURVE = (
    (4.20, 100),
    (4.15, 95),
    (4.10, 90),
    (4.00, 80),
    (3.95, 70),
    (3.90, 60),
    (3.85, 50),
    (3.80, 40),
    (3.75, 30),
    (3.70, 20),
    (3.60, 10),
    (3.40, 5),
    (3.20, 0),
)


def _percent_from_voltage(volts: float) -> int:
    if volts >= _CURVE[0][0]:
        return 100
    if volts <= _CURVE[-1][0]:
        return 0
    for (v_hi, p_hi), (v_lo, p_lo) in zip(_CURVE, _CURVE[1:]):
        if volts >= v_lo:
            span = v_hi - v_lo
            if span <= 0:
                return int(p_lo)
            mix = (volts - v_lo) / span
            return int(round(p_lo + (p_hi - p_lo) * mix))
    return 0


# One quiet reading every half minute. The shown percent never climbs back up.
READ_EVERY_SEC = 30.0


class BatteryMonitor:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._available = False
        self._error: Optional[str] = None
        self._volts: Optional[float] = None
        self._adc: Optional[float] = None
        self._pct: Optional[int] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="battery", daemon=True)
        self._thread.start()

    def status(self) -> dict:
        with self._lock:
            return {
                "battery_available": self._pct is not None,
                "battery_pct": self._pct,
                "battery_v": None if self._volts is None else round(self._volts, 2),
                "battery_adc_v": None if self._adc is None else round(self._adc, 3),
                "battery_error": None if self._pct is not None else self._error,
            }

    def _loop(self) -> None:
        while True:
            try:
                adc = self._read_median()
                scale = (R_HIGH + R_LOW) / R_LOW if R_LOW else 1.5
                volts = adc * scale
                measured = _percent_from_voltage(volts)
                with self._lock:
                    # Keep the last number. Noise and a higher blip do not raise it.
                    if self._pct is None or measured < self._pct:
                        self._pct = measured
                    self._volts = volts
                    self._adc = adc
                    self._available = True
                    self._error = None
            except Exception as exc:
                with self._lock:
                    self._error = str(exc)[:180]
                    # A failed read must not hide a percent we already have.
                    if self._pct is None:
                        self._available = False
                log.debug("battery read failed: %s", exc)
            time.sleep(READ_EVERY_SEC)

    def _read_median(self) -> float:
        samples = []
        last_error: Optional[Exception] = None
        for _ in range(5):
            try:
                value = self._read_volts()
                if 0.05 <= value <= 4.0:
                    samples.append(value)
            except Exception as exc:
                last_error = exc
            time.sleep(0.04)
        if not samples:
            raise last_error or OSError("Нет устойчивого показания ADS1115")
        samples.sort()
        return samples[len(samples) // 2]

    def _read_volts(self) -> float:
        path = f"/dev/i2c-{I2C_BUS}"
        fd = os.open(path, os.O_RDWR)
        try:
            fcntl.ioctl(fd, I2C_SLAVE, ADS_ADDR)
            os.write(fd, bytes([0x01, (ADS_CONFIG >> 8) & 0xFF, ADS_CONFIG & 0xFF]))
            time.sleep(0.012)
            os.write(fd, bytes([0x00]))
            raw = os.read(fd, 2)
            if len(raw) != 2:
                raise OSError("ADS1115 вернул пустой ответ")
            value = int.from_bytes(raw, "big", signed=True)
            return value * (PGA_FULL_SCALE / 32768.0)
        finally:
            os.close(fd)


battery = BatteryMonitor()
