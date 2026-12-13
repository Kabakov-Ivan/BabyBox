"""Small JSONL stores for the optional account, sound and panel PIN settings."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

SAVE_ROOT = Path(os.environ.get("BABYBOX_SAVE_ROOT", "/home/admin/Save_BabyBox"))
PROFILE_DIR = SAVE_ROOT / "profile"
THEME_DIR = SAVE_ROOT / "theme"
NIGHTLIGHT_DIR = SAVE_ROOT / "nightlight"
STATS_DIR = SAVE_ROOT / "stats"
NOTIFICATIONS_DIR = SAVE_ROOT / "notifications"
ALARM_CLOCK_DIR = SAVE_ROOT / "alarm_clock"
DEVELOPER_DIR = SAVE_ROOT / "developer"
COOLER_DIR = SAVE_ROOT / "cooling"
SOUND_SAVE_DIR = SAVE_ROOT / "sounds"
THEME_PALETTES = frozenset({"blue", "graphite"})
MONITOR_ROOT = Path(__file__).resolve().parent.parent
SECURITY_DIR = Path(os.environ.get("BABYBOX_PIN_DIR", str(MONITOR_ROOT / "security")))
DEVELOPER_PASSWORD_FILE = Path(
    os.environ.get("BABYBOX_DEVELOPER_PASSWORD_FILE", str(MONITOR_ROOT / "developer.txt"))
)
PIN_ITERATIONS = 180_000
PIN_PATTERN = re.compile(r"^\d{4,8}$")
_pin_guard = threading.Lock()
_pin_failures = 0
_pin_blocked_until = 0.0


def _latest(path: Path) -> dict[str, Any] | None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return None
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            return row
    return None


def _append(directory: Path, filename: str, row: dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / filename).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def _replace_latest(directory: Path, filename: str, row: dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / filename
    temporary = directory / f".{filename}.tmp"
    temporary.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(target)
    try:
        target.chmod(0o600)
    except OSError:
        pass


def load_profile() -> dict[str, Any] | None:
    return _latest(PROFILE_DIR / "profile.jsonl")


def save_profile(row: dict[str, Any]) -> None:
    _append(PROFILE_DIR, "profile.jsonl", row)


def load_theme() -> dict[str, Any] | None:
    return _latest(THEME_DIR / "theme.jsonl")


def save_theme(palette: str) -> dict[str, Any]:
    next_palette = "graphite" if palette == "graphite" else "blue"
    if next_palette not in THEME_PALETTES:
        raise ValueError("Неизвестная тема")
    row = {
        "ts": int(time.time()),
        "palette": next_palette,
    }
    _replace_latest(THEME_DIR, "theme.jsonl", row)
    return row


def load_autonight() -> dict[str, Any] | None:
    return _latest(NIGHTLIGHT_DIR / "nightlight.jsonl")


def save_autonight(enabled: bool) -> dict[str, Any]:
    row = {
        "ts": int(time.time()),
        "enabled": bool(enabled),
    }
    _replace_latest(NIGHTLIGHT_DIR, "nightlight.jsonl", row)
    return row


def load_sensor_stats() -> dict[str, Any] | None:
    return _latest(STATS_DIR / "stats.jsonl")


def save_sensor_stats(enabled: bool) -> dict[str, Any]:
    row = {
        "ts": int(time.time()),
        "enabled": bool(enabled),
    }
    _replace_latest(STATS_DIR, "stats.jsonl", row)
    return row


def load_notifications() -> dict[str, Any] | None:
    return _latest(NOTIFICATIONS_DIR / "notifications.jsonl")


def save_notifications(enabled: bool) -> dict[str, Any]:
    row = {
        "ts": int(time.time()),
        "enabled": bool(enabled),
    }
    _replace_latest(NOTIFICATIONS_DIR, "notifications.jsonl", row)
    return row


def load_alarm_clock() -> dict[str, Any] | None:
    return _latest(ALARM_CLOCK_DIR / "alarm_clock.jsonl")


def save_alarm_clock(
    *,
    enabled: bool,
    hour: int,
    minute: int,
    last_fired_date: str | None = None,
    keep_last_fired: bool = False,
) -> dict[str, Any]:
    hour_i = int(hour)
    minute_i = int(minute)
    if hour_i < 0 or hour_i > 23 or minute_i < 0 or minute_i > 59:
        raise ValueError("Некорректное время будильника")
    previous = load_alarm_clock() or {}
    if keep_last_fired and last_fired_date is None:
        fired = previous.get("last_fired_date")
    else:
        fired = last_fired_date
    row = {
        "ts": int(time.time()),
        "enabled": bool(enabled),
        "hour": hour_i,
        "minute": minute_i,
        "last_fired_date": fired,
        "sound": "alarm-clock.mp3",
    }
    _replace_latest(ALARM_CLOCK_DIR, "alarm_clock.jsonl", row)
    return row


def clear_alarm_clock() -> dict[str, Any]:
    row = {
        "ts": int(time.time()),
        "enabled": False,
        "hour": None,
        "minute": None,
        "last_fired_date": None,
        "sound": "alarm-clock.mp3",
    }
    _replace_latest(ALARM_CLOCK_DIR, "alarm_clock.jsonl", row)
    return row


def load_developer() -> dict[str, Any] | None:
    return _latest(DEVELOPER_DIR / "developer.jsonl")


def save_developer(enabled: bool) -> dict[str, Any]:
    row = {
        "ts": int(time.time()),
        "enabled": bool(enabled),
    }
    _replace_latest(DEVELOPER_DIR, "developer.jsonl", row)
    return row


def load_cooler() -> dict[str, Any] | None:
    return _latest(COOLER_DIR / "cooling.jsonl")


def save_cooler(enabled: bool) -> dict[str, Any]:
    row = {
        "ts": int(time.time()),
        "enabled": bool(enabled),
    }
    _replace_latest(COOLER_DIR, "cooling.jsonl", row)
    return row


def load_developer_password() -> str:
    try:
        text = DEVELOPER_PASSWORD_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "7777"
    for line in text.splitlines():
        value = line.strip()
        if value:
            return value
    return "7777"


def verify_developer_password(password: str) -> bool:
    if not isinstance(password, str):
        return False
    expected = load_developer_password()
    return hmac.compare_digest(password.strip(), expected)


def save_sound_default(filename: str) -> None:
    if not re.fullmatch(r"[a-zA-Z0-9_-]+\.(wav|mp3)", filename):
        raise ValueError("Неизвестный аудиофайл")
    _append(SOUND_SAVE_DIR, "default.jsonl", {
        "ts": int(time.time()),
        "file": filename,
        "path": f"~/BabyBox/monitor/sounds/{filename}",
    })


def load_sound_default() -> dict[str, Any] | None:
    return _latest(SOUND_SAVE_DIR / "default.jsonl")


def _pin_record() -> dict[str, Any] | None:
    return _latest(SECURITY_DIR / "pin.jsonl")


def pin_is_set() -> bool:
    return bool(_pin_record())


def _pin_matches(pin: str, record: dict[str, Any]) -> bool:
    try:
        salt = bytes.fromhex(record["salt"])
        expected = bytes.fromhex(record["hash"])
        actual = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, PIN_ITERATIONS)
        return hmac.compare_digest(actual, expected)
    except (KeyError, TypeError, ValueError):
        return False


def verify_pin(pin: str) -> bool:
    global _pin_failures, _pin_blocked_until
    now = time.monotonic()
    with _pin_guard:
        if now < _pin_blocked_until:
            return False
        record = _pin_record()
        matched = bool(record and _pin_matches(pin, record))
        if matched:
            _pin_failures = 0
            _pin_blocked_until = 0.0
        else:
            _pin_failures += 1
            if _pin_failures >= 5:
                _pin_failures = 0
                _pin_blocked_until = now + 30
        return matched


def save_pin(pin: str) -> None:
    if not PIN_PATTERN.fullmatch(pin):
        raise ValueError("PIN-код должен состоять из 4–8 цифр")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, PIN_ITERATIONS)
    _replace_latest(SECURITY_DIR, "pin.jsonl", {
        "ts": int(time.time()),
        "algorithm": f"pbkdf2-sha256-{PIN_ITERATIONS}",
        "salt": salt.hex(),
        "hash": digest.hex(),
    })
