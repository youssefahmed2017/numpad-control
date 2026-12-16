"""System actions on Linux: apps, browser, clipboard, typing, media, volume, power.

The action list (actions.py) calls these by name; a Windows version provides
the same functions. Errors are raised as SystemActionError with a message
meant for the user.
"""

import os
import shlex
import shutil
import subprocess
import webbrowser
from pathlib import Path


class SystemActionError(Exception):
    pass


def _run(*argv, timeout=10, **kwargs):
    if not shutil.which(argv[0]):
        raise SystemActionError(f"'{argv[0]}' is not installed")
    return subprocess.run(argv, check=False, timeout=timeout, **kwargs)


def spawn(*argv):
    """Start a program that keeps running on its own (an app, a browser).

    It gets its own systemd scope, so it isn't counted as part of the
    numpad service (its memory, CPU, and restarts)."""
    if not shutil.which(argv[0]):
        raise SystemActionError(f"'{argv[0]}' is not installed")
    if shutil.which("systemd-run"):
        argv = ("systemd-run", "--user", "--scope", "--quiet", "--collect", "--", *argv)
    subprocess.Popen(argv, start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------- desktop session

# Session variables a desktop app needs. The background service can start
# before the desktop shares them, and they change on every login, so they're
# fetched again before each action instead of trusted from startup.
SESSION_VARS = ("WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY", "HYPRLAND_INSTANCE_SIGNATURE",
                "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE", "XDG_SESSION_DESKTOP")


def refresh_session():
    """Copy the desktop session's display variables from systemd into os.environ.

    Returns True if a display is known afterwards."""
    try:
        out = subprocess.run(["systemctl", "--user", "show-environment"],
                             capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    current = {}
    for line in out.splitlines():
        name, _, value = line.partition("=")
        if name in SESSION_VARS and value:
            current[name] = value
    if current:  # also forget the previous session's (e.g. Hyprland's ID after logging into KDE)
        for name in SESSION_VARS:
            if name in current:
                os.environ[name] = current[name]
            else:
                os.environ.pop(name, None)
    return bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))


def notify(title, body=""):
    if shutil.which("notify-send"):
        try:
            subprocess.run(["notify-send", "-a", "NumpadControl", "--", title, body],
                           check=False, timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            pass  # a slow or missing notification daemon must never take the service down


# ---------------------------------------------------------------- opening things

def _not_an_option(target):
    """xdg-open reads a leading "-" as an option, so a URL or path that starts with one is refused."""
    if target.startswith("-"):
        raise SystemActionError(f"{target!r} starts with '-', so it isn't a URL or path")
    return target


def open_url(url):
    _not_an_option(url)
    # Not webbrowser.open(): it picks a browser once per process and keeps that
    # choice, so a service started before the desktop never finds a browser.
    if shutil.which("xdg-open"):
        spawn("xdg-open", url)
    else:
        webbrowser.open(url)


def _default_browsers():
    """Desktop-file ids that may be the default browser, best guess first. Desktops disagree (XFCE's xdg-settings
    can name a file that doesn't exist, like brave.desktop for brave-browser.desktop), so ask the MIME handlers too."""
    asked = []
    if shutil.which("xdg-settings"):
        asked.append(("xdg-settings", "get", "default-web-browser"))
    if shutil.which("xdg-mime"):
        asked += [("xdg-mime", "query", "default", mime) for mime in ("text/html", "x-scheme-handler/https")]
    found = []
    for argv in asked:
        name = _run(*argv, timeout=5, capture_output=True, text=True).stdout.strip()
        if name.endswith(".desktop") and name not in found:
            found.append(name)
    return found


def open_default_browser():
    problem = None
    for browser in _default_browsers():
        try:
            launch_app(browser)
            return
        except SystemActionError as e:   # that id isn't an installed app: try the next one
            problem = problem or e
    if problem:
        raise problem
    webbrowser.open("about:blank")


def open_path(path):
    spawn("xdg-open", _not_an_option(path))


def _desktop_dirs():
    """The folders that hold .desktop files, most specific first (XDG base directory spec)."""
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    return [Path(d) / "applications" for d in [home, *dirs.split(":")] if d]


def _find_desktop_file(app_id):
    """The path of "kitty.desktop" (or None), without Gio. An id like "kde-org.x.desktop" may live in kde/org.x.desktop."""
    names = [app_id] + [app_id[:i] + "/" + app_id[i + 1:] for i, c in enumerate(app_id) if c == "-"]
    for folder in _desktop_dirs():
        for name in names:
            candidate = folder / name
            if candidate.is_file():
                return str(candidate)
    return None


def _read_desktop_entry(path):
    """The [Desktop Entry] keys of a .desktop file as a dict (plain keys only, no translations)."""
    entry, inside = {}, False
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return entry
    for line in lines:
        line = line.strip()
        if line.startswith("["):
            if inside:
                break
            inside = line == "[Desktop Entry]"
        elif inside and "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            entry.setdefault(key.strip(), value.strip())
    return entry


def _scan_desktop_apps():
    """[(name, desktop id)] of the apps a menu would show, read from the .desktop files (for systems without Gio)."""
    here = {d for d in os.environ.get("XDG_CURRENT_DESKTOP", "").lower().split(":") if d}
    apps = {}
    for folder in _desktop_dirs():
        if not folder.is_dir():
            continue
        for path in folder.rglob("*.desktop"):
            app_id = "-".join(path.relative_to(folder).parts)
            if app_id in apps:
                continue                                   # an earlier folder wins, as in the spec
            entry = _read_desktop_entry(path)
            if entry.get("Type") != "Application" or not entry.get("Name") or entry.get("Exec") is None:
                continue
            only = {d.lower() for d in entry.get("OnlyShowIn", "").split(";") if d}
            hidden_in = {d.lower() for d in entry.get("NotShowIn", "").split(";") if d}
            if "true" in (entry.get("NoDisplay", "").lower(), entry.get("Hidden", "").lower()) \
                    or (only and not only & here) or (hidden_in & here):
                continue
            apps[app_id] = entry["Name"]
    return sorted(((name, app_id) for app_id, name in apps.items()), key=lambda a: a[0].lower())


def _exec_argv(entry):
    """The command line of a .desktop file's Exec= with the %f/%u placeholders dropped (what launching with no files means)."""
    argv = []
    for token in shlex.split(entry.get("Exec", "")):
        if token == "%i":
            if entry.get("Icon"):
                argv += ["--icon", entry["Icon"]]
        elif len(token) == 2 and token[0] == "%" and token[1] != "%":
            continue                                       # %f %F %u %U %d %D %n %N %c %k %v %m
        else:
            argv.append(token.replace("%%", "%"))
    return argv


def _launch_desktop_file(path, app_id):
    """Start an app from its .desktop file with whichever launcher the system has: gio, gtk-launch, or Exec= itself."""
    if shutil.which("gio"):
        spawn("gio", "launch", path)
        return
    if shutil.which("gtk-launch"):
        spawn("gtk-launch", app_id)
        return
    entry = _read_desktop_entry(path)
    if entry.get("TryExec") and not shutil.which(entry["TryExec"]):
        raise SystemActionError(f"app {app_id!r} is not installed")
    try:
        argv = _exec_argv(entry)
    except ValueError:
        argv = []
    if not argv:
        raise SystemActionError(f"can't start {app_id!r}: install gio (libglib2.0-bin / glib2) or gtk-launch")
    spawn(*argv)


def _gio_desktop_path(app_id):
    """The .desktop file of an app id as Gio sees it; None when the Gio bindings aren't installed."""
    try:
        import gi
        try:
            gi.require_version("GioUnix", "2.0")
            from gi.repository.GioUnix import DesktopAppInfo
        except (ValueError, ImportError):
            from gi.repository.Gio import DesktopAppInfo
    except (ValueError, ImportError):
        return None
    try:
        info = DesktopAppInfo.new(app_id)
    except TypeError:
        info = None
    if info is None:
        raise SystemActionError(f"app {app_id!r} is not installed")
    try:
        return info.get_filename()
    except TypeError:
        # pygobject 3.50 with GLib 2.84 (Debian 13) exposes GioUnix's get_filename() as a function that wants the
        # object passed in, so the plain method call raises this; the "filename" property gives the same path.
        return info.get_property("filename")


def launch_app(app_id):
    """app_id: a .desktop file id, e.g. "kitty.desktop". Gio is used when it is there, but nothing needs it."""
    path = _gio_desktop_path(app_id) or _find_desktop_file(app_id)
    if not path:
        raise SystemActionError(f"app {app_id!r} is not installed")
    _launch_desktop_file(path, app_id)


# ---------------------------------------------------------------- clipboard

def copy_text(text):
    _run("wl-copy", "--", text)


def copy_image(path):
    with open(path, "rb") as image:
        _run("wl-copy", "--type", "image/png", stdin=image, timeout=5)


def clipboard_text():
    if not shutil.which("wl-paste"):
        return ""
    return subprocess.run(["wl-paste", "--no-newline", "--type", "text"],
                          capture_output=True, text=True, timeout=5).stdout


# ---------------------------------------------------------------- keyboard (ydotool)

def is_key(name):
    """name: an upper-case key name like "LEFTCTRL", "Q", "F5", "ENTER"."""
    from evdev import ecodes
    return ("KEY_" + name) in ecodes.ecodes


def _ydotool(*args, stdin=None):
    done = _run("ydotool", *args, input=stdin, capture_output=True, text=True, timeout=30)
    if done.returncode != 0:
        raise SystemActionError("ydotool failed - is its service running? "
                                "(systemctl --user enable --now ydotool)")


def press_keys(combos):
    """combos: [["LEFTCTRL", "C"], ["ENTER"]]: keys in a combo are held together."""
    from evdev import ecodes
    events = []
    for combo in combos:
        codes = [ecodes.ecodes["KEY_" + name] for name in combo]
        events += [f"{code}:1" for code in codes]            # hold them down in order
        events += [f"{code}:0" for code in reversed(codes)]  # let go in reverse
    _ydotool("key", *events)


def type_text(text):
    _ydotool("type", "--escape", "0", "--file", "-", stdin=text)


# ---------------------------------------------------------------- media and volume
# SwayOSD (when its server runs) changes things and shows its popup; otherwise
# playerctl / wpctl do it directly (KDE Plasma shows its own volume popup).

SINK, SOURCE = "@DEFAULT_AUDIO_SINK@", "@DEFAULT_AUDIO_SOURCE@"


def _swayosd(*args):
    if not shutil.which("swayosd-client"):
        return False
    return subprocess.run(["swayosd-client", *args], capture_output=True, timeout=5).returncode == 0


def media(command):
    """command: "play-pause", "pause", "stop", "next" or "previous"."""
    if command in ("pause", "play") or not _swayosd("--playerctl", "prev" if command == "previous" else command):
        _run("playerctl", command)


def change_volume(step):
    """step: percent, e.g. +5 or -5 (never above 100%)."""
    osd = ["--max-volume", "100"] if step > 0 else []
    if not _swayosd(*osd, "--output-volume", f"{step:+d}"):
        limit = ["-l", "1.0"] if step > 0 else []
        _run("wpctl", "set-volume", *limit, SINK, f"{abs(step)}%{'+' if step > 0 else '-'}")


def set_volume(percent):
    _run("wpctl", "set-volume", SINK, f"{percent}%")
    # SwayOSD treats a bare number as "raise by", so the level is set with
    # wpctl and +0 only shows the popup.
    _swayosd("--output-volume", "+0")


# ---------------------------------------------------------------- sounds (the soundboard)

_sounds = []  # the players still running


def _player(path, percent):
    """The command that plays `path` at `percent`% with whatever is installed, best first."""
    if shutil.which("pw-play"):
        return ["pw-play", "--volume", f"{percent / 100:.2f}", path]
    if shutil.which("paplay"):
        return ["paplay", f"--volume={percent * 65536 // 100}", path]
    if shutil.which("ffplay"):
        return ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", "-volume", str(percent), path]
    raise SystemActionError("no sound player found (install pipewire's pw-play, paplay or ffplay)")


def play_sound(path, percent=100):
    """Start playing a sound file (any format the player knows) and return at once: sounds can overlap."""
    path = os.path.expanduser(path)
    if not os.path.isfile(path):
        raise SystemActionError(f"sound file not found: {path}")
    _sounds[:] = [p for p in _sounds if p.poll() is None]
    _sounds.append(subprocess.Popen(_player(path, percent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=True))


def stop_sounds():
    """Stop every sound that is still playing; returns how many were."""
    running = [p for p in _sounds if p.poll() is None]
    for player in running:
        player.terminate()
    _sounds.clear()
    return len(running)


def is_muted(microphone):
    """Is the default microphone (or the speakers) muted right now?"""
    done = _run("wpctl", "get-volume", SOURCE if microphone else SINK, capture_output=True, text=True)
    return "[MUTED]" in (done.stdout or "")


def media_playing():
    """Is a media player playing right now?"""
    if not shutil.which("playerctl"):
        return False
    done = subprocess.run(["playerctl", "status"], capture_output=True, text=True, timeout=5, check=False)
    return done.stdout.strip() == "Playing"


def set_mute(microphone, muted):
    """Mute (or unmute) the speakers or the microphone, whatever state it is in now."""
    _run("wpctl", "set-mute", SOURCE if microphone else SINK, "1" if muted else "0")


def toggle_mute(microphone=False):
    if not _swayosd("--input-volume" if microphone else "--output-volume", "mute-toggle"):
        _run("wpctl", "set-mute", SOURCE if microphone else SINK, "toggle")


# ---------------------------------------------------------------- power

def power(what):
    """what: "suspend", "poweroff" or "reboot"."""
    _run("systemctl", what)
