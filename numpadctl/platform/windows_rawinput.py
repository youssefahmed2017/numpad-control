"""Reading the numpad on Windows without a driver: Raw Input plus a keyboard hook DLL.

Two Windows mechanisms, each doing what it can:

  1. Raw Input tells this program about every key from every keyboard, with the
     keyboard it came from, and nothing can stop it from arriving. Keys from the
     numpad go to the service from here, whatever app is in front.
  2. numpadhook.dll (numpadhook/numpadhook.c) stops the numpad's keys from typing.
     It's installed as a WH_KEYBOARD hook, so Windows loads it into apps; just before
     an app receives a key a number pad has, it asks this program's window whether
     that key came from the numpad (Raw Input told us before the app got the key),
     and if so the app never sees it. Keys a number pad doesn't have never ask.

No driver and nothing in the kernel. A low-level hook (WH_KEYBOARD_LL) can't do the
second part: it runs before Raw Input, and a key it swallows never gets a Raw Input,
so it can't know the keyboard. Known gaps: 32-bit apps and apps running as
administrator don't load the DLL, so the numpad still types there (its actions work).
Same interface as linux_numpad.py.

Experimental second way (setting "windows_blocking": "lowlevel"): a WH_KEYBOARD_LL hook in this
process instead of the DLL. It needs no DLL in other programs, so 32-bit apps are covered and
nothing is loaded into games. It can only work if Raw Input for a key is already waiting in
the message queue when the hook is called: the hook then reads it (like the DLL's question
does) and knows the keyboard. A key whose Raw Input isn't there yet is never swallowed, so the
main keyboard can't lose keys; it only means the numpad types that key. Administrator apps
still don't get the numpad's keys hidden either way (Windows only lets a hook of the same
or a higher privilege see them). Measure it on a real PC: python -m numpadctl.platform.windows_rawinput --ll-probe

    python -m numpadctl.platform.windows_rawinput          prints keys from the configured numpad
    python -m numpadctl.platform.windows_rawinput --all    prints every key from every keyboard
    python -m numpadctl.platform.windows_rawinput --ll-probe   measures whether the low-level hook can tell the keyboards apart
"""

import asyncio
import ctypes
import logging
import struct
import threading
import time
from ctypes import wintypes
from pathlib import Path

from .. import keys
from .windows_numpad import IGNORED, KEY_CODES, PRESENCE_CHECK_SECONDS, PRESENCE_MISSES, RepeatFilter, parse_ids

log = logging.getLogger("numpadctl")

WH_KEYBOARD, WH_KEYBOARD_LL = 2, 13
LLKHF_INJECTED, LLKHF_UP = 0x10, 0x80
WM_QUIT, WM_TIMER, WM_INPUT = 0x0012, 0x0113, 0x00FF
WM_APP = 0x8000
QUERY_MESSAGE = WM_APP + 0x4E50  # numpadhook.dll asks "was this key the numpad's?" (same number in the C file)
SERVER_CLASS = "NumpadCtlHookServer"  # the DLL finds our window by this class (same in the C file)
RIDEV_INPUTSINK, RID_INPUT, RIM_TYPEKEYBOARD, RIDI_DEVICENAME = 0x0100, 0x10000003, 1, 0x20000007
RI_KEY_BREAK, RI_KEY_E0 = 0x01, 0x02
PM_REMOVE = 0x0001
WS_POPUP, WS_EX_TOOLWINDOW = 0x80000000, 0x00000080
ERROR_CLASS_ALREADY_EXISTS = 1410

TICK_MS = 250              # timer for presence checks and stopping
FRESH = 5.0                # a numpad key the app gets this much later than its Raw Input still counts
NUMPAD_SCANS = {code for code, _ in KEY_CODES}
DLL_PATH = Path(__file__).with_name("numpadhook.dll")

# Fixed sizes, as on Windows (wintypes' DWORD is 8 bytes on Linux, where the tests also run).
USHORT, DWORD, UINT, ULONG = ctypes.c_uint16, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32
LRESULT = ctypes.c_ssize_t
_FUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)  # (CFUNCTYPE: tests on Linux)
WNDPROC = _FUNCTYPE(LRESULT, wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM)
HOOKPROC = _FUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

BLOCKING = "dll"  # "dll" (default) or "lowlevel" (experimental), set from the settings by configure()
IN_GAME = False   # a game with anti-cheat runs: the low-level hook is used whatever "windows_blocking" says
LL_MIN_SAMPLE = 20      # numpad-type keys seen before the log says how the low-level hook is doing
LL_GOOD_SHARE = 0.9     # below this share of keys whose keyboard was known in time, it warns
LL_STALE_SECONDS = 1.0  # Windows silently drops a hook that answered too slowly: noticed after this long


def configure(cfg, in_game=False):
    """Take the Windows-only options from the settings (the service calls this before opening the numpad).

    in_game: a game with anti-cheat runs, so the hook DLL must stay out of it; the low-level hook (in this
    process only, nothing loaded into the game) keeps the numpad's keys from typing instead."""
    global BLOCKING, IN_GAME
    IN_GAME = bool(in_game)
    BLOCKING = "lowlevel" if in_game or str(cfg.get("windows_blocking", "dll")).lower() == "lowlevel" else "dll"


def game_grab(cfg):
    """While a game with anti-cheat runs, keep the numpad's keys from typing (with the low-level hook)?
    Setting "game_blocking": "off" (default: the keys type into the game) or "lowlevel" (opt-in: experimental, not tested
    against real anti-cheat yet)."""
    return str(cfg.get("game_blocking", "off")).lower() == "lowlevel"


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", DWORD), ("scanCode", DWORD), ("flags", DWORD), ("time", DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", USHORT), ("usUsage", USHORT),
                ("dwFlags", DWORD), ("hwndTarget", wintypes.HWND)]


class RAWINPUTDEVICELIST(ctypes.Structure):
    _fields_ = [("hDevice", wintypes.HANDLE), ("dwType", DWORD)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", DWORD), ("dwSize", DWORD),
                ("hDevice", wintypes.HANDLE), ("wParam", wintypes.WPARAM)]


class RAWKEYBOARD(ctypes.Structure):
    _fields_ = [("MakeCode", USHORT), ("Flags", USHORT), ("Reserved", USHORT),
                ("VKey", USHORT), ("Message", UINT), ("ExtraInformation", ULONG)]


class RAWINPUT(ctypes.Structure):
    _fields_ = [("header", RAWINPUTHEADER), ("keyboard", RAWKEYBOARD), ("_spare", ctypes.c_byte * 16)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", UINT), ("style", UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON)]


_user32 = None
_kernel32 = None


def _kernel():
    """kernel32 with return types set: without them ctypes cuts 64-bit handles down to 32 bits."""
    global _kernel32
    if _kernel32 is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k.GetModuleHandleW.restype = wintypes.HMODULE
        k.GetCurrentThreadId.restype = wintypes.DWORD
        k.GetProcAddress.argtypes = [wintypes.HMODULE, ctypes.c_char_p]
        k.GetProcAddress.restype = ctypes.c_void_p
        _kernel32 = k
    return _kernel32


def _api():
    """user32 with argument types set (a private copy: other modules use ctypes.windll.user32)."""
    global _user32
    if _user32 is not None:
        return _user32
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p, wintypes.HINSTANCE, wintypes.DWORD]
    u.SetWindowsHookExW.restype = wintypes.HHOOK
    u.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
    u.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    u.CallNextHookEx.restype = LRESULT
    u.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    u.RegisterClassExW.restype = wintypes.ATOM
    u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    u.CreateWindowExW.restype = wintypes.HWND
    u.DestroyWindow.argtypes = [wintypes.HWND]
    u.DefWindowProcW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
    u.DefWindowProcW.restype = LRESULT
    u.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT]
    u.GetRawInputData.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPVOID,
                                  ctypes.POINTER(wintypes.UINT), wintypes.UINT]
    u.GetRawInputData.restype = wintypes.UINT
    u.GetRawInputDeviceList.argtypes = [ctypes.POINTER(RAWINPUTDEVICELIST), ctypes.POINTER(wintypes.UINT),
                                        wintypes.UINT]
    u.GetRawInputDeviceList.restype = wintypes.UINT
    u.GetRawInputDeviceInfoW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPVOID,
                                         ctypes.POINTER(wintypes.UINT)]
    u.GetRawInputDeviceInfoW.restype = wintypes.UINT
    u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    u.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
                               wintypes.UINT]
    u.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    u.DispatchMessageW.restype = LRESULT
    u.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u.PostQuitMessage.argtypes = [ctypes.c_int]
    u.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, wintypes.LPVOID]
    u.SetTimer.restype = ctypes.c_size_t
    _user32 = u
    return u


# ---------------------------------------------------------------- keyboards

def _device_name(handle):
    """\\\\?\\HID#VID_C0F4&PID_05F5&MI_00#... for a Raw Input device handle ("" if it's gone)."""
    u, size = _api(), wintypes.UINT(0)
    u.GetRawInputDeviceInfoW(handle, RIDI_DEVICENAME, None, ctypes.byref(size))
    if not size.value:
        return ""
    buffer = ctypes.create_unicode_buffer(size.value + 1)
    if u.GetRawInputDeviceInfoW(handle, RIDI_DEVICENAME, buffer, ctypes.byref(size)) in (0, 0xFFFFFFFF):
        return ""
    return buffer.value


def _keyboards():
    """{device handle: device name} of every keyboard Windows sees now."""
    u, count = _api(), wintypes.UINT(0)
    size = ctypes.sizeof(RAWINPUTDEVICELIST)
    if u.GetRawInputDeviceList(None, ctypes.byref(count), size) == 0xFFFFFFFF:
        raise OSError("Windows wouldn't list the keyboards")
    items = (RAWINPUTDEVICELIST * max(count.value, 1))()
    got = u.GetRawInputDeviceList(items, ctypes.byref(count), size)
    if got == 0xFFFFFFFF:
        raise OSError("Windows wouldn't list the keyboards")
    found = {}
    for item in items[:got]:
        if item.dwType == RIM_TYPEKEYBOARD:
            name = _device_name(item.hDevice)
            if name:
                found[item.hDevice] = name
    return found


def _spec(name):
    vendor, product = parse_ids(name)
    return {"vendor": vendor, "product": product, "name": name}


def list_devices():
    """[(keyboard number, vendor, product, device name)] of every keyboard."""
    return [(f"keyboard {n}", *(parse_ids(name) or ("????", "????")), name)
            for n, name in enumerate(_keyboards().values(), 1)]


# ---------------------------------------------------------------- deciding about each key

class KeyRouter:
    """What happens to each key, without any Windows calls (so tests can drive it).

    raw() gets every key's Raw Input: the numpad's keys go to the service, and the
    keyboard each numpad-type key last came from is remembered. should_block() answers
    numpadhook.dll's question, which comes after that key's Raw Input."""

    def __init__(self, is_numpad, grab, emit):
        self.is_numpad = is_numpad  # device handle -> True for the numpad
        self.grab, self.emit = grab, emit
        self.repeats = RepeatFilter()
        self.source = {}      # (scan code, released?) -> (from the numpad?, when)
        self.unknown = set()  # codes the numpad sent that aren't numpad keys (logged once each)
        self.extra_ids = set()  # keys added in Learn mode ("SC_0F"...): these are the numpad's too
        self.learning = False   # Learn mode: report any key the numpad sends, so it can be added

    def raw(self, device, scan, e0, up, now):
        key = KEY_CODES.get((scan, e0))
        extra = False
        if key is None and (scan, e0) not in IGNORED:
            ident = keys.scancode_id(scan, e0)
            if ident in self.extra_ids or (self.learning and scan not in NUMPAD_SCANS):
                key, extra = ident, True
        if scan not in NUMPAD_SCANS and not extra:
            if device and not up and (scan, e0) not in self.unknown and self.is_numpad(device):
                self.unknown.add((scan, e0))
                log.warning("the numpad sent a key that isn't a numpad key (scan code %#x%s); it types as usual",
                            scan, ", E0" if e0 else "")
            return
        # device 0: a key sent by a program (SendInput), e.g. one of our own actions: never the numpad
        from_numpad = bool(device) and self.is_numpad(device)
        self.source[(scan, up)] = (from_numpad, now)
        if from_numpad and key and self.repeats.passes(key, not up, now):
            self.emit((key, not up))

    def knows(self, scan, up, now):
        """Raw Input for this key (which keyboard it came from) has already arrived."""
        _, when = self.source.get((scan, up), (False, -FRESH - 1.0))
        return now - when <= FRESH

    def should_block(self, scan, up, now):
        if not self.grab:
            return False
        from_numpad, when = self.source.get((scan, up), (False, 0.0))
        return from_numpad and now - when <= FRESH


def _query_key(wparam, lparam):
    """(scan code, released?) from a WH_KEYBOARD hook's lParam (keystroke message flags)."""
    return (lparam >> 16) & 0xFF, bool((lparam >> 31) & 1)


def _read_raw(lparam):
    """(device handle, scan code, E0?, released?, extra info, virtual key) of a WM_INPUT keyboard message, or None."""
    data, size = RAWINPUT(), wintypes.UINT(ctypes.sizeof(RAWINPUT))
    if _api().GetRawInputData(lparam, RID_INPUT, ctypes.byref(data), ctypes.byref(size),
                              ctypes.sizeof(RAWINPUTHEADER)) in (0, 0xFFFFFFFF):
        return None
    if data.header.dwType != RIM_TYPEKEYBOARD:
        return None
    k = data.keyboard
    return data.header.hDevice or 0, k.MakeCode, bool(k.Flags & RI_KEY_E0), bool(k.Flags & RI_KEY_BREAK), \
        k.ExtraInformation, k.VKey


# ---------------------------------------------------------------- the window and the hook

# Windows gives a process one Raw Input window for keyboards, so while the numpad is open,
# detect_device listens through its window instead of opening a second one.
_shared_lock = threading.Lock()
_numpad_listener = None   # the open numpad's _Listener
_observers = []           # more on_raw callbacks run by it
_windows = {}             # window handle -> its _Listener (one window procedure serves them all)
_class_registered = False


def _window_proc(hwnd, message, wparam, lparam):
    listener = _windows.get(hwnd)
    if listener is not None:
        try:
            handled = listener.handle(hwnd, message, wparam, lparam)
            if handled is not None:
                return handled
        except Exception:  # an exception must never reach Windows (or leave an app waiting)
            log.exception("input window")
            if message == QUERY_MESSAGE:
                return 0
    return _api().DefWindowProcW(hwnd, message, wparam, lparam)


_WINDOW_PROC = WNDPROC(_window_proc)  # kept alive for as long as the class exists


def _register_class():
    global _class_registered
    if _class_registered:
        return
    wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=_WINDOW_PROC,
                     hInstance=_kernel().GetModuleHandleW(None), lpszClassName=SERVER_CLASS)
    if not _api().RegisterClassExW(ctypes.byref(wc)) and ctypes.get_last_error() != ERROR_CLASS_ALREADY_EXISTS:
        raise OSError(f"couldn't register the input window (error {ctypes.get_last_error()})")
    _class_registered = True


class _Listener:
    """A hidden window receiving every keyboard's Raw Input, plus (with a router) the hook DLL.

    Everything runs on the thread that calls run(): Windows delivers Raw Input and the
    DLL's questions to the window's thread while it waits for messages."""

    def __init__(self, on_raw, on_tick, router=None, everything=False, lowlevel=False, probe=None):
        self.on_raw, self.on_tick, self.router = on_raw, on_tick, router
        self.everything = everything  # on_raw also gets the extra info and virtual key (the --all test)
        self.lowlevel = lowlevel      # block with a WH_KEYBOARD_LL hook instead of the DLL
        self.probe = probe            # --ll-probe: a callback(key info), and the hook never blocks
        self.thread_id = None
        self.stopped = threading.Event()
        self.hwnd = None
        self.ll_hook = None
        self.ll_proc = None           # kept alive while hooked
        self.ll_block_injected = False  # tests only: SendInput keys count as the numpad's (real ones never are)
        self.ll_stats = {"known": 0, "late": 0, "blocked": 0}
        self.raw_seen = self.ll_seen = 0  # numpad-type keys that arrived by Raw Input / reached the hook
        self.ll_behind_since = None
        self.ll_warned = False

    def _raw(self, lparam):
        raw = _read_raw(lparam)
        if raw is None:
            return
        device, scan, e0, up = raw[:4]
        if self.lowlevel and scan in NUMPAD_SCANS:
            self.raw_seen += 1
        if self.router is not None:
            self.router.raw(device, scan, e0, up, time.monotonic())
            if device:
                with _shared_lock:
                    observers = list(_observers)
                for observer in observers:
                    observer(device, scan, e0, up)
        if (device or self.everything) and self.on_raw(*(raw if self.everything else raw[:4])):
            _api().PostQuitMessage(0)

    def _drain_raw_input(self, hwnd):
        """Handle Raw Input that's waiting (the DLL's question can arrive before it's been read)."""
        u, msg = _api(), wintypes.MSG()
        while u.PeekMessageW(ctypes.byref(msg), hwnd, WM_INPUT, WM_INPUT, PM_REMOVE):
            self._raw(msg.lParam)
            u.DefWindowProcW(hwnd, WM_INPUT, msg.wParam, msg.lParam)  # lets Windows clean the message up

    def handle(self, hwnd, message, wparam, lparam):
        """The window procedure for this listener's window; None = Windows' default handling."""
        if message == WM_INPUT:
            self._raw(lparam)
            return None  # DefWindowProc cleans the Raw Input up
        if message == QUERY_MESSAGE:
            if self.router is None:
                return 0
            self._drain_raw_input(hwnd)
            scan, up = _query_key(wparam, lparam)
            return 1 if self.router.should_block(scan, up, time.monotonic()) else 0
        if message == WM_TIMER:
            now = time.monotonic()
            if self.lowlevel:
                self._watch_ll_hook(now)
                if self.ll_stats["known"] + self.ll_stats["late"] >= LL_MIN_SAMPLE:
                    self._report_ll()
            if self.on_tick(time.monotonic()):
                _api().PostQuitMessage(0)
            return 0
        return None

    def _ll_callback(self, code, wparam, lparam):
        """The WH_KEYBOARD_LL hook: runs on this thread while it waits for messages. Never raises into Windows."""
        try:
            if code == 0:  # HC_ACTION
                info = KBDLLHOOKSTRUCT.from_address(lparam)
                scan, up = info.scanCode, bool(info.flags & LLKHF_UP)
                if scan in NUMPAD_SCANS:
                    self.ll_seen += 1
                    # Our own actions (SendInput) are never the numpad's; a probe never blocks.
                    if self.router is not None and (self.probe or self.ll_block_injected or not info.flags & LLKHF_INJECTED):
                        self._drain_raw_input(self.hwnd)
                        now = time.monotonic()
                        known = self.router.knows(scan, up, now)
                        self.ll_stats["known" if known else "late"] += 1
                        block = known and not self.probe and self.router.should_block(scan, up, now)
                        if self.probe:
                            self.probe(scan, up, known, self.router.source.get((scan, up), (False, 0.0))[0] if known else None)
                        if block:
                            self.ll_stats["blocked"] += 1
                            return 1
        except Exception:
            log.exception("low-level keyboard hook")
        return _api().CallNextHookEx(None, code, wparam, lparam)

    def _install_ll_hook(self):
        if self.ll_hook:
            _api().UnhookWindowsHookEx(self.ll_hook)
            self.ll_hook = None
        self.ll_proc = HOOKPROC(self._ll_callback)
        hook = _api().SetWindowsHookExW(WH_KEYBOARD_LL, ctypes.cast(self.ll_proc, ctypes.c_void_p).value,
                                        _kernel().GetModuleHandleW(None), 0)
        if not hook:
            raise OSError(f"Windows refused the low-level keyboard hook (error {ctypes.get_last_error()})")
        self.ll_hook = hook
        return hook

    def _watch_ll_hook(self, now):
        """Windows drops a low-level hook that answers too slowly, without telling anyone. If keys keep
        arriving by Raw Input but the hook hears nothing, put it back (and say so once)."""
        if not self.ll_hook or self.probe:
            return
        behind = self.raw_seen - self.ll_seen
        if behind <= 0:
            self.ll_behind_since = None
            return
        if self.ll_behind_since is None:
            self.ll_behind_since = now
        elif now - self.ll_behind_since > LL_STALE_SECONDS:
            log.warning("the low-level keyboard hook stopped hearing keys (Windows removes a hook that answers too slowly): "
                        "installing it again")
            self.ll_seen = self.raw_seen
            self.ll_behind_since = None
            self._install_ll_hook()

    def _report_ll(self, final=False):
        """Warn once if the low-level hook is doing badly; with final=True also say how it did overall."""
        known, late = self.ll_stats["known"], self.ll_stats["late"]
        total = known + late
        if total >= LL_MIN_SAMPLE and known / total < LL_GOOD_SHARE:
            if self.ll_warned:
                return
            self.ll_warned = True
            if IN_GAME:
                log.warning("low-level hook during a game: the keyboard of a key was known in time for only %d of %d numpad-type "
                            "keys, so the others type into the game (the hook DLL stays out of games; \"game_blocking\": \"off\" "
                            "lets every key through)", known, total)
                return
            log.warning("low-level hook: the keyboard of a key was known in time for only %d of %d numpad-type keys, so the others "
                        "type as usual; set \"windows_blocking\": \"dll\" in config.json to go back to the DLL", known, total)
        elif final and total:
            log.info("low-level hook: keyboard known in time for %d of %d numpad-type keys, %d blocked", known, total, self.ll_stats["blocked"])

    def _install_hook(self):
        if not DLL_PATH.exists():
            raise OSError(f"{DLL_PATH.name} is missing next to {Path(__file__).name} (reinstall NumpadControl)")
        if struct.calcsize("P") != 8:
            raise OSError("this needs 64-bit Python")
        dll = ctypes.WinDLL(str(DLL_PATH))
        proc = _kernel().GetProcAddress(dll._handle, b"KeyboardProc")
        if not proc:
            raise OSError(f"{DLL_PATH.name} has no KeyboardProc")
        hook = _api().SetWindowsHookExW(WH_KEYBOARD, proc, dll._handle, 0)
        if not hook:
            raise OSError(f"Windows refused the keyboard hook (error {ctypes.get_last_error()})")
        self._dll = dll  # stays loaded while hooked
        return hook

    def run(self):
        global _numpad_listener
        u = _api()
        _register_class()
        hwnd = u.CreateWindowExW(WS_EX_TOOLWINDOW, SERVER_CLASS, "numpad-control", WS_POPUP, 0, 0, 0, 0,
                                 None, None, _kernel().GetModuleHandleW(None), None)
        self.thread_id = _kernel().GetCurrentThreadId()  # (now it has a message queue)
        hook = None
        try:
            if self.stopped.is_set():  # stop() came before there was a thread to tell
                return
            if not hwnd:
                raise OSError(f"couldn't create the input window (error {ctypes.get_last_error()})")
            _windows[hwnd] = self
            device = RAWINPUTDEVICE(0x01, 0x06, RIDEV_INPUTSINK, hwnd)  # generic desktop / keyboard
            if not u.RegisterRawInputDevices(ctypes.byref(device), 1, ctypes.sizeof(device)):
                raise OSError(f"Windows refused Raw Input (error {ctypes.get_last_error()})")
            self.hwnd = hwnd
            if self.router is not None and (self.router.grab or self.probe) and self.lowlevel:
                self._install_ll_hook()
            elif self.router is not None and self.router.grab:
                hook = self._install_hook()
            u.SetTimer(hwnd, 1, TICK_MS, None)
            if self.router is not None:
                with _shared_lock:
                    _numpad_listener = self
            msg = wintypes.MSG()
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                u.DispatchMessageW(ctypes.byref(msg))
        finally:
            with _shared_lock:
                if _numpad_listener is self:
                    _numpad_listener = None
            if hook:
                u.UnhookWindowsHookEx(hook)
            if self.ll_hook:
                u.UnhookWindowsHookEx(self.ll_hook)
                self.ll_hook = None
                self._report_ll(final=True)
            if hwnd:
                _windows.pop(hwnd, None)
                u.DestroyWindow(hwnd)

    def stop(self):
        self.stopped.set()
        if self.thread_id is not None:
            _api().PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)


def detect_device(timeout=15):
    """Wait for a numpad key on any keyboard and return that keyboard's spec (or None).

    Only Raw Input is used here, so every key types as usual (a key on the open numpad
    still goes to the service as well)."""
    deadline, found = time.monotonic() + timeout, []
    done = threading.Event()

    def on_raw(device, scan, e0, up):
        if found or up or (scan, e0) not in KEY_CODES:
            return bool(found)
        name = _device_name(device)
        if parse_ids(name):
            found.append(_spec(name))
            done.set()
            return True
        return False

    with _shared_lock:
        shared = _numpad_listener is not None
        if shared:
            _observers.append(on_raw)
    if shared:
        try:
            done.wait(timeout)
        finally:
            with _shared_lock:
                _observers.remove(on_raw)
    else:
        _Listener(on_raw, lambda now: now >= deadline).run()
    return found[0] if found else None


class Numpad:
    """The numpad's keyboard devices (one numpad can show up as several)."""

    def __init__(self, wanted, devices, grab):
        self.wanted, self.devices, self.grab = wanted, devices, grab  # devices: {handle: name}
        self._known = {}  # device handle -> is it the numpad? (from its name, looked up once)
        self._listener = None
        self._extra = (set(), False)

    @property
    def names(self):
        return list(self.devices.values())

    @property
    def spec(self):
        return _spec(min(self.devices.values(), key=len))

    def _is_numpad(self, device):
        if device not in self._known:
            self._known[device] = parse_ids(_device_name(device)) == self.wanted
        return self._known[device]

    def set_extra_keys(self, ids, learning):
        """The keys added in Learn mode, and whether Learn mode is on (the service tells us when either changes)."""
        self._extra = (set(ids), bool(learning))
        router = getattr(self._listener, "router", None)
        if router is not None:
            router.extra_ids, router.learning = self._extra

    def _present(self):
        """Look the numpad up again (a replugged numpad comes back with new handles)."""
        devices = {h: name for h, name in _keyboards().items() if parse_ids(name) == self.wanted}
        if devices:
            self.devices = devices
            self._known = {h: True for h in devices}
        return bool(devices)

    def _listen(self, emit):
        """The _Listener for events(): emit((key, down)), or emit(error) when the numpad goes."""
        state = {"next_check": time.monotonic() + PRESENCE_CHECK_SECONDS, "misses": 0}
        router = KeyRouter(self._is_numpad, self.grab, emit)
        router.extra_ids, router.learning = self._extra

        def on_tick(now):
            if now >= state["next_check"]:
                state["next_check"] = now + PRESENCE_CHECK_SECONDS
                state["misses"] = 0 if self._present() else state["misses"] + 1
                if state["misses"] >= PRESENCE_MISSES:
                    emit(OSError("the numpad was unplugged"))
                    return True
            return False

        return _Listener(lambda *raw: False, on_tick, router, lowlevel=BLOCKING == "lowlevel")

    def _read(self, listener, emit):
        """Reader thread: the window, the hook and the message loop."""
        try:
            listener.run()
        except OSError as e:  # Windows refused something; the service logs it and tries again later
            emit(OSError(f"the numpad reader failed: {e}"))
        except Exception as e:  # never die silently: the service would wait for keys forever
            log.exception("numpad reader stopped")
            emit(OSError(f"the numpad reader failed: {e}"))

    async def events(self):
        """Yield (key name, pressed) until the numpad goes away (then raises OSError)."""
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()

        def emit(item):
            loop.call_soon_threadsafe(queue.put_nowait, item)
        self._listener = self._listen(emit)
        threading.Thread(target=self._read, args=(self._listener, emit), daemon=True).start()
        try:
            while True:
                item = await queue.get()
                if isinstance(item, Exception):
                    raise item
                yield item
        finally:
            self.close()

    def close(self):
        if self._listener is not None:
            self._listener.stop()


def open_numpad(spec, grab):
    """The numpad's keyboard devices (by vendor/product ID); None if it isn't there.

    Nothing is hooked until events() runs."""
    wanted = (spec["vendor"].lower(), spec["product"].lower())
    devices = {h: name for h, name in _keyboards().items() if parse_ids(name) == wanted}
    return Numpad(wanted, devices, grab) if devices else None


def _ll_probe(spec, seconds=40):
    """--ll-probe: for each numpad-type key, was its keyboard already known when the low-level hook ran?
    The hook only watches here: nothing is blocked, every key types as usual."""
    wanted = (spec["vendor"].lower(), spec["product"].lower())
    cache = {}

    def is_numpad(device):
        if device not in cache:
            cache[device] = parse_ids(_device_name(device)) == wanted
        return cache[device]

    names = {code: name for (code, e0), name in KEY_CODES.items()}
    results = []

    def show(scan, up, known, from_numpad):
        results.append(known)
        who = "numpad" if from_numpad else ("other keyboard" if known else "?")
        print(f"  {names.get(scan, hex(scan)):<10} {'up  ' if up else 'down'}  {who:<15} "
              f"{'Raw Input was already there' if known else 'Raw Input came LATE'}", flush=True)

    deadline = time.monotonic() + seconds
    router = KeyRouter(is_numpad, False, lambda item: None)
    print(f"\nLow-level hook probe for {seconds} s. Press numpad keys, and the same keys on your main keyboard's "
          "number pad if it has one. Nothing is blocked. Ctrl+C stops.\n", flush=True)
    try:
        _Listener(lambda *raw: False, lambda now: now >= deadline, router, lowlevel=True, probe=show).run()
    except KeyboardInterrupt:
        pass
    total = len(results)
    if not total:
        print("\nNo numpad-type key was pressed.")
        return
    share = sum(results) / total
    print(f"\nRaw Input was already there for {sum(results)} of {total} keys ({share:.0%}).")
    print("Promising: the low-level hook can tell the keyboards apart. Try \"windows_blocking\": \"lowlevel\"." if share >= LL_GOOD_SHARE
          else "Not reliable here: keep the default DLL (\"windows_blocking\": \"dll\").")


def _show_everything(spec):
    """--all: every key from every keyboard, exactly as Windows reports it (nothing is swallowed)."""
    import re
    wanted = (spec["vendor"].lower(), spec["product"].lower())
    names = {}

    def show_raw(device, scan, e0, up, extra, vkey):
        if device not in names:
            name = _device_name(device) if device else "(sent by a program)"
            part = "".join(re.findall(r"&(MI_\w\w|Col\w\w)", name, re.I))
            names[device] = f"{'NUMPAD ' if parse_ids(name) == wanted else 'other  '}{part or name[:40]}"
        key = KEY_CODES.get((scan, e0), "(not a numpad key)")
        print(f"  {names[device]:<22} scan {scan:#04x}{' E0' if e0 else '   '} vkey {vkey:#04x}  "
              f"{'up  ' if up else 'down'}  -> {key}", flush=True)
        return False

    print("\nRaw Input is on. Press keys (numpad and main keyboard); everything types as usual. "
          "Ctrl+C stops.\n", flush=True)
    _Listener(show_raw, lambda now: False, everything=True).run()


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from numpadctl import config

    spec = config.load()["device"]
    print("Keyboards:", *[f"  {n}: {name}" for n, _, _, name in list_devices()], sep="\n", flush=True)
    if "--ll-probe" in sys.argv:
        _ll_probe(spec)
        sys.exit(0)
    if "--all" in sys.argv:
        try:
            _show_everything(spec)
        except KeyboardInterrupt:
            pass
        sys.exit(0)
    numpad = open_numpad(spec, grab=True)
    if numpad is None:
        sys.exit(f"No keyboard with vendor {spec['vendor']} / product {spec['product']} - is the numpad plugged in?")
    print(f"\nListening to the numpad ({', '.join(numpad.names)}); its keys won't type. Ctrl+C stops.\n", flush=True)

    async def show():
        async for key, down in numpad.events():
            print(f"  {key:<10} {'pressed' if down else 'released'}", flush=True)
    try:
        asyncio.run(show())
    except (KeyboardInterrupt, OSError) as e:
        print(f"\nStopped{': ' + str(e) if isinstance(e, OSError) else ''}")
    finally:
        numpad.close()
