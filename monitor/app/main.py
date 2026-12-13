from flask import Flask, render_template, request, jsonify, Response, send_from_directory
import subprocess
import re
import json
import shutil
import threading
import time
import urllib.request
from pathlib import Path

import alarm_mail
from alarm_clock import alarm_clock
from camera_stream import BOUNDARY, camera
from dht_sensor import dht
from lullaby_player import lullaby
from media_store import media_store
from mq135_sensor import mq135
from cooler import cooler
from nightlight import nightlight
import sensor_calm
import sensor_override
import settings_store
import ssh_console
from sensor_history import day_report
from battery import battery
from mic_stream import mic_stream
from voice_note import voice_note


def _oled_safe(fn_name: str, *args, **kwargs) -> None:
    """OLED overlays must never break the web panel."""
    try:
        import oled_status

        getattr(oled_status, fn_name)(*args, **kwargs)
    except Exception:
        pass


# Night light must never block Wi-Fi setup / the web panel.
try:
    nightlight.set(False, source="auto")
    nightlight.start_auto_loop()
except Exception:
    pass

# Cooler fan (MOSFET on GPIO21) — restore last state from Save_BabyBox/cooling.
try:
    _cooler_row = settings_store.load_cooler() or {}
    cooler.set(bool(_cooler_row.get("enabled")))
except Exception:
    try:
        cooler.set(False)
    except Exception:
        pass

try:
    alarm_clock.start_loop()
except Exception:
    pass

try:
    battery.start()
except Exception:
    pass

MONITOR_ROOT = Path(__file__).resolve().parent.parent

app = Flask(
    __name__,
    template_folder=str(MONITOR_ROOT / "templates"),
    static_folder=str(MONITOR_ROOT / "static"),
)
BOUNDARY_NAME = BOUNDARY.decode("ascii")
IMG_DIR = MONITOR_ROOT / "img"
SOUNDS_DIR = MONITOR_ROOT / "sounds"
AVATAR_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


@app.route("/img/<path:filename>")
def img_files(filename):
    return send_from_directory(IMG_DIR, filename)


@app.route("/sounds/<path:filename>")
def sound_file(filename):
    return send_from_directory(SOUNDS_DIR, filename, conditional=True)


def _profile_has_content(profile: dict) -> bool:
    return bool(
        str(profile.get("first_name") or "").strip()
        or str(profile.get("last_name") or "").strip()
        or str(profile.get("email") or "").strip()
        or profile.get("avatar")
    )


@app.route("/api/profile", methods=["GET", "POST"])
def api_profile():
    if request.method == "GET":
        try:
            profile = settings_store.load_profile() or {}
            avatar = profile.get("avatar")
            profile["avatar_url"] = f"/api/profile/avatar/{avatar}" if avatar else None
            return jsonify(profile=profile, saved=_profile_has_content(profile))
        except OSError:
            return jsonify(saved=False, error="Нет доступа к папке профиля на устройстве"), 503

    first_name = request.form.get("first_name", "").strip()
    last_name = request.form.get("last_name", "").strip()
    email = request.form.get("email", "").strip()
    if len(first_name) > 80 or len(last_name) > 80 or len(email) > 254:
        return jsonify(error="Проверьте длину полей профиля"), 400
    if email and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        return jsonify(error="Укажите корректный адрес почты"), 400

    try:
        old = settings_store.load_profile() or {}
    except OSError:
        return jsonify(saved=False, error="Нет доступа к папке профиля на устройстве"), 503

    avatar_file = request.files.get("avatar")
    avatar_name = old.get("avatar")
    if avatar_file and avatar_file.filename:
        suffix = Path(avatar_file.filename).suffix.lower()
        if suffix not in AVATAR_EXTENSIONS:
            return jsonify(error="Аватар должен быть JPG, PNG или WebP"), 400
        data = avatar_file.read(4 * 1024 * 1024 + 1)
        if len(data) > 4 * 1024 * 1024:
            return jsonify(error="Размер аватара не должен превышать 4 МБ"), 413
        avatar_name = f"avatar{suffix}"
        try:
            settings_store.PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            for stale in settings_store.PROFILE_DIR.glob("avatar.*"):
                if stale.name != avatar_name:
                    try:
                        stale.unlink()
                    except OSError:
                        pass
            (settings_store.PROFILE_DIR / avatar_name).write_bytes(data)
        except OSError:
            return jsonify(saved=False, error="Нет доступа к папке профиля на устройстве"), 503

    profile = {
        "ts": int(time.time()),
        "first_name": first_name,
        "last_name": last_name,
        "email": email,
        "avatar": avatar_name,
    }
    try:
        settings_store.save_profile(profile)
    except OSError:
        return jsonify(saved=False, error="Нет доступа к папке профиля на устройстве"), 503
    profile["avatar_url"] = f"/api/profile/avatar/{avatar_name}" if avatar_name else None
    return jsonify(saved=True, profile=profile)


@app.route("/api/profile/avatar/<path:filename>")
def api_profile_avatar(filename):
    if filename not in {"avatar.jpg", "avatar.jpeg", "avatar.png", "avatar.webp"}:
        return jsonify(error="Файл не найден"), 404
    try:
        return send_from_directory(settings_store.PROFILE_DIR, filename)
    except OSError:
        return jsonify(error="Файл не найден"), 404


@app.route("/api/theme", methods=["GET", "POST"])
def api_theme():
    if request.method == "GET":
        try:
            theme = settings_store.load_theme() or {}
        except OSError:
            return jsonify(saved=False, error="Нет доступа к папке темы на устройстве"), 503
        palette = theme.get("palette") if theme.get("palette") in {"blue", "graphite"} else "graphite"
        return jsonify(saved=bool(theme), palette=palette, theme=theme)

    data = request.get_json(silent=True) or {}
    palette = data.get("palette", "blue")
    if palette not in {"blue", "graphite"}:
        return jsonify(error="Выберите синюю или чёрную тему"), 400
    try:
        theme = settings_store.save_theme(palette)
    except OSError:
        return jsonify(saved=False, error="Нет доступа к папке темы на устройстве"), 503
    except ValueError as error:
        return jsonify(error=str(error)), 400
    return jsonify(saved=True, palette=theme["palette"], theme=theme)


@app.route("/api/autonight", methods=["GET", "POST"])
def api_autonight():
    if request.method == "GET":
        try:
            row = settings_store.load_autonight() or {}
        except OSError:
            return jsonify(saved=False, error="Нет доступа к папке ночника на устройстве"), 503
        enabled = bool(row.get("enabled")) if row else False
        return jsonify(
            saved=bool(row),
            enabled=enabled,
            nightlight=row,
            **nightlight.status(),
        )

    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled"))
    try:
        row = settings_store.save_autonight(enabled)
    except OSError:
        return jsonify(saved=False, error="Нет доступа к папке ночника на устройстве"), 503
    nightlight.set_auto_enabled(enabled)
    return jsonify(saved=True, enabled=row["enabled"], nightlight=row, **nightlight.status())


@app.route("/api/notifications", methods=["GET", "POST"])
def api_notifications():
    if request.method == "GET":
        try:
            row = settings_store.load_notifications() or {}
        except OSError:
            return jsonify(saved=False, error="Нет доступа к папке уведомлений на устройстве"), 503
        enabled = bool(row.get("enabled")) if row else False
        return jsonify(saved=bool(row), enabled=enabled, notifications=row)

    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled"))
    try:
        row = settings_store.save_notifications(enabled)
    except OSError:
        return jsonify(saved=False, error="Нет доступа к папке уведомлений на устройстве"), 503
    return jsonify(saved=True, enabled=row["enabled"], notifications=row)


@app.route("/api/alarm", methods=["GET", "POST"])
def api_alarm():
    if request.method == "GET":
        try:
            row = settings_store.load_alarm_clock() or {}
        except OSError:
            return jsonify(saved=False, error="Нет доступа к папке будильника на устройстве"), 503
        return jsonify(saved=bool(row), alarm=row, **alarm_clock.status())

    data = request.get_json(silent=True) or {}
    action = str(data.get("action") or "set").strip().lower()

    try:
        if action in {"delete", "clear", "off"}:
            status = alarm_clock.delete_alarm()
            return jsonify(saved=True, action="delete", **status)

        if action == "dismiss":
            return jsonify(ok=True, action="dismiss", **alarm_clock.dismiss())

        if action == "snooze":
            minutes = int(data.get("minutes") or 5)
            return jsonify(ok=True, action="snooze", **alarm_clock.snooze(minutes))

        # set / update
        if "hour" in data and "minute" in data:
            hour = int(data.get("hour"))
            minute = int(data.get("minute"))
        else:
            time_raw = str(data.get("time") or "").strip()
            if ":" not in time_raw:
                return jsonify(error="Укажите время будильника"), 400
            hour_s, minute_s = time_raw.split(":", 1)
            hour = int(hour_s)
            minute = int(minute_s)
        enabled = bool(data.get("enabled", True))
        status = alarm_clock.set_alarm(hour, minute, enabled=enabled)
        return jsonify(saved=True, action="set", **status)
    except OSError:
        return jsonify(saved=False, error="Нет доступа к папке будильника на устройстве"), 503
    except (TypeError, ValueError) as error:
        return jsonify(error=str(error) or "Некорректные данные будильника"), 400


def _developer_enabled() -> bool:
    try:
        row = settings_store.load_developer() or {}
    except OSError:
        return False
    return bool(row.get("enabled"))


def _read_cpu_temp_c() -> float | None:
    candidates = (
        Path("/sys/class/thermal/thermal_zone0/temp"),
        Path("/sys/class/hwmon/hwmon0/temp1_input"),
    )
    for path in candidates:
        try:
            raw = path.read_text(encoding="utf-8").strip()
            value = float(raw)
            if value > 1000:
                value /= 1000.0
            return round(value, 1)
        except (OSError, ValueError):
            continue
    try:
        out = subprocess.check_output(
            ["vcgencmd", "measure_temp"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=1.5,
        )
        match = re.search(r"temp=([0-9.]+)", out)
        if match:
            return round(float(match.group(1)), 1)
    except (FileNotFoundError, subprocess.SubprocessError, ValueError):
        pass
    return None


def _read_meminfo() -> dict[str, int]:
    info: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) < 2:
                continue
            key = parts[0].rstrip(":")
            try:
                info[key] = int(parts[1]) * 1024
            except ValueError:
                continue
    except OSError:
        pass
    return info


def _read_cpu_times() -> tuple[int, int] | None:
    try:
        line = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0]
    except (OSError, IndexError):
        return None
    parts = line.split()
    if not parts or parts[0] != "cpu" or len(parts) < 5:
        return None
    try:
        values = [int(item) for item in parts[1:]]
    except ValueError:
        return None
    total = sum(values)
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return total, idle


_cpu_sample_lock = threading.Lock()
_cpu_sample: tuple[int, int] | None = None


def _cpu_usage_percent() -> float | None:
    global _cpu_sample
    current = _read_cpu_times()
    if current is None:
        return None
    with _cpu_sample_lock:
        previous = _cpu_sample
        _cpu_sample = current
    if previous is None:
        return None
    total_delta = current[0] - previous[0]
    idle_delta = current[1] - previous[1]
    if total_delta <= 0:
        return 0.0
    busy = max(0.0, min(100.0, (1.0 - (idle_delta / total_delta)) * 100.0))
    return round(busy, 1)


def _bytes_label(value: int) -> str:
    units = ("Б", "КБ", "МБ", "ГБ", "ТБ")
    amount = float(max(0, value))
    unit = units[0]
    for candidate in units:
        unit = candidate
        if amount < 1024 or candidate == units[-1]:
            break
        amount /= 1024.0
    if unit in ("Б", "КБ"):
        return f"{int(amount)} {unit}"
    return f"{amount:.1f} {unit}"


def _is_ipv4(value: str | None) -> bool:
    return bool(value and re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", value))


def _request_host_ip() -> str | None:
    """IP from the URL the browser used to open the panel (most accurate)."""
    try:
        host = (request.host or "").split(":")[0].strip()
    except RuntimeError:
        return None
    if _is_ipv4(host) and not host.startswith("127."):
        return host
    return None


def _device_ipv4_addresses() -> list[str]:
    addresses: list[str] = []

    # 1) Address from the current HTTP request host — what the user actually opened.
    via_request = _request_host_ip()
    if via_request:
        addresses.append(via_request)

    # 2) Default-route interface IP.
    try:
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            peer = sock.getsockname()[0]
            if _is_ipv4(peer) and not peer.startswith("127.") and peer not in addresses:
                addresses.append(peer)
    except OSError:
        pass

    # 3) All host addresses as fallback.
    try:
        result = subprocess.run(
            ["hostname", "-I"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        for token in (result.stdout or "").split():
            if _is_ipv4(token) and not token.startswith("127.") and token not in addresses:
                addresses.append(token)
    except (FileNotFoundError, subprocess.SubprocessError):
        pass

    # Keep discovery order, but push setup-AP / link-local to the end.
    ranked = sorted(
        addresses,
        key=lambda ip: (ip.startswith("192.168.4."), ip.startswith("169.254.")),
    )
    return ranked


def _primary_device_ip() -> str | None:
    addresses = _device_ipv4_addresses()
    return addresses[0] if addresses else None


def _vnc_url(ip: str) -> str:
    # Separate noVNC service on :6080 (does not touch the panel on :5000).
    return f"http://{ip}:6080/vnc.html?autoconnect=1&resize=scale"


def _system_stats() -> dict:
    mem = _read_meminfo()
    mem_total = int(mem.get("MemTotal") or 0)
    mem_available = int(mem.get("MemAvailable") or mem.get("MemFree") or 0)
    mem_used = max(0, mem_total - mem_available) if mem_total else 0
    mem_pct = round((mem_used / mem_total) * 100.0, 1) if mem_total else 0.0

    try:
        disk = shutil.disk_usage("/")
        disk_total = int(disk.total)
        disk_used = int(disk.used)
        disk_free = int(disk.free)
    except OSError:
        disk_total = disk_used = disk_free = 0
    disk_pct = round((disk_used / disk_total) * 100.0, 1) if disk_total else 0.0

    cpu_temp = _read_cpu_temp_c()
    cpu_usage = _cpu_usage_percent()
    ip = _primary_device_ip()
    return {
        "cpu_temp_c": cpu_temp,
        "cpu_usage_pct": cpu_usage,
        "ip": ip,
        "ips": _device_ipv4_addresses(),
        "ssh_user": ssh_console.SSH_USER,
        "ssh_target": f"{ssh_console.SSH_USER}@{ip or '—'}",
        "vnc_url": _vnc_url(ip) if ip else None,
        "vnc_port": 5900,
        "ram": {
            "total_bytes": mem_total,
            "used_bytes": mem_used,
            "free_bytes": mem_available,
            "used_pct": mem_pct,
            "total_label": _bytes_label(mem_total),
            "used_label": _bytes_label(mem_used),
            "free_label": _bytes_label(mem_available),
        },
        "disk": {
            "total_bytes": disk_total,
            "used_bytes": disk_used,
            "free_bytes": disk_free,
            "used_pct": disk_pct,
            "total_label": _bytes_label(disk_total),
            "used_label": _bytes_label(disk_used),
            "free_label": _bytes_label(disk_free),
        },
        "ssh": ssh_console.status(),
        **cooler.status(),
        **sensor_override.status(),
    }


@app.route("/api/developer", methods=["GET", "POST"])
def api_developer():
    if request.method == "GET":
        try:
            row = settings_store.load_developer() or {}
        except OSError:
            return jsonify(saved=False, error="Нет доступа к папке разработчика на устройстве"), 503
        enabled = bool(row.get("enabled")) if row else False
        return jsonify(saved=bool(row), enabled=enabled, developer=row)

    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled"))
    if enabled:
        password = data.get("password", "")
        if not isinstance(password, str) or not settings_store.verify_developer_password(password):
            return jsonify(saved=False, enabled=False, error="Пароль не подошёл"), 403
    try:
        row = settings_store.save_developer(enabled)
    except OSError:
        return jsonify(saved=False, error="Нет доступа к папке разработчика на устройстве"), 503
    if not enabled:
        sensor_override.set_enabled(False)
    return jsonify(saved=True, enabled=row["enabled"], developer=row)


@app.route("/api/developer/verify", methods=["POST"])
def api_developer_verify():
    data = request.get_json(silent=True) or {}
    password = data.get("password", data.get("pin", ""))
    if not isinstance(password, str) or not password.strip():
        return jsonify(ok=False, error="Введите пароль"), 400
    if not settings_store.verify_developer_password(password):
        return jsonify(ok=False, error="Пароль не подошёл"), 403
    return jsonify(ok=True)


@app.route("/api/developer/system")
def api_developer_system():
    if not _developer_enabled():
        return jsonify(error="Режим разработчика выключен"), 403
    return jsonify(ok=True, **_system_stats())


def _measure_download_mbps(byte_count: int = 1_500_000) -> dict:
    """One-shot download sample. Not stored — the browser keeps the number until reload."""
    urls = (
        f"https://speed.cloudflare.com/__down?bytes={byte_count}",
        "https://proof.ovh.net/files/1Mb.dat",
    )
    last_error = "Нет ответа от тестовых серверов"
    for url in urls:
        try:
            request_obj = urllib.request.Request(url, headers={"User-Agent": "BabyBox"})
            started = time.perf_counter()
            total = 0
            with urllib.request.urlopen(request_obj, timeout=20) as response:
                while total < byte_count:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
            elapsed = max(time.perf_counter() - started, 0.001)
            if total < 50_000:
                last_error = "Слишком короткий ответ"
                continue
            mbps = (total * 8) / elapsed / 1_000_000
            return {
                "ok": True,
                "mbps": round(mbps, 1),
                "bytes": total,
                "seconds": round(elapsed, 2),
            }
        except Exception as exc:
            last_error = str(exc)
            continue
    return {"ok": False, "error": last_error}


@app.route("/api/developer/speed", methods=["POST"])
def api_developer_speed():
    if not _developer_enabled():
        return jsonify(ok=False, error="Режим разработчика выключен"), 403
    result = _measure_download_mbps()
    if not result.get("ok"):
        return jsonify(result), 502
    return jsonify(result)


@app.route("/api/developer/sensors-exceed", methods=["GET", "POST"])
def api_developer_sensors_exceed():
    if request.method == "GET":
        return jsonify(ok=True, enabled=sensor_override.is_enabled(), **sensor_override.status())
    data = request.get_json(silent=True) or {}
    enabled = sensor_override.set_enabled(bool(data.get("enabled")))
    mailed = None
    mail_error = None
    if enabled:
        try:
            mailed = alarm_mail.send_exceed_test()
        except Exception as exc:
            app.logger.exception("Exceed-test alarm email failed")
            mail_error = str(exc)
    else:
        alarm_mail.clear_sent()
    return jsonify(
        ok=True,
        enabled=enabled,
        mailed=mailed,
        mail_error=mail_error,
        **sensor_override.status(),
    )


@app.route("/api/sensors/calm", methods=["GET", "POST"])
def api_sensors_calm():
    if request.method == "GET":
        return jsonify(ok=True, enabled=sensor_calm.is_enabled())
    data = request.get_json(silent=True) or {}
    enabled = sensor_calm.set_enabled(bool(data.get("enabled")))
    return jsonify(ok=True, enabled=enabled, saved=True)


@app.route("/api/alarm/email", methods=["POST"])
def api_alarm_email():
    data = request.get_json(silent=True) or {}
    if data.get("clear"):
        key = data.get("key")
        alarm_mail.clear_sent(key if isinstance(key, str) and key else None)
        return jsonify(ok=True, cleared=True)
    key = data.get("key")
    kind = data.get("kind")
    try:
        value = float(data.get("value"))
    except (TypeError, ValueError):
        return jsonify(sent=False, error="Некорректное значение датчика"), 400
    if key not in alarm_mail.SENSOR_LIMITS or kind not in {"low", "high"}:
        return jsonify(sent=False, error="Неизвестный аларм"), 400
    try:
        result = alarm_mail.send_alarm(key, kind, value)
    except ValueError as exc:
        return jsonify(sent=False, error=str(exc)), 400
    except OSError as exc:
        app.logger.exception("Alarm email failed")
        return jsonify(sent=False, error="Не удалось отправить письмо"), 502
    except Exception:
        app.logger.exception("Alarm email failed")
        return jsonify(sent=False, error="Не удалось отправить письмо"), 502
    return jsonify(ok=True, **result)


@app.route("/api/developer/cooler", methods=["GET", "POST"])
def api_developer_cooler():
    if not _developer_enabled():
        return jsonify(ok=False, error="Режим разработчика выключен"), 403

    if request.method == "GET":
        try:
            row = settings_store.load_cooler() or {}
        except OSError:
            row = {}
        return jsonify(ok=True, saved=bool(row), enabled=cooler.is_on(), cooling=row, **cooler.status())

    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled"))
    if not cooler.set(enabled):
        return jsonify(ok=False, error=cooler.status().get("cooler_error") or "Не удалось переключить кулер", **cooler.status()), 500
    try:
        row = settings_store.save_cooler(enabled)
    except OSError:
        return jsonify(
            ok=True,
            saved=False,
            enabled=cooler.is_on(),
            error="Кулер переключён, но состояние не сохранено",
            **cooler.status(),
        )
    return jsonify(ok=True, saved=True, enabled=row["enabled"], cooling=row, **cooler.status())


@app.route("/api/developer/ssh", methods=["GET", "POST", "DELETE"])
def api_developer_ssh():
    if not _developer_enabled():
        return jsonify(ok=False, error="Режим разработчика выключен"), 403

    if request.method == "GET":
        return jsonify(ok=True, output=ssh_console.read_output(), **ssh_console.status())

    if request.method == "DELETE":
        return jsonify(ok=True, **ssh_console.stop())

    data = request.get_json(silent=True) or {}
    action = str(data.get("action") or "input").strip().lower()
    if action == "connect":
        host = data.get("host") or _primary_device_ip() or "127.0.0.1"
        try:
            state = ssh_console.start(str(host))
        except RuntimeError as error:
            return jsonify(ok=False, error=str(error)), 500
        return jsonify(ok=True, output=ssh_console.read_output(), **state)

    if action == "disconnect":
        return jsonify(ok=True, **ssh_console.stop())

    if action == "complete":
        line = data.get("input", data.get("line", ""))
        if not isinstance(line, str):
            return jsonify(ok=False, error="Некорректная строка"), 400
        try:
            result = ssh_console.complete(line)
        except RuntimeError as error:
            return jsonify(ok=False, error=str(error)), 409
        return jsonify(ok=True, **result)

    text = data.get("input", data.get("command", ""))
    if not isinstance(text, str) or text == "":
        return jsonify(ok=False, error="Пустая команда"), 400
    try:
        state = ssh_console.write(text)
    except RuntimeError as error:
        return jsonify(ok=False, error=str(error)), 409
    return jsonify(ok=True, **state)


@app.route("/api/developer/shutdown", methods=["POST"])
def api_developer_shutdown():
    if not _developer_enabled():
        return jsonify(ok=False, error="Режим разработчика выключен"), 403
    data = request.get_json(silent=True) or {}
    password = data.get("password", data.get("pin", ""))
    if not isinstance(password, str) or not settings_store.verify_developer_password(password):
        return jsonify(ok=False, error="Пароль не подошёл"), 403

    def _shutdown_later() -> None:
        time.sleep(1.2)
        commands = (
            ["/sbin/shutdown", "-h", "now"],
            ["sudo", "-n", "/sbin/shutdown", "-h", "now"],
        )
        for command in commands:
            try:
                result = subprocess.run(command, check=False, capture_output=True, text=True, timeout=5)
                if result.returncode == 0:
                    app.logger.info("Developer shutdown requested via %s", command[0])
                    return
            except Exception:
                app.logger.exception("Developer shutdown failed for %s", command)
        app.logger.error("Developer shutdown could not start")

    threading.Thread(target=_shutdown_later, daemon=True).start()
    return jsonify(ok=True, message="Выключение начато")


def _list_sound_files() -> list[str]:
    if not SOUNDS_DIR.exists():
        return []
    names = {
        path.name
        for pattern in ("*.wav", "*.mp3")
        for path in SOUNDS_DIR.glob(pattern)
        if path.is_file()
    }
    return sorted(names)


@app.route("/api/sounds", methods=["GET", "POST"])
def api_sounds():
    sound_files = _list_sound_files()
    if request.method == "GET":
        try:
            selected = settings_store.load_sound_default()
        except OSError:
            selected = None
        return jsonify(sounds=[{"name": name, "url": f"/sounds/{name}"} for name in sound_files],
                       default=(selected or {}).get("file"))

    filename = (request.get_json(silent=True) or {}).get("file", "")
    if filename not in sound_files:
        return jsonify(error="Выберите мелодию из списка"), 400
    try:
        settings_store.save_sound_default(filename)
    except OSError:
        return jsonify(saved=False, error="Нет доступа к папке звуков на устройстве"), 503
    except ValueError as error:
        return jsonify(error=str(error)), 400
    return jsonify(saved=True, file=filename,
                   path=f"~/BabyBox/monitor/sounds/{filename}")


@app.route("/api/pin/status")
def api_pin_status():
    try:
        return jsonify(configured=settings_store.pin_is_set())
    except OSError:
        return jsonify(configured=False, error="Нет доступа к папке безопасности на устройстве"), 503


@app.route("/api/pin/set", methods=["POST"])
def api_pin_set():
    data = request.get_json(silent=True) or {}
    pin = data.get("pin", "")
    if not isinstance(pin, str) or not settings_store.PIN_PATTERN.fullmatch(pin):
        return jsonify(error="PIN-код должен состоять из 4–8 цифр"), 400
    try:
        if settings_store.pin_is_set() and not settings_store.verify_pin(str(data.get("current_pin", ""))):
            return jsonify(error="Текущий PIN-код не подошёл"), 403
        settings_store.save_pin(pin)
    except OSError:
        return jsonify(saved=False, error="Нет доступа к папке безопасности на устройстве"), 503
    return jsonify(saved=True)


@app.route("/api/pin/verify", methods=["POST"])
def api_pin_verify():
    data = request.get_json(silent=True) or {}
    pin = data.get("pin", "")
    if not isinstance(pin, str) or not settings_store.PIN_PATTERN.fullmatch(pin):
        return jsonify(unlocked=False, error="Введите PIN-код из 4–8 цифр"), 400
    try:
        configured = settings_store.pin_is_set()
        if not configured:
            return jsonify(unlocked=False, error="PIN-код ещё не настроен"), 409
        if not settings_store.verify_pin(pin):
            return jsonify(unlocked=False, error="PIN-код не подошёл или включена пауза после ошибок"), 403
    except OSError:
        return jsonify(unlocked=False, error="Нет доступа к папке безопасности на устройстве"), 503
    return jsonify(unlocked=True)


def run_nmcli(args, timeout=20):
    """Run nmcli and return the result."""
    return subprocess.run(
        ["/usr/bin/nmcli"] + args,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False
    )


def connect_wifi_background(ssid, password):
    """Join home Wi-Fi after the phone has received the HTTP response."""
    time.sleep(1.5)
    try:
        result = subprocess.run(
            ["sudo", "-n", "/usr/local/sbin/babybox-wifi"],
            input=json.dumps({"ssid": ssid, "password": password}),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode == 0:
            app.logger.info("Wi-Fi connected to %r", ssid)
        else:
            app.logger.warning(
                "Wi-Fi connection failed for SSID %r: %s",
                ssid,
                result.stderr.strip() or result.stdout.strip(),
            )
    except Exception:
        app.logger.exception("Background Wi-Fi connect failed for %r", ssid)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/wifi")
def wifi_setup():
    return render_template("wifi_setup.html")


@app.route("/api/camera")
def api_camera():
    """Camera status for the web panel (auto-connect uses /stream)."""
    if not camera.available:
        camera.start()
    return jsonify(camera.status())


@app.route("/api/mic")
def api_mic():
    """USB / ALSA mic availability for the camera audio panel."""
    return jsonify(mic_stream.status())


@app.route("/api/status")
def api_status():
    """Live sensor readings for the web panel (climate + CO₂ + night light)."""
    payload = dht.status()
    payload.update(mq135.status())
    payload.update(nightlight.status())
    payload.update(lullaby.status())
    payload.update(alarm_clock.status())
    payload.update(voice_note.status())
    payload.update(battery.status())
    # While alarm/voice owns speakers, don't show lullaby as "playing".
    if payload.get("alarm_ringing") or payload.get("voice_playing"):
        payload["lullaby"] = False
    # Developer test: force readings past alarm limits.
    payload = sensor_override.apply(payload)
    payload = sensor_calm.apply(payload)
    return jsonify(payload)


@app.route("/api/control", methods=["POST"])
def api_control():
    """Device controls from the web panel (night light, …)."""
    data = request.get_json(silent=True) or {}
    action = data.get("action")
    enabled = bool(data.get("enabled"))

    if action == "light":
        ok = nightlight.set(enabled, source="manual")
        status = nightlight.status()
        if not ok:
            return jsonify(
                error=status.get("error") or "Не удалось переключить ночник",
                light=nightlight.is_on(),
                **status,
            ), 500
        if enabled and nightlight.is_on():
            _oled_safe("flash_lamp")
        return jsonify(ok=True, action="light", enabled=nightlight.is_on(), **status)

    if action == "lullaby":
        # Playback on Raspberry Pi speakers / Mini Jack (not in the browser).
        filename = data.get("file")
        ok = lullaby.set(enabled, filename if isinstance(filename, str) else None)
        if enabled and ok:
            # Let backend probe PipeWire/ALSA before answering the UI.
            time.sleep(0.6)
        status = lullaby.status()
        if enabled and (not ok or (not status.get("lullaby") and status.get("lullaby_error"))):
            return jsonify(
                error=status.get("lullaby_error") or "Не удалось запустить колыбельную на BabyBox",
                **status,
            ), 500
        _oled_safe("set_lullaby", lullaby.is_playing())
        return jsonify(ok=True, action="lullaby", enabled=lullaby.is_playing(), **status)

    return jsonify(error=f"Unknown action: {action}"), 400


@app.route("/api/reports/today")
def api_reports_today():
    """Daily climate report: series + min/max/current for the Reports tab."""
    return jsonify(day_report())


@app.route("/api/voice", methods=["POST"])
def api_voice():
    """Upload a parent voice note and play it on the Pi speakers."""
    uploaded = request.files.get("file") or request.files.get("audio")
    if uploaded is None:
        return jsonify(error="Нет аудиофайла"), 400
    data = uploaded.read()
    if not data:
        return jsonify(error="Пустой голосовой файл"), 400
    if len(data) > 8 * 1024 * 1024:
        return jsonify(error="Голосовое слишком большое (макс. 8 МБ)"), 400
    filename = uploaded.filename or "voice.webm"
    try:
        path = voice_note.save_upload(data, filename)
    except OSError:
        return jsonify(error="Не удалось сохранить голосовое на BabyBox"), 503
    ok = voice_note.play_file(path)
    if not ok:
        status = voice_note.status()
        return jsonify(
            error=status.get("voice_error") or "Не удалось запустить голосовое",
            **status,
        ), 500
    # Wait until ALSA/PipeWire backend really starts (convert + aplay), not just thread spawn.
    started = voice_note.wait_until_started(5.0)
    status = voice_note.status()
    if not started:
        return jsonify(
            error=status.get("voice_error") or "Голосовое не заиграло на динамиках BabyBox",
            **status,
        ), 500
    _oled_safe("set_voice", True)
    return jsonify(ok=True, playing=True, **status)


@app.route("/stream")
def video_stream():
    """MJPEG multipart stream from the CSI / ribbon-cable Pi Camera."""
    return Response(
        camera.mjpeg_generator(),
        mimetype=f"multipart/x-mixed-replace; boundary={BOUNDARY_NAME}",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Access-Control-Allow-Origin": "*",
        },
    )


@app.route("/stream/audio")
def audio_stream():
    """Live WAV from the USB mic. Capture runs only while this response is open."""
    status = mic_stream.status()
    if not status.get("available"):
        return jsonify(error=status.get("error") or "Микрофон недоступен"), 503
    if status.get("listening"):
        return jsonify(error="Микрофон уже слушает другой клиент"), 409

    proc, first, error = mic_stream.open_capture()
    if error or proc is None or first is None:
        return jsonify(error=error or mic_stream.status().get("error") or "Нет данных с микрофона"), 503

    def generate():
        from mic_stream import _wav_header

        try:
            yield _wav_header()
            yield first
            assert proc.stdout is not None
            while True:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                yield chunk
        finally:
            mic_stream.release_capture(proc)

    return Response(
        generate(),
        mimetype=mic_stream.mime_type,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Access-Control-Allow-Origin": "*",
            "X-Accel-Buffering": "no",
        },
    )


@app.route("/api/media")
def api_media_list():
    return jsonify(items=media_store.list_items(), save_dir=str(media_store.root))


@app.route("/api/media/file/<path:filename>")
def api_media_file(filename):
    path = media_store.resolve(filename)
    if path is None or not path.is_file():
        return jsonify(error="Файл не найден"), 404
    return send_from_directory(media_store.root, path.name)


@app.route("/api/media/snapshot", methods=["POST"])
def api_media_snapshot():
    frame = camera.capture_jpeg()
    if not frame:
        return jsonify(error=camera.error or "Не удалось получить кадр с камеры"), 503
    item = media_store.save_bytes(frame, kind="photo", ext=".jpg")
    return jsonify(item=item, message="Снимок сохранён в Записи")


@app.route("/api/media/record/start", methods=["POST"])
def api_media_record_start():
    path = media_store.prepare_path("video", ".mp4")
    ok, message = camera.start_clip(path)
    if not ok:
        return jsonify(error=message, recording=camera.recording), 409 if camera.recording else 503
    return jsonify(recording=True, message=message, name=path.name)


@app.route("/api/media/record/stop", methods=["POST"])
def api_media_record_stop():
    ok, path, message = camera.stop_clip()
    if not ok or path is None:
        return jsonify(error=message, recording=False), 400
    item = media_store.meta_for(path)
    return jsonify(item=item, recording=False, message=message)


@app.route("/api/media/upload", methods=["POST"])
def api_media_upload():
    uploaded = request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify(error="Файл не передан"), 400
    data = uploaded.read()
    if not data:
        return jsonify(error="Пустой файл"), 400
    kind = (request.form.get("kind") or "clip").strip().lower()
    if kind not in {"photo", "clip", "video"}:
        kind = "clip"
    if kind == "video":
        kind = "clip"
    item = media_store.save_upload(data, uploaded.filename, kind=kind)
    return jsonify(item=item, message="Файл сохранён в Записи")


@app.route("/api/media/<path:filename>", methods=["DELETE"])
def api_media_delete(filename):
    if not media_store.delete(filename):
        return jsonify(error="Файл не найден"), 404
    return jsonify(ok=True, message="Файл удалён")


@app.route("/wifi/networks")
def wifi_networks():
    try:
        result = run_nmcli([
            "-t", "-f", "SSID,SECURITY",
            "device", "wifi", "list", "--rescan", "yes"
        ])
    except subprocess.TimeoutExpired:
        return jsonify(error="Wi-Fi scan timed out. Please try again."), 504

    if result.returncode != 0:
        return jsonify(error="Failed to scan Wi-Fi networks."), 500

    networks = []
    seen = set()

    for line in result.stdout.splitlines():
        if not line.strip():
            continue

        parts = re.split(r"(?<!\\):", line, maxsplit=1)
        if len(parts) != 2:
            continue

        ssid = parts[0].replace(r"\:", ":").replace(r"\\", "\\").strip()
        security = parts[1].replace(r"\:", ":").replace(r"\\", "\\").strip()

        if ssid and ssid not in seen:
            networks.append({
                "ssid": ssid,
                "security": security or "Open network"
            })
            seen.add(ssid)

    return jsonify(networks=networks)


@app.route("/wifi/connect", methods=["POST"])
def wifi_connect():
    data = request.get_json(silent=True) or {}
    ssid = data.get("ssid", "")
    password = data.get("password", "")

    if not isinstance(ssid, str) or not ssid.strip():
        return jsonify(error="Please select a Wi-Fi network."), 400

    ssid = ssid.strip()

    if len(ssid) > 32:
        return jsonify(error="The Wi-Fi network name is too long."), 400

    if not isinstance(password, str) or len(password) > 63:
        return jsonify(error="Invalid Wi-Fi password."), 400

    # Reply first: killing the AP mid-request makes the phone show "Load failed".
    threading.Thread(
        target=connect_wifi_background,
        args=(ssid, password),
        daemon=True,
    ).start()

    return jsonify(message="Теперь можно открыть панель: https://baby-box.pro")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, threaded=True)
