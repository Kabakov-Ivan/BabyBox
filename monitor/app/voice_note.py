"""One-shot voice notes from the web panel → Pi speakers + OLED mic icon."""

from __future__ import annotations

import logging
import os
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


def _boost_volume() -> None:
    env = _session_env()
    for cmd in (
        ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"],
        ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "1.0"],
        ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"],
        ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "100%"],
    ):
        try:
            subprocess.run(cmd, check=False, capture_output=True, timeout=2, env=env)
        except Exception:
            pass


class VoiceNotePlayer:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._playing = False
        self._error: Optional[str] = None
        self._file: Optional[str] = None

    def status(self) -> dict:
        with self._lock:
            return {
                "voice_playing": self._playing,
                "voice_file": self._file,
                "voice_error": self._error,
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
        return path

    def play_file(self, path: Path) -> bool:
        if not path.is_file() or path.stat().st_size < 32:
            with self._lock:
                self._error = "Пустой голосовой файл"
            return False
        self.stop()
        # Free the speakers from other players.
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

        self._thread = threading.Thread(
            target=self._play_once,
            args=(path,),
            name="voice-note",
            daemon=True,
        )
        self._thread.start()
        return True

    def _set_oled(self, enabled: bool) -> None:
        try:
            import oled_status

            oled_status.set_voice(bool(enabled))
            if enabled:
                oled_status.set_lullaby(False)
                oled_status.set_alarm(False)
        except Exception:
            pass

    def _cmds(self, path: Path) -> list[tuple[str, list[str]]]:
        file_s = str(path.resolve())
        out: list[tuple[str, list[str]]] = []
        for name in ("pw-play", "paplay"):
            bin_path = _which(name)
            if bin_path:
                out.append((name, [bin_path, file_s]))
        ffplay = _which("ffplay")
        if ffplay:
            out.append(
                (
                    "ffplay",
                    [ffplay, "-nodisp", "-autoexit", "-loglevel", "error", "-i", file_s],
                )
            )
        # Convert exotic containers via ffmpeg → wav, then aplay/pw-play.
        ffmpeg = _which("ffmpeg")
        if ffmpeg and path.suffix.lower() in {".webm", ".ogg", ".m4a", ".mp4", ".opus"}:
            wav = path.with_suffix(".wav")
            out.append(
                (
                    "ffmpeg+pw-play",
                    [ffmpeg, "-y", "-i", file_s, "-ac", "1", "-ar", "44100", str(wav)],
                )
            )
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
        last_err = None
        converted: Optional[Path] = None

        try:
            for name, cmd in self._cmds(path):
                if name.startswith("ffmpeg+"):
                    # First convert, then play wav with pw-play/paplay/aplay.
                    try:
                        proc = self._spawn(cmd)
                        rc = proc.wait(timeout=30)
                    except Exception as exc:
                        last_err = f"{name}: {exc}"
                        continue
                    wav = path.with_suffix(".wav")
                    if rc != 0 or not wav.is_file():
                        last_err = f"{name} convert failed rc={rc}"
                        continue
                    converted = wav
                    play_bin = _which("pw-play") or _which("paplay") or _which("aplay")
                    if not play_bin:
                        last_err = "нет плеера после ffmpeg"
                        continue
                    play_cmd = [play_bin, str(wav)]
                    if Path(play_bin).name == "aplay":
                        play_cmd = [play_bin, "-q", str(wav)]
                    name = f"{name.split('+')[0]}+play"
                    cmd = play_cmd

                log.info("Voice trying %s", " ".join(cmd))
                try:
                    proc = self._spawn(cmd)
                except Exception as exc:
                    last_err = f"{name}: {exc}"
                    continue
                with self._lock:
                    self._proc = proc
                    self._playing = True
                time.sleep(0.35)
                if proc.poll() is not None:
                    last_err = f"{name} exit {proc.returncode}"
                    continue
                while proc.poll() is None:
                    time.sleep(0.2)
                if (proc.returncode or 0) == 0:
                    ok = True
                    break
                last_err = f"{name} ended {proc.returncode}"
        finally:
            with self._lock:
                self._playing = False
                self._proc = None
                if not ok:
                    self._error = last_err or "Не удалось воспроизвести голосовое"
            self._set_oled(False)
            for victim in {path, converted}:
                if victim and victim.exists():
                    try:
                        victim.unlink()
                    except OSError:
                        pass
            if ok:
                log.info("Voice note finished")
            else:
                log.warning("Voice note failed: %s", last_err)


voice_note = VoiceNotePlayer()
