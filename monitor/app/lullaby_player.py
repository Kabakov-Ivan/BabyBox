"""Play lullaby WAV files on the Raspberry Pi audio jack (ALSA aplay).

Browser only sends /api/control; sound comes from the Pi Mini Jack speakers.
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
# Prefer headphone jack on classic Pi ALSA setups (0=auto, 1=headphones, 2=hdmi).
FORCE_HEADPHONES = os.environ.get("BABYBOX_FORCE_HEADPHONES", "1") != "0"
SAFE_NAME = re.compile(r"^[a-zA-Z0-9_-]+\.wav$")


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
        self._routed = False

    def status(self) -> dict:
        with self._lock:
            return {
                "lullaby": self._playing,
                "lullaby_file": self._file,
                "lullaby_error": self._error,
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

    def _ensure_headphones(self) -> None:
        if self._routed or not FORCE_HEADPHONES:
            return
        # Best-effort; ignore if amixer/card layout differs.
        try:
            subprocess.run(
                ["amixer", "cset", "numid=3", "1"],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
        except Exception:
            pass
        self._routed = True

    def _player_cmd(self, path: Path) -> list[str]:
        if shutil.which("aplay"):
            return ["aplay", "-q", str(path)]
        if shutil.which("ffplay"):
            return [
                "ffplay",
                "-nodisp",
                "-autoexit",
                "-loglevel",
                "quiet",
                str(path),
            ]
        raise FileNotFoundError("Нет aplay/ffplay (sudo apt install alsa-utils)")

    def set(self, enabled: bool, filename: Optional[str] = None) -> bool:
        if enabled:
            return self.start(filename)
        return self.stop()

    def start(self, filename: Optional[str] = None) -> bool:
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

        self._thread = threading.Thread(
            target=self._loop,
            args=(path,),
            name="lullaby-player",
            daemon=True,
        )
        self._thread.start()
        log.info("Lullaby started on Pi: %s", path.name)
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

    def _loop(self, path: Path) -> None:
        self._ensure_headphones()
        try:
            cmd = self._player_cmd(path)
        except Exception as exc:
            with self._lock:
                self._error = str(exc)
                self._playing = False
            log.warning("Lullaby player missing: %s", exc)
            return

        while not self._stop.is_set():
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                with self._lock:
                    self._proc = proc
                    self._playing = True
                    self._error = None
                while proc.poll() is None:
                    if self._stop.wait(0.2):
                        break
                if self._stop.is_set():
                    if proc.poll() is None:
                        try:
                            proc.terminate()
                            proc.wait(timeout=1.0)
                        except Exception:
                            try:
                                proc.kill()
                            except Exception:
                                pass
                    break
                # Track finished — loop until user turns off.
                time.sleep(0.15)
            except Exception as exc:
                with self._lock:
                    self._error = str(exc)
                    self._playing = False
                log.warning("Lullaby play error: %s", exc)
                break

        with self._lock:
            self._playing = False
            self._proc = None


lullaby = LullabyPlayer()
