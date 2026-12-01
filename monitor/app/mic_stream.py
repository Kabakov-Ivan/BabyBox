"""USB / ALSA microphone → live WAV HTTP stream for the web panel.

Uses arecord (raw PCM) + a WAV header so we don't depend on libmp3lame.
Capture runs only while a browser is listening (/stream/audio).
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import struct
import subprocess
import threading
import time
from typing import Generator, Optional, Tuple

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2  # S16_LE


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


def _wav_header(sample_rate: int = SAMPLE_RATE, channels: int = CHANNELS, sample_width: int = SAMPLE_WIDTH) -> bytes:
    """44-byte WAV header with "unknown/very large" data size for live streams."""
    byte_rate = sample_rate * channels * sample_width
    block_align = channels * sample_width
    data_size = 0x7FFFFFFF
    riff_size = data_size + 36
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        riff_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        sample_rate,
        byte_rate,
        block_align,
        sample_width * 8,
        b"data",
        data_size,
    )


class MicStream:
    """Exclusive ALSA→WAV capture for the camera audio panel."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._device: Optional[str] = None
        self._label: Optional[str] = None
        self._error: Optional[str] = None
        self._probed = False
        self._active = False

    @property
    def mime_type(self) -> str:
        return "audio/wav"

    def status(self) -> dict:
        self.probe()
        with self._lock:
            return {
                "available": bool(self._device),
                "device": self._device,
                "label": self._label,
                "error": self._error if not self._device else (self._error if self._error else None),
                "listening": self._active,
                "stream_url": "/stream/audio",
                "mime": self.mime_type,
                "sample_rate": SAMPLE_RATE,
            }

    def probe(self, force: bool = False) -> bool:
        with self._lock:
            if self._probed and not force:
                return bool(self._device)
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

    def open_capture(self) -> Tuple[Optional[subprocess.Popen], Optional[bytes], Optional[str]]:
        """Start arecord and wait for the first PCM chunk. Returns (proc, first, error)."""
        if not self.probe():
            return None, None, self._error or "Микрофон недоступен"

        arecord = _which("arecord")
        if not arecord:
            return None, None, "arecord не найден (установите alsa-utils)"

        device = self._device
        assert device

        with self._lock:
            if self._active:
                return None, None, "Микрофон уже слушает другой клиент"
            self._active = True
            self._error = None

        cmd = [
            arecord,
            "-D",
            device,
            "-f",
            "S16_LE",
            "-r",
            str(SAMPLE_RATE),
            "-c",
            str(CHANNELS),
            "-t",
            "raw",
            "-q",
        ]
        proc: Optional[subprocess.Popen] = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_session_env(),
                bufsize=0,
            )
            assert proc.stdout is not None
            # First chunk confirms the device actually opened.
            deadline = time.time() + 2.5
            first = b""
            while time.time() < deadline and len(first) < 2048:
                wait = max(0.05, deadline - time.time())
                # Non-blocking-ish read via short select-like poll.
                if proc.poll() is not None:
                    break
                # read available: use small blocking read with timeout via thread? 
                # arecord writes steadily; a short read is fine.
                piece = proc.stdout.read(2048)
                if not piece:
                    break
                first += piece
                if len(first) >= 2048:
                    break

            if not first:
                err = b""
                try:
                    if proc.stderr:
                        err = proc.stderr.read() or b""
                except Exception:
                    pass
                message = err.decode("utf-8", errors="replace").strip() or "Нет данных с микрофона"
                self._kill(proc)
                with self._lock:
                    self._active = False
                    self._error = message.splitlines()[-1][:200]
                return None, None, self._error

            log.info("Mic stream started on %s", device)
            return proc, first, None
        except Exception as exc:
            self._kill(proc)
            with self._lock:
                self._active = False
                self._error = str(exc)[:200]
            return None, None, self._error

    def release_capture(self, proc: Optional[subprocess.Popen]) -> None:
        err = b""
        try:
            if proc and proc.stderr:
                # Non-blocking best effort: close stdout first in _kill.
                pass
        except Exception:
            pass
        self._kill(proc)
        try:
            if proc and proc.stderr:
                err = proc.stderr.read() or b""
        except Exception:
            pass
        message = err.decode("utf-8", errors="replace").strip()
        with self._lock:
            self._active = False
            if message and ("error" in message.lower() or "fail" in message.lower()):
                self._error = message.splitlines()[-1][:200]
        log.info("Mic stream stopped")

    def audio_generator(self) -> Generator[bytes, None, None]:
        """Yield live WAV bytes; stops capture when the HTTP client disconnects."""
        proc, first, error = self.open_capture()
        if error or not proc or first is None:
            # Empty body — route should prefer open_capture error before Response.
            return

        try:
            yield _wav_header()
            yield first
            assert proc.stdout is not None
            while True:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                yield chunk
        except GeneratorExit:
            raise
        except Exception as exc:
            log.warning("Mic stream error: %s", exc)
            with self._lock:
                self._error = str(exc)[:200]
        finally:
            self.release_capture(proc)


mic_stream = MicStream()
