"""Reading .desktop files without Gio, for systems that lack the Python Gio bindings (Linux only).

Kept apart from linux_system.py: that module must offer the same public functions as windows_system.py
(tests/test_windows_system.py checks it), and these exist on Linux only."""

import os
from pathlib import Path


def desktop_dirs():
    """The folders that hold .desktop files, most specific first (XDG base directory spec)."""
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    return [Path(d) / "applications" for d in [home, *dirs.split(":")] if d]


def find_desktop_file(app_id):
    """The path of "kitty.desktop" (or None), without Gio. An id like "kde-org.x.desktop" may live in kde/org.x.desktop."""
    names = [app_id] + [app_id[:i] + "/" + app_id[i + 1:] for i, c in enumerate(app_id) if c == "-"]
    for folder in desktop_dirs():
        for name in names:
            candidate = folder / name
            if candidate.is_file():
                return str(candidate)
    return None


def read_desktop_entry(path):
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


def scan_desktop_apps():
    """[(name, desktop id)] of the apps a menu would show, read from the .desktop files (for systems without Gio)."""
    here = {d for d in os.environ.get("XDG_CURRENT_DESKTOP", "").lower().split(":") if d}
    apps = {}
    for folder in desktop_dirs():
        if not folder.is_dir():
            continue
        for path in folder.rglob("*.desktop"):
            app_id = "-".join(path.relative_to(folder).parts)
            if app_id in apps:
                continue                                   # an earlier folder wins, as in the spec
            entry = read_desktop_entry(path)
            if entry.get("Type") != "Application" or not entry.get("Name") or entry.get("Exec") is None:
                continue
            only = {d.lower() for d in entry.get("OnlyShowIn", "").split(";") if d}
            hidden_in = {d.lower() for d in entry.get("NotShowIn", "").split(";") if d}
            if "true" in (entry.get("NoDisplay", "").lower(), entry.get("Hidden", "").lower()) \
                    or (only and not only & here) or (hidden_in & here):
                continue
            apps[app_id] = entry["Name"]
    return sorted(((name, app_id) for app_id, name in apps.items()), key=lambda a: a[0].lower())
