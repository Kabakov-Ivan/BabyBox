"""Play lullaby WAV on the Raspberry Pi (Mini Jack / speakers).

CLI `pw-play` works in a user session; babybox-web is a systemd service, so we
must inject XDG_RUNTIME_DIR + DBUS for PipeWire and never attach PIPE to a
long-running player (stderr buffer deadlock = process alive, no sound).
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
SAFE_NAME = re.compile(r"^[a-zA-Z0-9_-]+\.(wav|mp3)$")
PLAY_LOG = Path(os.environ.get("BABYBOX_LULLABY_LOG", "/tmp/babybox-lullaby-play.log"))


def _uid() -> int:
    return os.getuid()


def _runtime_dir() -> str:
    configured = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if configured and os.path.isdir(configured):
        return configured
    path = f"/run/user/{_uid()}"
    return path


def _session_env() -> dict[str, str]:
    env = os.environ.copy()
    runtime = _runtime_dir()
    env["XDG_RUNTIME_DIR"] = runtime
    env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={runtime}/bus"
    pulse = f"{runtime}/pulse/native"
    if os.path.exists(pulse):
        env["PULSE_SERVER"] = f"unix:{pulse}"
    # Ensure common bins exist even with a minimal systemd PATH.
    path = env.get("PATH", "")
    extras = "/usr/local/bin:/usr/bin:/bin"
    env["PATH"] = f"{extras}:{path}" if path else extras
    return env


def _which(name: str) -> Optional[str]:
    env = _session_env()
    found = shutil.which(name, path=env.get("PATH"))
    if found:
        return found
    for prefix in ("/usr/bin", "/usr/local/bin", "/bin"):
        candidate = Path(prefix) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _run(cmd: list[str], timeout: float = 4.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=_session_env(),
    )


def _boost_volume() -> None:
    _run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"])
    _run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "1.0"])
    _run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"])
    _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "100%"])
    for control in ("Master", "PCM", "Headphone", "Speaker", "Digital", "Playback"):
        _run(["amixer", "-q", "set", control, "100%", "unmute"])
    if os.environ.get("BABYBOX_FORCE_HEADPHONES", "0") != "0":
        _run(["amixer", "cset", "numid=3", "1"])


def _session_diag() -> dict:
    runtime = _runtime_dir()
    return {
        "runtime_dir": runtime,
        "runtime_dir_exists": os.path.isdir(runtime),
        "pipewire_socket": os.path.exists(f"{runtime}/pipewire-0"),
        "pulse_socket": os.path.exists(f"{runtime}/pulse/native"),
        "bus_socket": os.path.exists(f"{runtime}/bus"),
        "pw_play": _which("pw-play"),
        "paplay": _which("paplay"),
        "aplay": _which("aplay"),
    }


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
            payload = {
                "lullaby": self._playing,
                "lullaby_file": self._file,
                "lullaby_error": self._error,
                "lullaby_backend": self._backend,
            }
        payload["lullaby_diag"] = _session_diag()
        return payload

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
        if not self.sounds_dir.is_dir():
            return None
        files = sorted(
            {
                path.name
                for pattern in ("*.wav", "*.mp3")
                for path in self.sounds_dir.glob(pattern)
                if path.is_file()
            }
        )
        return files[0] if files else None

    def _resolve_path(self, filename: Optional[str] = None) -> Path:
        name = filename if isinstance(filename, str) and SAFE_NAME.fullmatch(filename) else None
        if not name:
            name = self._default_filename()
        if not name:
            raise FileNotFoundError("Нет файлов колыбельной в папке sounds")
        path = self.sounds_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"Файл не найден: {name}")
        return path

    def _candidate_cmds(self, path: Path) -> list[tuple[str, list[str]]]:
        file_s = str(path.resolve())
        is_mp3 = path.suffix.lower() == ".mp3"
        out: list[tuple[str, list[str]]] = []
        pw_play = _which("pw-play")
        if pw_play:
            out.append(("pw-play", [pw_play, file_s]))
        paplay = _which("paplay")
        if paplay:
            out.append(("paplay", [paplay, file_s]))
        ffplay = _which("ffplay")
        if ffplay:
            out.append(
                (
                    "ffplay",
                    [ffplay, "-nodisp", "-autoexit", "-loglevel", "error", "-i", file_s],
                )
            )
        # aplay is WAV/PCM only — skip for mp3.
        aplay = _which("aplay")
        if aplay and not is_mp3:
            out.append(("aplay-pipewire", [aplay, "-q", "-D", "pipewire", file_s]))
            out.append(("aplay-default", [aplay, "-q", "-D", "default", file_s]))
            out.append(("aplay-plughw", [aplay, "-q", "-D", "plughw:0,0", file_s]))
        return out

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

        diag = _session_diag()
        log.info("Lullaby diag before start: %s", diag)
        if not diag["runtime_dir_exists"]:
            with self._lock:
                self._error = (
                    f"Нет {diag['runtime_dir']} — войди в сессию на Pi или: "
                    "loginctl enable-linger $USER"
                )
                self._playing = False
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
        return True

    def _spawn(self, cmd: list[str]) -> subprocess.Popen:
        PLAY_LOG.parent.mkdir(parents=True, exist_ok=True)
        log_fh = PLAY_LOG.open("ab", buffering=0)
        log_fh.write(f"\n--- {time.strftime('%F %T')} cmd={' '.join(cmd)}\n".encode())
        # DEVNULL-like via log file: no PIPE deadlock, errors still visible on disk.
        return subprocess.Popen(
            cmd,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            env=_session_env(),
            close_fds=True,
        )

    def _try_backends(self, path: Path) -> tuple[bool, str, Optional[str]]:
        candidates = self._candidate_cmds(path)
        if not candidates:
            return False, "none", "Нет pw-play/paplay/aplay в PATH сервиса"

        last_err: Optional[str] = None
        for name, cmd in candidates:
            if self._stop.is_set():
                return False, name, "stopped"
            log.info("Lullaby trying %s", " ".join(cmd))
            try:
                proc = self._spawn(cmd)
            except Exception as exc:
                last_err = f"{name}: start error: {exc}"
                continue

            with self._lock:
                self._proc = proc
                self._backend = name
                self._playing = True

            # Fail-fast window.
            deadline = time.time() + 0.5
            while time.time() < deadline and proc.poll() is None:
                if self._stop.wait(0.05):
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    return False, name, "stopped"

            if proc.poll() is not None:
                rc = proc.returncode
                try:
                    tail = PLAY_LOG.read_text(encoding="utf-8", errors="replace")[-500:]
                except Exception:
                    tail = ""
                last_err = f"{name} exit {rc}. log: {tail.strip() or 'empty'}"
                log.warning("Lullaby backend failed: %s", last_err)
                continue

            # Still running → treat as success; wait until end or stop.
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
            if rc == 0:
                return True, name, None
            last_err = f"{name} ended with {rc}"
            log.warning("Lullaby backend ended badly: %s", last_err)

        return False, self._backend or "none", last_err or "all backends failed"

    def _loop(self, path: Path) -> None:
        try:
            _boost_volume()
        except Exception as exc:
            log.warning("Volume boost failed: %s", exc)

        while not self._stop.is_set():
            ok, backend, err = self._try_backends(path)
            with self._lock:
                self._backend = backend
                self._proc = None
                if err and err != "stopped" and not self._stop.is_set():
                    self._error = err
                    self._playing = False
            if self._stop.is_set() or not ok:
                break
            with self._lock:
                self._error = None
            time.sleep(0.05)

        with self._lock:
            self._playing = False
            self._proc = None


lullaby = LullabyPlayer()
