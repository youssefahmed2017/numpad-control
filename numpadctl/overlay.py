"""The key map overlay's process: starting it, restarting it when the look changes or it dies, and stopping it.

What the overlay shows is decided in daemon.py; how it looks is numpadctl_ui/hud.py.
"""

import json
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import actions, config
from .platform import IS_WINDOWS, paths

log = logging.getLogger("numpadctl")

QUICK_FAILURE = 5   # an overlay process that dies within this many seconds counts as failing at once


def pid_file():
    return paths.state_dir() / "hud.pid"


def error_file():
    return paths.state_dir() / "hud.err"


def error_tail(lines=8):
    """The last lines the overlay process printed to stderr before it died (empty when there are none)."""
    try:
        return " | ".join(error_file().read_text(errors="replace").strip().splitlines()[-lines:])
    except OSError:
        return ""


def kill_stale():
    """End a key map overlay left behind by an earlier service (it was killed or crashed): only ever one."""
    try:
        pid = int(pid_file().read_text().strip())
        if pid != os.getpid() and "numpadctl_ui.hud" in Path(f"/proc/{pid}/cmdline").read_text().replace("\0", " "):
            os.kill(pid, signal.SIGTERM)  # (a pid that is not our overlay any more is left alone)
    except (OSError, ValueError):
        pass
    pid_file().unlink(missing_ok=True)


def display_ready(env=None):
    """Linux: is there a display the overlay can open on? At login the service can start before the desktop has put
    WAYLAND_DISPLAY / DISPLAY into the session, and Qt then aborts (a core dump) every time it is started."""
    if IS_WINDOWS:
        return True
    env = os.environ if env is None else env
    wayland, x11 = env.get("WAYLAND_DISPLAY"), env.get("DISPLAY")
    if wayland:
        runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        if os.path.exists(wayland if os.path.isabs(wayland) else os.path.join(runtime, wayland)):
            return True
    if x11 and x11.startswith(":"):
        return os.path.exists(f"/tmp/.X11-unix/X{x11[1:].split('.')[0]}")
    return False


def spawn():
    """Start the key map overlay as its own process: on Linux it runs through XWayland (an unmanaged window that
    floats above everything and never takes focus, which Wayland doesn't allow ordinary windows to do)."""
    actions.refresh_session_env()
    env = dict(os.environ)
    if not IS_WINDOWS and env.get("DISPLAY") and env.get("WAYLAND_DISPLAY"):
        env["QT_QPA_PLATFORM"] = "xcb"
    # `-m numpadctl_ui.hud` finds the package through the working directory, which is wherever the service was
    # started from (Windows startup, a scheduled task...): put the folder holding the package on the path instead.
    root = str(Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join([root] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    kwargs = {"creationflags": 0x08000008} if IS_WINDOWS else {"start_new_session": True}  # no console window, own group
    if not IS_WINDOWS:
        kill_stale()
    try:
        error_file().parent.mkdir(parents=True, exist_ok=True)
        errors = open(error_file(), "w", encoding="utf-8")  # its traceback, when it dies at once (no console on Windows)
    except OSError:
        errors = subprocess.DEVNULL
    try:
        process = subprocess.Popen([sys.executable, "-m", "numpadctl_ui.hud"], env=env, cwd=root, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=errors, **kwargs)
    finally:
        if errors is not subprocess.DEVNULL:
            errors.close()
    try:
        pid_file().parent.mkdir(parents=True, exist_ok=True)
        pid_file().write_text(str(process.pid))
    except OSError:
        pass
    return process


class OverlayProcess:
    def __init__(self):
        self.proc = None
        self.look = None        # the look it was started with (it restarts when that changes)
        self.started = 0.0
        self.failures = 0
        self.retry_at = 0.0

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
        self.proc = None
        pid_file().unlink(missing_ok=True)

    def ensure(self, cfg, wanted):
        """Start, restart or stop the overlay so it runs exactly while it is wanted, in the look the settings ask for,
        and back off when it keeps dying."""
        look = (cfg.get("appearance"), cfg.get("accent"), cfg.get("contrast"),
                json.dumps(config.look_settings(cfg), sort_keys=True))   # Settings → Appearance too
        alive = self.proc is not None and self.proc.poll() is None
        now = time.monotonic()
        if self.proc is not None and not alive:  # it ended by itself
            quick = now - self.started < QUICK_FAILURE
            self.failures = self.failures + 1 if quick else 0
            if quick:
                self.retry_at = now + min(60, 5 * self.failures)
                printed = error_tail()
                log.warning("the key map overlay stopped at once (%s time(s), exit code %s); trying again in %d s%s",
                            self.failures, self.proc.returncode, self.retry_at - now,
                            f"; it printed: {printed}" if printed else "")
            self.proc = None
        if alive and (not wanted or look != self.look):
            self.stop()
            alive = False
        if not alive and wanted and now >= self.retry_at:
            actions.refresh_session_env()
            if not display_ready():       # the desktop isn't up yet: wait quietly, don't start (and crash) the overlay
                return
            try:
                self.proc = spawn()
                self.look, self.started = look, now
            except OSError as e:
                log.warning("can't start the key map overlay: %s", e)
                self.retry_at = now + 30
