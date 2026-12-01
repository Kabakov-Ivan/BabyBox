"""USB / ALSA microphone → live MP3 HTTP stream for the web panel.

Capture runs only while a browser is listening (/stream/audio). Mute, reload,
or closing the tab stops ffmpeg so the mic is not always recording.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
from typing import Generator, Optional

log = logging.getLogger(__name__)


def _session_env() -> dict[str, str]:
    env = os.environ.copy()
    uid = os.getuid()
    runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
    env["XDG_RUNTIME_DIR"] = runtime
    env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={runtime}/bus"
    pulse = f"{runtime}/pulse/native"
    if os.path.exists(pulse):
        env["PULSE_SERVER"] = f"unix:{pulse}"
    path = env.get("PATH", "")
    env["PATH"] = f"/usr/local/bin:/usr/bin:/bin:{path}" if path else "/usr/local/bin:/usr/bin:/bin"
    return env


def _which(name: str) -> Optional[str]:
    env = _session_env()
    found = shutil.which(name, path=env.get("PATH"))
    if found:
        return found
    for prefix in ("/usr/bin", "/usr/local/bin"):
        candidate = f"{prefix}/{name}"
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _run(cmd: list[str], timeout: float = 8.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=_session_env(),
    )


class MicStream:
    """Exclusive ALSA→MP3 capture for the camera audio panel."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._device: Optional[str] = None
        self._label: Optional[str] = None
        self._error: Optional[str] = None
        self._probed = False
        self._active = False

    def status(self) -> dict:
        self.probe()
        with self._lock:
            return {
                "available": bool(self._device),
                "device": self._device,
                "label": self._label,
                "error": self._error if not self._device else None,
                "listening": self._active,
                "stream_url": "/stream/audio",
            }

    def probe(self, force: bool = False) -> bool:
        with self._lock:
            if self._probed and not force and self._device:
                return True
            if self._probed and not force and not self._device:
                return False
            self._probed = True
            self._device, self._label, self._error = self._detect_device()
            return bool(self._device)

    def _detect_device(self) -> tuple[Optional[str], Optional[str], Optional[str]]:
        override = (os.environ.get("BABYBOX_MIC_DEVICE") or "").strip()
        if override:
            return override, override, None

        arecord = _which("arecord")
        if not arecord:
            return None, None, "arecord не найден (установите alsa-utils)"

        try:
            result = _run([arecord, "-l"], timeout=5)
        except Exception as exc:
            return None, None, f"Не удалось опросить микрофон: {exc}"

        text = (result.stdout or "") + "\n" + (result.stderr or "")
        cards = re.findall(
            r"card\s+(\d+):\s*(\S+)\s*\[([^\]]+)\],\s*device\s+(\d+):\s*([^\n]+)",
            text,
            flags=re.IGNORECASE,
        )
        if not cards:
            return None, None, "Микрофон не найден (подключите USB-микрофон)"

        preferred: Optional[tuple[str, str]] = None
        for card, short, nice, device, detail in cards:
            label = f"{nice.strip()} · {detail.strip()}"
            entry = (f"plughw:{card},{device}", label)
            blob = f"{short} {nice} {detail}".lower()
            if "usb" in blob:
                preferred = entry
                break
            if preferred is None:
                preferred = entry

        assert preferred is not None
        return preferred[0], preferred[1], None

    def _kill(self, proc: Optional[subprocess.Popen]) -> None:
        if proc is None:
            return
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def audio_generator(self) -> Generator[bytes, None, None]:
        """Yield MP3 bytes; stops capture when the HTTP client disconnects."""
        if not self.probe():
            return

        ffmpeg = _which("ffmpeg")
        if not ffmpeg:
            with self._lock:
                self._error = "ffmpeg не найден"
            return

        device = self._device
        assert device
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "alsa",
            "-thread_queue_size",
            "512",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-i",
            device,
            "-c:a",
            "libmp3lame",
            "-b:a",
            "64k",
            "-f",
            "mp3",
            "pipe:1",
        ]

        with self._lock:
            if self._active:
                self._error = "Микрофон уже слушает другой клиент"
                return
            self._active = True
            self._error = None

        proc: Optional[subprocess.Popen] = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_session_env(),
                bufsize=0,
            )
            log.info("Mic stream started on %s", device)
            assert proc.stdout is not None
            while True:
                chunk = proc.stdout.read(2048)
                if not chunk:
                    break
                yield chunk
        except GeneratorExit:
            # Client disconnected (mute / reload / close).
            raise
        except Exception as exc:
            log.warning("Mic stream error: %s", exc)
            with self._lock:
                self._error = str(exc)[:200]
        finally:
            err = b""
            try:
                if proc and proc.stderr:
                    err = proc.stderr.read() or b""
            except Exception:
                pass
            self._kill(proc)
            message = err.decode("utf-8", errors="replace").strip()
            with self._lock:
                self._active = False
                if message and not self._device:
                    self._error = message.splitlines()[-1][:200]
                elif message and "error" in message.lower():
                    self._error = message.splitlines()[-1][:200]
            log.info("Mic stream stopped")


mic_stream = MicStream()
