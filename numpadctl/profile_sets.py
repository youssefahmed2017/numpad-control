"""Which profile set is active ("Streaming", "Coding", …).

The set names and their profiles live in the config (config.json, "sets"); the
active one lives here, in a small file shared by the service and the settings
window (like modes.py), so switching never rewrites the config and the choice
survives restarts. A lock keeps two switches at once from overwriting each other.
"""

from .platform import paths

STATE_DIR = paths.state_dir()
STATE_PATH = STATE_DIR / "profile_set.json"


def mtime():
    try:
        return STATE_PATH.stat().st_mtime
    except FileNotFoundError:
        return 0.0


def active_name():
    """The saved active set's name (may not exist any more; see pick)."""
    name = paths.read_state(STATE_PATH).get("active")
    return name if isinstance(name, str) else ""


def set_active(name):
    with paths.file_lock(STATE_DIR / "profile_set.lock"):
        paths.write_state(STATE_PATH, {"active": name})
    return name


def pick(sets, name):
    """The set called `name` (ignoring case), else the first one."""
    wanted = (name or "").strip().lower()
    for item in sets:
        if item["name"].lower() == wanted:
            return item
    return sets[0]
