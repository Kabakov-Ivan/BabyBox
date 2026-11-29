"""Developer test: force sensor readings past alarm limits."""

from __future__ import annotations

import threading
from typing import Any

_lock = threading.Lock()
_enabled = False

# Must exceed SENSOR_LIMITS in the web panel:
# temp > 28, humidity > 60, co2 > 1000
EXCEED_VALUES = {
    "temp_c": 32.4,
    "temperature": 32.4,
    "temperature_c": 32.4,
    "humidity_pct": 78.0,
    "humidity": 78.0,
    "co2_ppm": 1650,
    "co2": 1650,
    "co2_state": "alarm",
    "available": True,
    "started": True,
    "booting": False,
    "error": None,
}


def is_enabled() -> bool:
    with _lock:
        return _enabled


def set_enabled(enabled: bool) -> bool:
    global _enabled
    with _lock:
        _enabled = bool(enabled)
        return _enabled


def status() -> dict[str, Any]:
    with _lock:
        return {
            "sensors_exceed": _enabled,
            "sensors_exceed_values": dict(EXCEED_VALUES) if _enabled else None,
        }


def apply(payload: dict[str, Any]) -> dict[str, Any]:
    """Overlay fake high readings onto /api/status payload when enabled."""
    with _lock:
        enabled = _enabled
    out = dict(payload)
    out["sensors_exceed"] = enabled
    if not enabled:
        return out
    out.update(EXCEED_VALUES)
    return out
