"""Background service: reads the numpad and fires the bound actions.

It also listens on a Unix socket so the settings window can show whether the
service is running, light up keys as they're pressed, and use "learn" mode.
"""

import asyncio
import errno
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import actions, config, games, hints, keys, logs, stickers, updater
from .platform import IS_WINDOWS, ipc, numpad_input, paths, processes

log = logging.getLogger("numpadctl")

ZERO_BURST_WINDOW = 0.06  # the "000" key sends "0" three times within a few ms
HOLD_TIME = 0.45          # held this long = "hold"
DOUBLE_TAP_TIME = 0.3     # second press within this = "double tap"
REPEAT_DELAY = 0.4        # repeating actions start after this...
REPEAT_INTERVAL = 0.08    # ...and then run this often
RAPID_DELAY = 2.0         # a Hold action with rapid-fire on starts repeating after this much more holding
TURBO_DELAY = 0.2         # a Press slot with turbo on starts repeating after this long, so a normal tap is still one press
GAME_CHECK_SECONDS = 0.5  # how often the running programs are checked for a game with anti-cheat (a snapshot takes
                          # milliseconds; the keyboard hook DLL must be out before the game loads it, so be quick)
MISSING_NOTICE = 5        # seconds the numpad must stay missing before saying so (not for a wobbly plug)
RETRY_DELAYS = (1, 2, 5, 10, 30)  # seconds before reopening a numpad whose reader keeps failing at once
QUICK_FAILURE = 5         # a reader that fails within this many seconds counts as failing at once
FLAP_WINDOW = 600         # a numpad that vanishes from USB FLAP_COUNT times within this many seconds is flapping
FLAP_COUNT = 3
SELECT_RUN_WINDOW = 1.5   # settings window in front: a second press of the same key within this many seconds runs it
UPDATE_FIRST_CHECK = 60   # seconds after starting before looking for an update (not slowing the start)
UPDATE_LOOP_SECONDS = 3600  # how often it wakes to see whether the daily check is due
HUD_CHECK_SECONDS = 2      # how often the key map overlay process is checked on (started, restarted, stopped)
HUD_QUICK_FAILURE = 5     # an overlay process that dies within this many seconds counts as failing at once
HUD_PREVIEW_SECONDS = 3   # how long the settings window's "Preview" shows the key map
HUD_PREVIEW_DELAY = 0.3   # ...after this short wait (an overlay that connects later is told by itself)
DEVICE_CHECK_SECONDS = 2  # how often extra devices (whole keyboards) are looked for or dropped
RELEASE_CHORD = {"KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_ESC"}  # held on a grabbed extra keyboard: gives it back

def hud_pid_file():
    return paths.state_dir() / "hud.pid"


def hud_error_file():
    return paths.state_dir() / "hud.err"


def hud_error_tail(lines=8):
    """The last lines the overlay process printed to stderr before it died (empty when there are none)."""
    try:
        return " | ".join(hud_error_file().read_text(errors="replace").strip().splitlines()[-lines:])
    except OSError:
        return ""


def kill_stale_hud():
    """End a key map overlay left behind by an earlier service (it was killed or crashed): only ever one."""
    try:
        pid = int(hud_pid_file().read_text().strip())
        if pid != os.getpid() and "numpadctl_ui.hud" in Path(f"/proc/{pid}/cmdline").read_text().replace("\0", " "):
            os.kill(pid, signal.SIGTERM)  # (a pid that is not our overlay any more is left alone)
    except (OSError, ValueError):
        pass
    hud_pid_file().unlink(missing_ok=True)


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


def spawn_hud():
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
        kill_stale_hud()
    try:
        hud_error_file().parent.mkdir(parents=True, exist_ok=True)
        errors = open(hud_error_file(), "w", encoding="utf-8")  # its traceback, when it dies at once (no console on Windows)
    except OSError:
        errors = subprocess.DEVNULL
    try:
        process = subprocess.Popen([sys.executable, "-m", "numpadctl_ui.hud"], env=env, cwd=root, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=errors, **kwargs)
    finally:
        if errors is not subprocess.DEVNULL:
            errors.close()
    try:
        hud_pid_file().parent.mkdir(parents=True, exist_ok=True)
        hud_pid_file().write_text(str(process.pid))
    except OSError:
        pass
    return process


# Used by the settings window and setup.sh.
detect_device = numpad_input.detect_device

active_window_class = actions.active_window_class


class Press:
    """One key between being pressed and its action being decided."""

    def __init__(self, slots):
        self.slots = slots          # {slot: binding} that apply to this press
        self.timer = None           # hold or double-tap timer
        self.repeater = None        # task re-running a repeating action
        self.done = False           # action already fired; release just cleans up
        self.waiting_double = False


def _restart_in_place():
    """Run the updated code: replace this process with a fresh service (same PID under systemd)."""
    import os
    import sys
    os.chdir(updater.ROOT)
    os.execv(sys.executable, [sys.executable, "-m", "numpadctl", "run"])


class Daemon:
    def __init__(self, run_action=None, restart=None, quit=None):
        self.cfg = config.load()
        self.mtime = config.mtime()
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.run_action = run_action or self._submit
        self.presses = {}
        self.layer_held = False
        self.hud_open = False       # "combo" overlay (config.hud_settings): opened with Layer + its key
        self.zero_events = []
        self.zero_timer = None
        self.numpad = None
        self.paused = False  # Windows tray "Pause": keys are still captured, but do nothing
        self.paused_for = None  # name of the game with anti-cheat the numpad is let go for ("full" mode)
        self.hook_off_for = None  # name of the game the keyboard hook is dropped for ("hook" mode: actions still work)
        self.missing_notified = False  # told the user the numpad is missing (so say when it's back)
        self.restart = restart or _restart_in_place  # after an update (the Windows tray brings its own)
        self.quit = quit or self.restart  # after starting the Windows Setup, which starts the new copy itself (the tray brings its own)
        self.clients = set()
        self.capturing = set()
        self.following = set()  # capturing clients that only want keys to select, not to learn new ones
        self.hud_proc = None        # the key map overlay (numpadctl_ui/hud.py), a small separate process
        self.hud_sig = None         # the look it was started with (it restarts when that changes)
        self.hud_started = 0.0
        self.hud_failures = 0
        self.hud_retry = 0.0
        self.hud_preview_until = 0.0
        self.hud_show_until = 0.0   # a preview is showing until then
        self.raw_clients = set()  # key tester windows: want every raw key event
        self.detect_future = None
        self.drops = []            # when the numpad last vanished from the USB bus (see note_drop)
        self.flap_warned = None    # when that was last explained in the log
        self.unknown_logged = set()  # keys that aren't on the pad, already explained once in the log
        self.selected_key = None     # the key the settings window just selected (a quick second press runs it)
        self.selected_at = 0.0
        self.pass_through = set()    # keys whose press ran although the window was in front: their release goes through too
        self.extra = {}         # device id -> {"spec": ..., "task": ..., "pad": ...} of the extra devices
        self.released = set()   # extra devices given back to the system with the escape chord
        self.held = {}          # device id -> keys currently down on it (for that chord)

    def reload_if_changed(self):
        mtime = config.mtime()
        if mtime != self.mtime:
            self.mtime = mtime
            self.cfg = config.load()
            log.info("config reloaded")
            self.sync_extra_keys()

    # ------------------------------------------------------------ running actions
    def fire(self, key, slot, binding):
        log.debug("key %s %s: %s starts", key, slot, binding["action"])
        self.run_action(key, binding, slot)

    def _submit(self, key, binding, slot):
        return self.pool.submit(self._run, key, binding, slot)

    def _run(self, key, binding, slot):
        """Run one action and log what came of it: the result and how long it took, and for a failure the error with a
        first clue (hints.py), so a log line says what happened and where to start."""
        started = time.monotonic()
        name = binding["action"]
        try:
            output = actions.run(self.cfg, binding, trigger=slot)
            log.info("key %s %s: %s -> ok (%d ms)", key, slot, name, (time.monotonic() - started) * 1000)
            if output and not actions.BY_ID[name].osd_icon:
                log.info("key %s output:\n%s", key, output)
        except Exception as e:
            clue = hints.first_clue(e)
            log.warning("key %s %s: %s -> FAILED (%d ms): %s%s", key, slot, name, (time.monotonic() - started) * 1000, e,
                        f"\n  clue: {clue}" if clue else "")
            actions.notify(f"Numpad key {key} failed", str(e))

    def start_repeat(self, key, press, slot, delay=None, force=False):
        """Re-run the slot's action while the key stays down.

        Repeats actions marked repeat=True, or any action when force is set
        (a Hold slot with rapid-fire on)."""
        delay = REPEAT_DELAY if delay is None else delay
        binding = press.slots[slot]
        action = actions.BY_ID.get(binding["action"])
        interval = REPEAT_INTERVAL
        turbo = actions.turbo_rate(binding) if slot == "tap" else 0
        if turbo:  # turbo: any (safe) action, at the rate you chose
            force, delay, interval = True, TURBO_DELAY, 1 / turbo
        if action is None or action.confirm or not (action.repeat or force):
            return

        async def repeat():
            await asyncio.sleep(delay)
            running = None
            while True:
                # A slow action (e.g. a macro) finishes before the next one starts.
                if running is None or running.done():
                    running = self.run_action(key, binding, slot)
                await asyncio.sleep(interval)
        press.repeater = asyncio.get_running_loop().create_task(repeat())

    # ------------------------------------------------------------ keys from the numpad
    def on_key(self, key, down):
        if key == "0":
            # Buffer 0s briefly: three in a burst is the "000" key.
            self.zero_events.append(down)
            if self.zero_timer is None:
                self.zero_timer = asyncio.get_running_loop().call_later(
                    ZERO_BURST_WINDOW, self.flush_zeros)
            return
        self.flush_zeros()
        self.key_event(key, down)

    def flush_zeros(self):
        if self.zero_timer:
            self.zero_timer.cancel()
            self.zero_timer = None
        events, self.zero_events = self.zero_events, []
        downs = events.count(True)
        if downs >= 3:
            for _ in range(downs // 3):
                self.key_event("000", True)
                self.key_event("000", False)
            downs %= 3
        elif not (downs == 2 and self.double_zero_wanted()):
            for down in events:
                self.key_event("0", down)
            return
        if downs == 2 and self.double_zero_wanted():  # a "00" key
            self.key_event(keys.DOUBLE_ZERO, True)
            self.key_event(keys.DOUBLE_ZERO, False)
            return
        for _ in range(downs):
            self.key_event("0", True)
            self.key_event("0", False)

    def sync_extra_keys(self):
        """Tell the input backend which keys were added in Learn mode, and whether Learn mode is on (Windows'
        Raw Input backend only takes over the keys it is told about; the others read everything the numpad sends)."""
        setter = getattr(self.numpad, "set_extra_keys", None)
        if setter:
            setter(keys.extra_ids(self.cfg), self.learning())

    def learning(self):
        return bool(self.capturing - self.following)

    def double_zero_wanted(self):
        """Two 0s in a burst are a "00" key only once you have added one (or are teaching the pad new keys)."""
        return self.learning() or keys.DOUBLE_ZERO in keys.extra_ids(self.cfg)

    def key_event(self, key, down):
        if down and not keys.known(key, self.cfg) and key not in self.unknown_logged:
            self.unknown_logged.add(key)
            log.info("key %s isn't on the pad yet: turn on Learn in the settings window and press it to add it", key)
        if down:
            self.broadcast({"event": "key", "key": key, "label": keys.label_for(key),
                            "unknown": not keys.known(key, self.cfg)})
        if self.detect_future and not self.detect_future.done():
            if down:
                self.detect_future.set_result(self.current_device_spec())
            return
        swallowed, why = bool(self.capturing or self.paused), None   # learn mode, the settings window in front, or paused
        if swallowed and not self.paused and not (self.capturing - self.following):
            # The settings window only wants to select (Tools > Select a key when I press it): the first press selects the key,
            # and a quick second press of the same key runs it, so a demo from this window works without any setting.
            if down:
                now = time.monotonic()
                if self.selected_key == key and now - self.selected_at <= SELECT_RUN_WINDOW:
                    self.selected_key = None
                    self.pass_through.add(key)
                    swallowed = False
                else:
                    self.selected_key, self.selected_at = key, now
                    why = (f"selected in the settings window, not run: press it again within {SELECT_RUN_WINDOW:g} s to run it "
                           "(or turn off Tools > Select a key when I press it)")
            elif key in self.pass_through:    # the release of a press that is running
                self.pass_through.discard(key)
                swallowed = False
        if swallowed:
            if down:   # say so: from outside, a key that does nothing looks the same as a key that never arrived
                log.info("key %s: %s", key, why or ("NumpadControl is paused" if self.paused else
                                                      "Learn mode is on in the settings window: keys are added there, never run"))
            return
        if key == self.cfg.get("layer_key"):
            if self.layer_held != down:
                self.layer_held = down
                if config.hud_settings(self.cfg)["trigger"] == "hold":
                    self.broadcast(self.hud_message(down))  # the old way: the key map shows while it is held
                elif not down and self.hud_open:   # "combo": letting go of the layer key also closes it
                    self.hud_open = False
                    self.broadcast(self.hud_message(False))
            return
        if down and self.hud_combo(key):
            return
        if down:
            self.press(key)
        else:
            self.release(key)

    def hud_combo(self, key):
        """Layer + the overlay key opens the key map, pressing it again closes it. True when `key` was that
        combo, so it runs no action: the combo belongs to the overlay (Settings says so next to the choice).
        Its release finds no press to finish (release() ignores it), so nothing fires on the way up either."""
        hud = config.hud_settings(self.cfg)
        if not (self.layer_held and hud["enabled"] and hud["trigger"] == "combo" and key == hud["key"]):
            return False
        self.hud_open = not self.hud_open
        self.broadcast(self.hud_message(self.hud_open))
        return True

    # ------------------------------------------------------------ tap / hold / double
    def press(self, key):
        self.reload_if_changed()
        if not actions.refresh_session_env():
            log.warning("no desktop session found yet - apps and windows can't open")
        current = self.presses.get(key)
        if current and current.waiting_double:
            current.timer.cancel()
            current.waiting_double = False
            current.done = True
            self.fire(key, "double", current.slots["double"])
            return
        if current:
            self.cancel(current)

        window = active_window_class() if len(self.cfg["profiles"]) > 1 else ""
        slots = config.resolve(self.cfg, key, self.layer_held, window)
        if key in config.TAP_ONLY_KEYS:
            slots = {s: b for s, b in slots.items() if s == "tap"}
        if not slots:
            log.info("key %s: not bound (layer key %s, window %r)", key, "held" if self.layer_held else "not held", window)
            return

        press = Press(slots)
        self.presses[key] = press
        if "hold" in slots:
            press.timer = asyncio.get_running_loop().call_later(HOLD_TIME, self.on_hold, key)
        elif "double" not in slots:
            # Only a tap action: run it right away, no waiting.
            press.done = True
            self.fire(key, "tap", slots["tap"])
            self.start_repeat(key, press, "tap")

    def on_hold(self, key):
        press = self.presses.get(key)
        if press is None:
            return
        press.timer = None
        press.done = True
        self.fire(key, "hold", press.slots["hold"])
        if actions.rapid_fire(press.slots["hold"]):
            self.start_repeat(key, press, "hold", delay=RAPID_DELAY, force=True)

    def release(self, key):
        press = self.presses.get(key)
        if press is None:
            return
        if press.repeater:
            press.repeater.cancel()
            press.repeater = None
        if press.done:
            del self.presses[key]
            return
        if press.timer:  # let go before the hold time
            press.timer.cancel()
            press.timer = None
        if "double" in press.slots:
            press.waiting_double = True
            press.timer = asyncio.get_running_loop().call_later(
                DOUBLE_TAP_TIME, self.on_double_timeout, key)
            return
        del self.presses[key]
        if "tap" in press.slots:
            self.fire(key, "tap", press.slots["tap"])

    def on_double_timeout(self, key):
        press = self.presses.pop(key, None)
        if press and "tap" in press.slots:
            self.fire(key, "tap", press.slots["tap"])

    @staticmethod
    def cancel(press):
        if press.timer:
            press.timer.cancel()
        if press.repeater:
            press.repeater.cancel()

    def reset(self):
        for press in self.presses.values():
            self.cancel(press)
        self.presses.clear()
        if self.layer_held:  # the numpad went away with the layer key down: take the key map off the screen
            self.layer_held = False
            self.hud_open = False
            self.broadcast(self.hud_message(False))
        self.layer_held = False
        self.hud_open = False
        self.zero_events = []
        if self.zero_timer:
            self.zero_timer.cancel()
            self.zero_timer = None

    # ------------------------------------------------------------ the key map overlay
    def hud_keys(self, window=None, layer=True):
        """{key: short text} of what every key does (for the focused app's profile): with the layer key held
        (layer=True), or on its own (layer=False, the overlay's "Normal" half)."""
        if window is None:
            window = active_window_class() if len(self.cfg["profiles"]) > 1 else ""
        kind = "layer_bindings" if layer else "bindings"
        every = {key for profile in self.cfg["profiles"] for key in profile.get(kind, {})}
        shown = {}
        for key in sorted(every):
            text = actions.slot_summary(config.resolve(self.cfg, key, layer, window))
            if text:
                shown[key] = text
        return shown

    def hud_icons(self, shown, window, layer):
        """{key: action id} for the built-in icons on the overlay: each key's Press action, else Hold, else Double."""
        icons = {}
        for key in shown:
            slots = config.resolve(self.cfg, key, layer, window)
            for slot in ("tap", "hold", "double"):
                action = (slots.get(slot) or {}).get("action")
                if action and action != "none":
                    icons[key] = action
                    break
        return icons

    def hud_stickers(self, shown, window):
        """{key: sticker file name} for the keys the overlay shows (the focused app's profile, then Default)."""
        found = {key: stickers.lookup(self.cfg["profiles"], key, window) for key in shown}
        return {key: name for key, name in found.items() if name}

    def hud_message(self, on):
        """What the overlay shows. "keys" is the layer half (as before, so an older overlay still works);
        "base" is the Normal half. The layer key and the combo key are named so the overlay can mark them."""
        window = active_window_class() if on and len(self.cfg["profiles"]) > 1 else ""
        shown = self.hud_keys(window) if on else {}
        base = self.hud_keys(window, layer=False) if on else {}
        hud = config.hud_settings(self.cfg)
        return {"event": "hud", "on": on, "opacity": hud["opacity"], "keys": shown, "base": base,
                "stickers": self.hud_stickers(shown, window) if on else {},
                "base_stickers": self.hud_stickers(base, window) if on else {},
                "icons": self.hud_icons(shown, window, True) if on else {},
                "base_icons": self.hud_icons(base, window, False) if on else {},
                "layer_key": self.cfg.get("layer_key") or "",
                "combo_key": hud["key"] if hud["trigger"] == "combo" else ""}

    def hud_preview(self):
        """Show the key map for a few seconds (the settings window's Preview button), starting the overlay if needed."""
        now = time.monotonic()
        self.hud_show_until = now + HUD_PREVIEW_DELAY + HUD_PREVIEW_SECONDS
        self.hud_preview_until = self.hud_show_until + 1
        self.ensure_hud()  # now, not at the next check: the overlay needs a moment to start and connect
        loop = asyncio.get_running_loop()
        loop.call_later(HUD_PREVIEW_DELAY, lambda: self.broadcast(self.hud_message(True)))
        loop.call_later(HUD_PREVIEW_DELAY + HUD_PREVIEW_SECONDS,
                        lambda: self.hud_held() or self.broadcast(self.hud_message(False)))

    def hud_held(self):
        """The key map is open because of the numpad (not a preview): opened with the combo, or held ("hold")."""
        return self.layer_held and (self.hud_open or config.hud_settings(self.cfg)["trigger"] == "hold")

    def hud_showing(self):
        return self.hud_held() or time.monotonic() < self.hud_show_until

    def hud_wanted(self):
        shown = bool(self.cfg.get("layer_key")) or time.monotonic() < self.hud_preview_until
        return config.hud_settings(self.cfg)["enabled"] and shown

    def stop_hud(self):
        if self.hud_proc is not None and self.hud_proc.poll() is None:
            self.hud_proc.terminate()
        self.hud_proc = None
        hud_pid_file().unlink(missing_ok=True)

    def ensure_hud(self):
        """Start, restart or stop the key map overlay process so it runs exactly when it can be needed (a layer key
        is set and it is on, or a preview), restart it when the look changes, and back off when it keeps dying."""
        look = (self.cfg.get("appearance"), self.cfg.get("accent"), self.cfg.get("contrast"),
                json.dumps(config.look_settings(self.cfg), sort_keys=True))   # Settings → Appearance too
        alive = self.hud_proc is not None and self.hud_proc.poll() is None
        now = time.monotonic()
        if self.hud_proc is not None and not alive:  # it ended by itself
            quick = now - self.hud_started < HUD_QUICK_FAILURE
            self.hud_failures = self.hud_failures + 1 if quick else 0
            if quick:
                self.hud_retry = now + min(60, 5 * self.hud_failures)
                log.warning("the key map overlay stopped at once (%s time(s), exit code %s); trying again in %d s%s",
                            self.hud_failures, self.hud_proc.returncode, self.hud_retry - now,
                            f"; it printed: {hud_error_tail()}" if hud_error_tail() else "")
            self.hud_proc = None
        if alive and (not self.hud_wanted() or look != self.hud_sig):
            self.stop_hud()
            alive = False
        if not alive and self.hud_wanted() and now >= self.hud_retry:
            actions.refresh_session_env()
            if not display_ready():       # the desktop isn't up yet: wait quietly, don't start (and crash) the overlay
                return
            try:
                self.hud_proc = spawn_hud()
                self.hud_sig, self.hud_started = look, now
            except OSError as e:
                log.warning("can't start the key map overlay: %s", e)
                self.hud_retry = now + 30

    async def manage_hud(self):
        try:
            while True:
                self.reload_if_changed()
                self.ensure_hud()
                await asyncio.sleep(HUD_CHECK_SECONDS)
        finally:
            self.stop_hud()

    # ------------------------------------------------------------ settings window link
    def status(self):
        return {"event": "status", "connected": self.numpad is not None,
                "devices": self.numpad.names if self.numpad else [], "paused_for": self.paused_for, "hook_off_for": self.hook_off_for,
                "extra": {dev_id: {"connected": item["pad"] is not None, "released": dev_id in self.released}
                          for dev_id, item in self.extra.items()}}

    def current_device_spec(self):
        return self.numpad.spec if self.numpad else None

    @staticmethod
    def send(writer, message):
        try:
            writer.write((json.dumps(message) + "\n").encode())
        except (ConnectionError, RuntimeError):
            pass

    def broadcast(self, message):
        for writer in list(self.clients):
            self.send(writer, message)

    async def handle_client(self, reader, writer):
        self.clients.add(writer)
        self.send(writer, self.status())
        if self.hud_showing():  # e.g. the overlay was only just started: it still has to be told
            self.send(writer, self.hud_message(True))
        try:
            while True:
                try:
                    line = await reader.readline()
                except ValueError:  # a line longer than the reader allows: not a real client, hang up
                    break
                if not line:
                    break
                try:
                    message = json.loads(line)
                except (ValueError, RecursionError):  # not JSON, or nested too deep to read
                    continue
                if not isinstance(message, dict):  # valid JSON, but not a command
                    continue
                command = message.get("cmd")
                if command == "capture":
                    if message.get("on"):
                        self.capturing.add(writer)
                        (self.following.discard if message.get("learn", True) else self.following.add)(writer)
                    else:
                        self.capturing.discard(writer)
                        self.following.discard(writer)
                    self.sync_extra_keys()
                elif command == "raw":
                    (self.raw_clients.add if message.get("on") else self.raw_clients.discard)(writer)
                elif command == "detect":
                    asyncio.create_task(self.detect(writer))
                elif command == "status":
                    self.send(writer, self.status())
                elif command == "hud":
                    self.hud_preview()
        except ConnectionError:
            pass
        finally:
            self.clients.discard(writer)
            self.capturing.discard(writer)
            self.following.discard(writer)
            self.sync_extra_keys()
            self.raw_clients.discard(writer)
            writer.close()

    async def detect(self, writer):
        """Next numpad key pressed: ours (we hold it grabbed) or any other keyboard."""
        loop = asyncio.get_running_loop()
        future = self.detect_future = loop.create_future()

        def other_keyboards():
            try:
                spec = numpad_input.detect_device(15)
            except RuntimeError:
                spec = None
            if spec:
                loop.call_soon_threadsafe(lambda: future.done() or future.set_result(spec))
        threading.Thread(target=other_keyboards, daemon=True).start()
        try:
            spec = await asyncio.wait_for(asyncio.shield(future), 15)
        except asyncio.TimeoutError:
            spec = None
        self.detect_future = None
        self.send(writer, {"event": "detected", "spec": spec})

    async def serve(self):
        await ipc.start_server(self.handle_client)

    # ------------------------------------------------------------ device loop
    async def read(self, numpad):
        async for key, down in numpad.events():
            log.debug("raw: key %s %s", key, "down" if down else "up")   # if this never appears, the key never arrived
            for writer in list(self.raw_clients):
                self.send(writer, {"event": "raw", "key": key, "down": down, "t": time.monotonic()})
            self.on_key(key, down)

    def note_drop(self, error, now=None):
        """The numpad's reader ended with `error`. A numpad that keeps vanishing from the USB bus is a hardware problem
        (the port, the cable, a hub) that no setting can fix: once it has happened FLAP_COUNT times within FLAP_WINDOW
        seconds, say so in the log (once per window), with the command that shows the kernel's side of it."""
        if IS_WINDOWS or getattr(error, "errno", None) not in (errno.ENODEV, errno.EIO):
            return
        now = time.monotonic() if now is None else now
        self.drops = [t for t in self.drops if now - t <= FLAP_WINDOW] + [now]
        if len(self.drops) >= FLAP_COUNT and (self.flap_warned is None or now - self.flap_warned >= FLAP_WINDOW):
            self.flap_warned = now
            log.warning("the numpad dropped off USB %d times in %d minutes. That is almost always the connection (the port, "
                        "the cable or a hub), not NumpadControl: plug it straight into a port on the back of the computer, "
                        "or try another cable. `journalctl -k | grep -i usb` shows the disconnects.",
                        len(self.drops), FLAP_WINDOW // 60)

    # ------------------------------------------------------------ extra devices (whole keyboards)
    async def manage_devices(self):
        """Keep one reader per device in the config's "devices": start new ones, drop removed or changed ones."""
        try:
            while True:
                self.reload_if_changed()
                wanted = {d["id"]: d for d in self.cfg.get("devices", []) if d.get("id")}
                for dev_id, item in list(self.extra.items()):
                    if wanted.get(dev_id) != item["spec"]:
                        item["task"].cancel()
                        del self.extra[dev_id]
                        self.released.discard(dev_id)
                for dev_id, spec in wanted.items():
                    if dev_id not in self.extra:
                        item = self.extra[dev_id] = {"spec": spec, "pad": None}
                        item["task"] = asyncio.create_task(self.device_session(dev_id, item))
                await asyncio.sleep(DEVICE_CHECK_SECONDS)
        finally:
            for item in self.extra.values():
                item["task"].cancel()
                if item["pad"] is not None:
                    item["pad"].close()

    async def device_session(self, dev_id, item):
        """Open one extra device whenever it is there, read it until it goes, and start over."""
        spec = item["spec"]
        while True:
            if self.paused_for or dev_id in self.released:
                await asyncio.sleep(DEVICE_CHECK_SECONDS)
                continue
            unhooked = bool(self.hook_off_for)
            pad = numpad_input.open_device(spec, spec.get("grab", True) and not unhooked)
            if pad is None:
                await asyncio.sleep(DEVICE_CHECK_SECONDS)
                continue
            item["pad"] = pad
            self.broadcast(self.status())
            try:
                reader = asyncio.create_task(self.read_device(dev_id, pad))
                while not reader.done() and not self.paused_for and dev_id not in self.released \
                        and bool(self.hook_off_for) == unhooked:
                    await asyncio.sleep(1)
                if reader.done() and reader.exception():
                    log.info("device %s disconnected: %s", dev_id, reader.exception())
                reader.cancel()
            finally:
                pad.close()
                item["pad"] = None
                self.held.pop(dev_id, None)
                self.reset_device(dev_id)
                self.broadcast(self.status())

    async def read_device(self, dev_id, pad):
        async for key, down in pad.events():
            for writer in list(self.raw_clients):
                self.send(writer, {"event": "raw", "key": key, "down": down, "t": time.monotonic()})
            held = self.held.setdefault(dev_id, set())
            (held.add if down else held.discard)(keys.split(key)[1])
            if RELEASE_CHORD <= held and self.extra[dev_id]["spec"].get("grab", True):
                self.release_device(dev_id, pad)
                return
            self.on_key(key, down)

    def release_device(self, dev_id, pad):
        """The escape chord: give a grabbed keyboard back to the system (until it is reopened by a restart)."""
        log.info("device %s given back to the system (Ctrl+Alt+Esc)", dev_id)
        self.released.add(dev_id)
        pad.ungrab()
        name = self.extra[dev_id]["spec"].get("name") or dev_id
        actions.notify("Keyboard given back",
                       f"{name} types normally again. To use it as a pad again, remove it and add it again in the "
                       "settings window, or restart NumpadControl.")

    def reset_device(self, dev_id):
        """Forget the presses of a device that went away (so no key stays down)."""
        for key in [k for k in self.presses if keys.split(k)[0] == dev_id]:
            self.cancel(self.presses.pop(key))

    async def watch_device_settings(self):
        """Return when the device or grab setting changes so we reopen."""
        current = (self.cfg["device"], self.cfg["grab"])
        while True:
            await asyncio.sleep(2)
            self.reload_if_changed()
            if (self.cfg["device"], self.cfg["grab"]) != current:
                log.info("device settings changed, reopening")
                return

    async def protected_game(self):
        """The game with anti-cheat running now (when that setting is on), or None."""
        if not games.enabled(self.cfg):
            return None
        try:
            running = await asyncio.to_thread(processes.running)
        except OSError as e:
            log.warning("couldn't check for games: %s", e)
            return None
        return games.protected_game(self.cfg, running)

    async def watch_games(self, current):
        """Return when the game with anti-cheat that's running changes (starts, closes), from `current`."""
        while True:
            await asyncio.sleep(GAME_CHECK_SECONDS)
            if await self.protected_game() != current:
                return

    def game_grab(self):
        """While a game with anti-cheat runs ("hook" mode): are the numpad's keys still kept from typing (by the
        low-level hook, which stays in this process) rather than typing into the game?"""
        return bool(self.cfg.get("grab")) and numpad_input.game_grab(self.cfg)

    def set_paused_for(self, game, hook_only=False):
        """Record the game the numpad is let go for (full) or only unhooked for (hook_only); None for neither."""
        full, hook = (None, game) if hook_only else (game, None)
        if (full, hook) == (self.paused_for, self.hook_off_for):
            return
        self.paused_for, self.hook_off_for = full, hook
        if full:
            log.info("%s is running: the numpad is let go until it closes", full)
            actions.notify("Numpad paused", f"{full} is running, so the numpad types normally until it closes.")
        elif hook and self.game_grab():
            log.info("%s is running: the hook DLL is dropped until it closes; the low-level hook keeps the numpad's keys from typing", hook)
            actions.notify("Numpad game mode", f"{hook} is running: nothing of NumpadControl is loaded into it. Your actions "
                           "still work, and the numpad's keys are kept out of the game (a key may slip through now and then).")
        elif hook:
            log.info("%s is running: the keyboard hook is dropped until it closes (actions still work)", hook)
            actions.notify("Numpad hook off", f"{hook} is running: your actions still work, but the numpad's keys also type "
                           "into the game until it closes.")
        else:
            log.info("the game closed: taking the numpad back")
            actions.notify("Numpad back", "The game closed; your numpad keys run their actions again.")
        self.broadcast(self.status())

    async def update_loop(self):
        """Once a day: look for a newer release; install it and restart (or only say so)."""
        await asyncio.sleep(UPDATE_FIRST_CHECK)
        told = None
        while True:
            mode = self.cfg.get("updates", "auto")
            if mode == "auto" and updater.packaged():
                mode = "notify"  # the package manager installs updates, not us
            if mode in ("auto", "notify") and updater.due():
                tag = await asyncio.to_thread(updater.check)
                if tag and mode == "notify" and tag != told:
                    told = tag
                    actions.notify("NumpadControl update", f"Version {tag[1:]} is out: " + (
                                       "update it with your package manager (yay -Syu)." if updater.packaged() else
                                       "run the installer or `python -m numpadctl update` to get it."))
                elif tag and mode == "auto":
                    while self.presses or self.layer_held:  # not in the middle of using the numpad
                        await asyncio.sleep(5)
                    try:
                        result = await asyncio.to_thread(updater.install, tag)
                    except (updater.UpdateError, OSError) as e:
                        log.warning("update to %s failed: %s", tag, e)
                        actions.notify("NumpadControl couldn't update", str(e))
                    else:
                        if result == "installer":  # the Windows Setup takes over: it closes this copy and starts the new one
                            actions.notify("NumpadControl is updating", f"Installing version {tag[1:]}; it starts again by itself.")
                            self.shutdown()
                            self.quit()
                            return
                        actions.notify("NumpadControl updated", f"Now version {tag[1:]}; restarting.")
                        self.shutdown()
                        self.restart()
                        return
            await asyncio.sleep(UPDATE_LOOP_SECONDS)

    def shutdown(self):
        """Let the numpad and the connection go (before restarting into new code)."""
        if self.numpad is not None:
            self.numpad.close()
            self.numpad = None
        ipc.stop_server()

    async def main(self):
        if not IS_WINDOWS:  # systemd stops the service with SIGTERM: leave through the clean-up below, not by being cut off
            asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
        await self.serve()
        updates = asyncio.create_task(self.update_loop())
        devices = asyncio.create_task(self.manage_devices())
        overlay = asyncio.create_task(self.manage_hud())
        try:
            await self._device_loop()
        finally:  # quitting (the task is cancelled): let the numpad and the connection go
            updates.cancel()
            devices.cancel()
            overlay.cancel()
            if self.numpad is not None:
                self.numpad.close()
                self.numpad = None
            ipc.stop_server()

    def numpad_missing(self, since):
        """Say once that the numpad is missing (after MISSING_NOTICE seconds of it being gone)."""
        if not self.missing_notified and time.monotonic() - since >= MISSING_NOTICE:
            self.missing_notified = True
            actions.notify("Numpad not found", "Plug your numpad in; NumpadControl picks it up by itself.")

    def numpad_found(self):
        if self.missing_notified:
            self.missing_notified = False
            actions.notify("Numpad connected", "Your numpad keys run their actions again.")

    async def _device_loop(self):
        waiting_logged = False
        missing_since = None
        quick_failures = 0
        while True:
            self.reload_if_changed()
            game = await self.protected_game()
            hook_only = games.mode(self.cfg) == "hook"
            self.set_paused_for(game, hook_only)
            if game and not hook_only:
                await asyncio.sleep(GAME_CHECK_SECONDS)
                continue
            numpad_input.configure(self.cfg, in_game=bool(game))
            numpad = numpad_input.open_numpad(self.cfg["device"], self.cfg["grab"] and (not game or self.game_grab()))
            if numpad is None:
                if not waiting_logged:
                    log.info("numpad %s:%s not found (unplugged, or the udev rule is missing: `lsusb` should list it, see docs/install.md)",
                             self.cfg["device"]["vendor"], self.cfg["device"]["product"])
                    waiting_logged = True
                missing_since = missing_since or time.monotonic()
                self.numpad_missing(missing_since)
                await asyncio.sleep(2)
                continue
            waiting_logged = False
            missing_since = None
            self.numpad_found()
            self.numpad = numpad
            self.sync_extra_keys()
            self.broadcast(self.status())

            opened = time.monotonic()
            tasks = [asyncio.create_task(self.read(numpad)),
                     asyncio.create_task(self.watch_device_settings())]
            if games.enabled(self.cfg):
                tasks.append(asyncio.create_task(self.watch_games(game)))
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            failed = None
            for task in done:
                if task.exception():
                    failed = task.exception()
            numpad.close()
            self.numpad = None
            self.reset()
            self.broadcast(self.status())
            if failed is None:
                quick_failures = 0
                continue
            self.note_drop(failed)
            if time.monotonic() - opened >= QUICK_FAILURE:
                quick_failures = 0
                log.info("device disconnected: %s", failed)
                continue
            # Failing right away again and again (e.g. Windows refusing the keyboard hook):
            # wait longer each time instead of retrying thousands of times a second.
            delay = RETRY_DELAYS[min(quick_failures, len(RETRY_DELAYS) - 1)]
            quick_failures += 1
            if quick_failures <= 3 or delay == RETRY_DELAYS[-1] and quick_failures % 10 == 0:
                log.warning("the numpad reader failed (%s); trying again in %s s", failed, delay)
            await asyncio.sleep(delay)


def run():
    level = logs.setup()
    from . import __version__, crash
    log.info("NumpadControl %s starting (log level %s, log file %s)", __version__, level, logs.log_path())
    crash.install("service")
    try:
        asyncio.run(Daemon().main())
    except (KeyboardInterrupt, asyncio.CancelledError):  # (CancelledError: stopped with SIGTERM, after cleaning up)
        pass
    finally:
        ipc.stop_server()
