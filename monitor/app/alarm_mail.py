"""Send climate alarm emails through the BabyBox mailbox."""

from __future__ import annotations

import logging
import smtplib
import threading
import time
from email.message import EmailMessage

import settings_store

log = logging.getLogger(__name__)

SMTP_HOST = "mail.hosting.reg.ru"
SMTP_PORT = 465
SMTP_USER = "notification@baby-box.pro"
SMTP_PASSWORD = "YH&(IBGUgui"

# Same bounds as the web panel (script.js SENSOR_LIMITS).
SENSOR_LIMITS = {
    "temp_c": {"min": 20, "max": 28, "label": "Температура", "unit": "°C"},
    "humidity_pct": {"min": 25, "max": 60, "label": "Влажность", "unit": "%"},
    "co2_ppm": {"min": None, "max": 1000, "label": "Уровень CO₂", "unit": "ppm"},
}

_lock = threading.Lock()
_last_sent: dict[str, float] = {}
_DEDUPE_SEC = 90.0


def _profile_email() -> str:
    profile = settings_store.load_profile() or {}
    email = str(profile.get("email") or "").strip()
    if "@" not in email or " " in email:
        raise ValueError("В профиле не указана почта")
    return email


def _format_value(key: str, value: float) -> str:
    if key == "co2_ppm":
        return str(int(round(value)))
    text = f"{float(value):.1f}"
    return text[:-2] if text.endswith(".0") else text


def _norm_text(key: str) -> str:
    limits = SENSOR_LIMITS[key]
    unit = limits["unit"]
    low = limits["min"]
    high = limits["max"]
    if low is None and high is not None:
        return f"не выше {high} {unit}"
    if high is None and low is not None:
        return f"не ниже {low} {unit}"
    return f"{low}–{high} {unit}"


def build_message(key: str, kind: str, value: float) -> tuple[str, str]:
    limits = SENSOR_LIMITS.get(key)
    if not limits or kind not in {"low", "high"}:
        raise ValueError("Неизвестный датчик")
    direction = "ниже нормы" if kind == "low" else "выше нормы"
    shown = _format_value(key, value)
    subject = f"BabyBox: {limits['label'].lower()} {direction}"
    body = (
        "BabyBox зафиксировал отклонение климата в детской.\n\n"
        f"{limits['label']}: {shown} {limits['unit']}\n"
        f"Состояние: {direction}\n"
        f"Норма: {_norm_text(key)}\n\n"
        "Проверьте комнату.\n\n"
        "Это автоматическое сообщение, отвечать на него не нужно."
    )
    return subject, body


def _remember(key: str) -> bool:
    """Return True if this alarm should be sent (not a recent duplicate)."""
    now = time.monotonic()
    with _lock:
        previous = _last_sent.get(key, 0.0)
        if now - previous < _DEDUPE_SEC:
            return False
        _last_sent[key] = now
        return True


def clear_sent(key: str | None = None) -> None:
    with _lock:
        if key is None:
            _last_sent.clear()
        else:
            _last_sent.pop(key, None)


def send_alarm(key: str, kind: str, value: float, *, force: bool = False) -> dict:
    if not force and not _remember(key):
        return {"sent": False, "skipped": True, "key": key}
    subject, body = build_message(key, kind, float(value))
    recipient = _profile_email()
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = SMTP_USER
    message["To"] = recipient
    message.set_content(body)
    try:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=20) as smtp:
            smtp.login(SMTP_USER, SMTP_PASSWORD)
            smtp.send_message(message)
    except Exception:
        if not force:
            clear_sent(key)
        raise
    log.info("Alarm email sent to %s for %s", recipient, key)
    return {"sent": True, "skipped": False, "key": key, "to": recipient}


def send_exceed_test() -> list[dict]:
    """Three high-alarm letters for the developer sensor test."""
    samples = (
        ("temp_c", "high", 32.4),
        ("humidity_pct", "high", 78.0),
        ("co2_ppm", "high", 1650),
    )
    # Test button must send even if the same alarms were mailed a minute ago.
    clear_sent()
    results = []
    for key, kind, value in samples:
        results.append(send_alarm(key, kind, value, force=True))
        _remember(key)
    return results
