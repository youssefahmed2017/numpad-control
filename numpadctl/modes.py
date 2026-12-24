"""On/off state of the user's modes (e.g. "Stream mode").

The mode names live in the config; their current state lives here, in a small
file shared by the service and the settings window, so both always agree and
the state survives restarts. A lock keeps two key presses at once from
overwriting each other.
"""

from .platform import paths

STATE_DIR = paths.state_dir()
STATE_PATH = STATE_DIR / "modes.json"


def _locked():
    return paths.file_lock(STATE_DIR / "modes.lock")


def states():
    with _locked():
        return paths.read_state(STATE_PATH)


def is_on(name):
    return bool(states().get(name, False))


def set_mode(name, on):
    with _locked():
        state = paths.read_state(STATE_PATH)
        state[name] = bool(on)
        paths.write_state(STATE_PATH, state)
    return bool(on)


def toggle(name):
    with _locked():
        state = paths.read_state(STATE_PATH)
        state[name] = not state.get(name, False)
        paths.write_state(STATE_PATH, state)
        return state[name]
