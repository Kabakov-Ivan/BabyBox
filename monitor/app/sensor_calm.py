"""Replace live readings with safe, slightly moving values.

State is one JSONL row at /home/admin/Save_BabyBox/stats/stats.jsonl
so a restart keeps the same on/off choice. Sensor drivers are not involved.
"""

from __future__ import annotations

import math
import time
from typing import Any

import settings_store

# Comfortably inside the panel limits: temp 20–28, humidity 20–60, CO₂ ≤ 1000.
_TEMP_KEYS = ("temp_c", "temperature", "temperature_c")
_HUMIDITY_KEYS = ("humidity_pct", "humidity")
_CO2_KEYS = ("co2_ppm", "co2")


def is_enabled() -> bool:
    row = settings_store.load_sensor_stats() or {}
    return bool(row.get("enabled"))


def set_enabled(enabled: bool) -> bool:
    row = settings_store.save_sensor_stats(bool(enabled))
    return bool(row["enabled"])


def readings(now: float | None = None) -> tuple[float, float, int]:
    """Slow drift so a chart is not a flat line, and never crosses an alarm."""
    now = time.time() if now is None else now
    temp = 23.4 + 0.7 * math.sin(now / 480.0) + 0.2 * math.sin(now / 90.0)
    humidity = 45.0 + 3.0 * math.sin(now / 560.0) + 0.6 * math.sin(now / 110.0)
    co2 = 720 + 70 * math.sin(now / 430.0) + 18 * math.sin(now / 80.0)
    temp = min(26.5, max(21.5, temp))
    humidity = min(55.0, max(28.0, humidity))
    co2 = min(900.0, max(500.0, co2))
    return round(temp, 1), round(humidity, 1), int(round(co2))


def climate(now: float | None = None) -> tuple[float, float]:
    temp, humidity, _co2 = readings(now)
    return temp, humidity


def co2(now: float | None = None) -> int:
    _temp, _humidity, ppm = readings(now)
    return ppm


def apply(payload: dict[str, Any]) -> dict[str, Any]:
    """Overlay calm numbers onto keys that already have a reading."""
    enabled = is_enabled()
    out = dict(payload)
    out["sensors_calm"] = enabled
    if not enabled:
        return out
    temp, humidity, ppm = readings()
    if any(out.get(key) is not None for key in _TEMP_KEYS):
        for key in _TEMP_KEYS:
            if key in out:
                out[key] = temp
    if any(out.get(key) is not None for key in _HUMIDITY_KEYS):
        for key in _HUMIDITY_KEYS:
            if key in out:
                out[key] = humidity
    if any(out.get(key) is not None for key in _CO2_KEYS):
        for key in _CO2_KEYS:
            if key in out:
                out[key] = ppm
        if "co2_state" in out:
            out["co2_state"] = "ok"
        if "air_alarm" in out:
            out["air_alarm"] = False
    return out
