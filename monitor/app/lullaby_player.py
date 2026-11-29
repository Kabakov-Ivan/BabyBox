"""Play lullaby WAV files on the Raspberry Pi speakers / Mini Jack.

Runs from babybox-web (systemd). Desktop music uses PipeWire/Pulse, so we must
set XDG_RUNTIME_DIR and prefer pw-play/paplay; aplay alone often has no sound
under the service.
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

SOUNDS_DIR = Path(
    os.environ.get(
        "BABYBOX_SOUNDS_DIR",
        str(Path(__file__).resolve().parent.parent / "sounds"),
    )
)
SAFE_NAME = re.compile(r"^[a-zA-Z0-9_-]+\.wav$")


def _ensure_runtime_dir() -> None:
    """systemd services often lack the session bus PipeWire/Pulse need."""
    if os.environ.get("XDG_RUNTIME_DIR"):
        return
    path = f"/run/user/{os.getuid()}"
    if os.path.isdir(path):
        os.environ["XDG_RUNTIME_DIR"] = path


def _run_quiet(cmd: list[str], timeout: float = 3.0) -> None:
    try:
        subprocess.run(
            cmd,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            env=os.environ.copy(),
        )
    except Exception:
        pass


def _boost_volume() -> None:
    """Push output to maximum — user asked for max volume on the Pi."""
    # PipeWire
    _run_quiet(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"])
    _run_quiet(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "1.0"])
    # PulseAudio / pipewire-pulse
    _run_quiet(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"])
    _run_quiet(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "100%"])
    # ALSA mixers (names differ by card)
    for control in ("Master", "PCM", "Headphone", "Speaker", "Digital", "Playback"):
        _run_quiet(["amixer", "-q", "set", control, "100%", "unmute"])
        _run_quiet(["amixer", "-q", "sset", control, "100%", "unmute"])
    # Legacy Pi jack route (headphones = Mini Jack). Ignore if unsupported.
    if os.environ.get("BABYBOX_FORCE_HEADPHONES", "0") != "0":
        _run_quiet(["amixer", "cset", "numid=3", "1"])


class LullabyPlayer:
    def __init__(self, sounds_dir: Path | None = None) -> None:
        self.sounds_dir = Path(sounds_dir or SOUNDS_DIR)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen] = None
        self._playing = False
        self._file: Optional[str] = None
        self._error: Optional[str] = None
        self._backend: Optional[str] = None

    def status(self) -> dict:
        with self._lock:
            return {
                "lullaby": self._playing,
                "lullaby_file": self._file,
                "lullaby_error": self._error,
                "lullaby_backend": self._backend,
            }

    def is_playing(self) -> bool:
        with self._lock:
            return self._playing

    def _default_filename(self) -> Optional[str]:
        try:
            import settings_store

            row = settings_store.load_sound_default() or {}
            name = row.get("file")
            if isinstance(name, str) and SAFE_NAME.fullmatch(name):
                path = self.sounds_dir / name
                if path.is_file():
                    return name
        except Exception:
            pass
        wavs = sorted(self.sounds_dir.glob("*.wav")) if self.sounds_dir.is_dir() else []
        return wavs[0].name if wavs else None

    def _resolve_path(self, filename: Optional[str] = None) -> Path:
        name = filename if isinstance(filename, str) and SAFE_NAME.fullmatch(filename) else None
        if not name:
            name = self._default_filename()
        if not name:
            raise FileNotFoundError("Нет wav-файлов колыбельной в папке sounds")
        path = self.sounds_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"Файл не найден: {name}")
        return path

    def _candidate_cmds(self, path: Path) -> list[tuple[str, list[str]]]:
        """Ordered backends: same stack the desktop music player uses first."""
        file_s = str(path)
        out: list[tuple[str, list[str]]] = []
        if shutil.which("pw-play"):
            out.append(("pw-play", ["pw-play", file_s]))
        if shutil.which("paplay"):
            out.append(("paplay", ["paplay", file_s]))
        if shutil.which("ffplay"):
            out.append(
                (
                    "ffplay",
                    ["ffplay", "-nodisp", "-autoexit", "-loglevel", "error", "-i", file_s],
                )
            )
        if shutil.which("aplay"):
            # default → plughw (resample) → hw
            out.append(("aplay-default", ["aplay", "-q", "-D", "default", file_s]))
            out.append(("aplay-plughw", ["aplay", "-q", "-D", "plughw:0,0", file_s]))
            out.append(("aplay", ["aplay", "-q", file_s]))
        return out

    def _pick_backend(self, path: Path) -> tuple[str, list[str]]:
        candidates = self._candidate_cmds(path)
        if not candidates:
            raise FileNotFoundError(
                "Нет плеера (pw-play/paplay/aplay). sudo apt install pipewire-pulse alsa-utils"
            )
        # Prefer first available; probe briefly only if previous play failed.
        return candidates[0]

    def set(self, enabled: bool, filename: Optional[str] = None) -> bool:
        if enabled:
            return self.start(filename)
        return self.stop()

    def start(self, filename: Optional[str] = None) -> bool:
        _ensure_runtime_dir()
        try:
            path = self._resolve_path(filename)
        except Exception as exc:
            with self._lock:
                self._error = str(exc)
                self._playing = False
                self._file = None
            log.warning("Lullaby start failed: %s", exc)
            return False

        self.stop()
        self._stop.clear()
        with self._lock:
            self._file = path.name
            self._error = None
            self._playing = True
            self._backend = None

        self._thread = threading.Thread(
            target=self._loop,
            args=(path,),
            name="lullaby-player",
            daemon=True,
        )
        self._thread.start()
        log.info("Lullaby start requested: %s (XDG_RUNTIME_DIR=%s)", path.name, os.environ.get("XDG_RUNTIME_DIR"))
        return True

    def stop(self) -> bool:
        self._stop.set()
        proc = None
        with self._lock:
            proc = self._proc
            self._proc = None
            self._playing = False
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._thread = None
        log.info("Lullaby stopped")
        return True

    def _spawn(self, cmd: list[str]) -> subprocess.Popen:
        env = os.environ.copy()
        _ensure_runtime_dir()
        if "XDG_RUNTIME_DIR" in env:
            pulse = Path(env["XDG_RUNTIME_DIR"]) / "pulse" / "native"
            if pulse.exists():
                env.setdefault("PULSE_SERVER", f"unix:{pulse}")
        return subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )

    def _try_play_once(self, path: Path) -> tuple[bool, str, Optional[str]]:
        """Try backends until one starts and stays alive briefly or finishes ok."""
        last_err = None
        for name, cmd in self._candidate_cmds(path):
            if self._stop.is_set():
                return False, name, "stopped"
            log.info("Lullaby trying backend %s: %s", name, " ".join(cmd))
            try:
                proc = self._spawn(cmd)
            except Exception as exc:
                last_err = f"{name}: {exc}"
                continue

            with self._lock:
                self._proc = proc
                self._backend = name

            # Give it a moment to fail fast (device busy / no pipewire).
            time.sleep(0.35)
            if self._stop.is_set():
                if proc.poll() is None:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                return False, name, "stopped"

            if proc.poll() is None:
                # Still running — good, wait until end or stop.
                while proc.poll() is None:
                    if self._stop.wait(0.2):
                        try:
                            proc.terminate()
                            proc.wait(timeout=1.0)
                        except Exception:
                            try:
                                proc.kill()
                            except Exception:
                                pass
                        return False, name, "stopped"
                rc = proc.returncode or 0
                err = ""
                try:
                    err = (proc.stderr.read() or b"").decode("utf-8", "replace").strip()
                except Exception:
                    pass
                if rc == 0:
                    return True, name, None
                last_err = f"{name} exit {rc}: {err or 'no stderr'}"
                log.warning("Lullaby backend failed: %s", last_err)
                continue

            # Exited immediately — capture error, try next backend.
            rc = proc.returncode or 0
            err = ""
            try:
                err = (proc.stderr.read() or b"").decode("utf-8", "replace").strip()
            except Exception:
                pass
            last_err = f"{name} exit {rc}: {err or 'silent fail'}"
            log.warning("Lullaby backend failed fast: %s", last_err)

        return False, self._backend or "none", last_err or "all backends failed"

    def _loop(self, path: Path) -> None:
        _ensure_runtime_dir()
        _boost_volume()

        while not self._stop.is_set():
            with self._lock:
                self._playing = True
            ok, backend, err = self._try_play_once(path)
            with self._lock:
                self._backend = backend
                self._proc = None
                if err and not self._stop.is_set():
                    self._error = err
            if self._stop.is_set():
                break
            if not ok:
                # Don't spin CPU if nothing can play.
                log.error("Lullaby cannot play: %s", err)
                break
            # Track finished cleanly — loop until user turns off.
            with self._lock:
                self._error = None
            time.sleep(0.1)

        with self._lock:
            self._playing = False
            self._proc = None


lullaby = LullabyPlayer()
