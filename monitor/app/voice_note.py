"""One-shot voice notes from the web panel → Pi speakers + OLED mic icon.

systemd often cannot use PipeWire ("Узел выключен" / Connection refused).
After ffmpeg→wav we play via ALSA hardware (aplay plughw), which works for
Mini Jack without a desktop PipeWire session.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

VOICE_DIR = Path(os.environ.get("BABYBOX_VOICE_DIR", "/tmp/babybox-voice"))
PLAY_LOG = Path("/tmp/babybox-voice-play.log")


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
        candidate = Path(prefix) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _run(cmd: list[str], timeout: float = 60.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=_session_env(),
    )


def _boost_volume() -> None:
    # Best-effort; ALSA amixer matters more when PipeWire is down for systemd.
    for cmd in (
        ["amixer", "-q", "set", "Master", "100%", "unmute"],
        ["amixer", "-q", "set", "PCM", "100%", "unmute"],
        ["amixer", "-q", "set", "Headphone", "100%", "unmute"],
        ["amixer", "-q", "set", "Speaker", "100%", "unmute"],
        ["amixer", "cset", "numid=3", "1"],  # legacy Pi jack = headphones
        ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"],
        ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "1.0"],
        ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"],
        ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "100%"],
    ):
        try:
            _run(cmd, timeout=2)
        except Exception:
            pass


def _alsa_devices() -> list[str]:
    """Prefer real hardware devices — 'default' often points at dead PipeWire."""
    devices: list[str] = []
    forced = os.environ.get("BABYBOX_ALSA_DEVICE", "").strip()
    if forced:
        devices.append(forced)

    aplay = _which("aplay")
    if aplay:
        try:
            listed = _run([aplay, "-l"], timeout=3)
            for match in re.finditer(
                r"card\s+(\d+):.*?device\s+(\d+):",
                listed.stdout or "",
                re.IGNORECASE,
            ):
                card, dev = match.group(1), match.group(2)
                devices.append(f"plughw:{card},{dev}")
                devices.append(f"hw:{card},{dev}")
        except Exception:
            pass

    for name in (
        "plughw:0,0",
        "hw:0,0",
        "plughw:1,0",
        "hw:1,0",
        "sysdefault",
        "default",
    ):
        if name not in devices:
            devices.append(name)
    # de-dupe keep order
    seen: set[str] = set()
    ordered: list[str] = []
    for item in devices:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


class VoiceNotePlayer:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._playing = False
        self._started = False
        self._error: Optional[str] = None
        self._file: Optional[str] = None
        self._backend: Optional[str] = None

    def status(self) -> dict:
        with self._lock:
            return {
                "voice_playing": self._playing,
                "voice_started": self._started,
                "voice_file": self._file,
                "voice_error": self._error,
                "voice_backend": self._backend,
            }

    def is_playing(self) -> bool:
        with self._lock:
            return self._playing

    def stop(self) -> None:
        proc = None
        with self._lock:
            proc = self._proc
            self._proc = None
            self._playing = False
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        self._set_oled(False)

    def save_upload(self, data: bytes, filename: str) -> Path:
        VOICE_DIR.mkdir(parents=True, exist_ok=True)
        suffix = Path(filename).suffix.lower() or ".webm"
        if suffix not in {".webm", ".ogg", ".mp3", ".wav", ".m4a", ".mp4", ".opus"}:
            suffix = ".webm"
        stamp = int(time.time() * 1000)
        path = VOICE_DIR / f"voice-{stamp}{suffix}"
        path.write_bytes(data)
        log.info("Voice saved %s (%s bytes)", path, len(data))
        return path

    def play_file(self, path: Path) -> bool:
        if not path.is_file() or path.stat().st_size < 32:
            with self._lock:
                self._error = "Пустой голосовой файл"
                self._started = False
            return False
        self.stop()
        try:
            from lullaby_player import lullaby

            lullaby.stop()
        except Exception:
            pass
        try:
            from alarm_clock import alarm_clock as ac

            if ac.status().get("alarm_ringing"):
                ac.dismiss()
        except Exception:
            pass

        with self._lock:
            self._file = path.name
            self._error = None
            self._playing = True
            self._started = False
            self._backend = None

        self._thread = threading.Thread(
            target=self._play_once,
            args=(path,),
            name="voice-note",
            daemon=True,
        )
        self._thread.start()
        return True

    def wait_until_started(self, timeout: float = 4.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                if self._started and self._playing:
                    return True
                if self._error and not self._playing and not self._started:
                    return False
            time.sleep(0.05)
        with self._lock:
            return bool(self._started and self._playing)

    def _set_oled(self, enabled: bool) -> None:
        try:
            import oled_status

            oled_status.set_voice(bool(enabled))
            if enabled:
                oled_status.set_lullaby(False)
                oled_status.set_alarm(False)
        except Exception:
            pass

    def _to_wav(self, path: Path) -> Path:
        if path.suffix.lower() == ".wav":
            return path
        ffmpeg = _which("ffmpeg")
        if not ffmpeg:
            raise FileNotFoundError("ffmpeg не найден (sudo apt install ffmpeg)")
        wav = path.with_suffix(".wav")
        result = _run(
            [
                ffmpeg,
                "-y",
                "-i",
                str(path),
                "-ac",
                "1",
                "-ar",
                "44100",
                "-sample_fmt",
                "s16",
                "-f",
                "wav",
                str(wav),
            ],
            timeout=45,
        )
        if result.returncode != 0 or not wav.is_file() or wav.stat().st_size < 44:
            raise RuntimeError(
                (result.stderr or result.stdout or "ffmpeg convert failed")[-400:]
            )
        return wav

    def _play_cmds(self, wav: Path) -> list[tuple[str, list[str]]]:
        file_s = str(wav.resolve())
        out: list[tuple[str, list[str]]] = []
        aplay = _which("aplay")
        # ALSA first — works without PipeWire session (systemd case).
        if aplay:
            for device in _alsa_devices():
                out.append((f"aplay:{device}", [aplay, "-q", "-D", device, file_s]))
        ffplay = _which("ffplay")
        if ffplay:
            for device in _alsa_devices()[:4]:
                out.append(
                    (
                        f"ffplay-alsa:{device}",
                        [
                            ffplay,
                            "-nodisp",
                            "-autoexit",
                            "-loglevel",
                            "error",
                            "-ao",
                            "alsa",
                            "-audio_device",
                            device,
                            "-i",
                            file_s,
                        ],
                    )
                )
        # PipeWire / Pulse last (works in interactive shell, often dead under systemd).
        for name in ("pw-play", "paplay"):
            bin_path = _which(name)
            if bin_path:
                out.append((name, [bin_path, file_s]))
        return out

    def _spawn(self, cmd: list[str]) -> subprocess.Popen:
        PLAY_LOG.parent.mkdir(parents=True, exist_ok=True)
        log_fh = PLAY_LOG.open("ab", buffering=0)
        log_fh.write(f"\n--- {time.strftime('%F %T')} {' '.join(cmd)}\n".encode())
        return subprocess.Popen(
            cmd,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            env=_session_env(),
            close_fds=True,
        )

    def _play_once(self, path: Path) -> None:
        _boost_volume()
        self._set_oled(True)
        ok = False
        last_err: Optional[str] = None
        wav: Optional[Path] = None
        converted = False

        try:
            try:
                wav = self._to_wav(path)
                converted = wav != path
                log.info("Voice wav ready: %s (%s bytes)", wav, wav.stat().st_size)
            except Exception as exc:
                last_err = f"convert: {exc}"
                log.warning("Voice convert failed: %s", exc)
                with self._lock:
                    self._error = last_err
                    self._playing = False
                return

            cmds = self._play_cmds(wav)
            if not cmds:
                last_err = "Нет aplay/ffplay/pw-play"
            for name, cmd in cmds:
                log.info("Voice trying %s", " ".join(cmd))
                try:
                    proc = self._spawn(cmd)
                except Exception as exc:
                    last_err = f"{name}: {exc}"
                    continue
                with self._lock:
                    self._proc = proc
                    self._backend = name
                    self._playing = True

                time.sleep(0.35)
                if proc.poll() is not None:
                    last_err = f"{name} exit {proc.returncode}"
                    log.warning("Voice backend failed fast: %s", last_err)
                    continue

                with self._lock:
                    self._started = True
                    self._error = None

                while proc.poll() is None:
                    time.sleep(0.15)
                if (proc.returncode or 0) == 0:
                    ok = True
                    break
                last_err = f"{name} ended {proc.returncode}"
                with self._lock:
                    self._started = False
        finally:
            with self._lock:
                self._playing = False
                self._proc = None
                if not ok:
                    self._error = last_err or "Не удалось воспроизвести голосовое"
                    self._started = False
            self._set_oled(False)
            victims = {path}
            if converted and wav is not None:
                victims.add(wav)
            for victim in victims:
                if victim and victim.exists():
                    try:
                        victim.unlink()
                    except OSError:
                        pass
            if ok:
                log.info("Voice note finished (%s)", self._backend)
            else:
                log.warning("Voice note failed: %s", last_err)


voice_note = VoiceNotePlayer()
