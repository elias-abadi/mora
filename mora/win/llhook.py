"""The low-level keyboard and mouse hook, set directly via ctypes.

Why not the `keyboard` library: it passes neither the injected flag nor
dwExtraInfo to callbacks. The input protocol needs both: our own events carry
a marker and are not processed again by the hook - no time window, no
guessing.

The hook callback does constant work per event: read the structure, read the
modifier state, put it into the queue, decide whether the event is
swallowed. Everything else is done by the worker thread (hook.py).
"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Optional

log = logging.getLogger(__name__)

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
LLKHF_EXTENDED = 0x01
LLKHF_INJECTED = 0x10
LLKHF_ALTDOWN = 0x20
LLKHF_UP = 0x80

VK_BACK, VK_TAB, VK_RETURN, VK_SHIFT, VK_CONTROL, VK_MENU, VK_CAPITAL = 0x08, 0x09, 0x0D, 0x10, 0x11, 0x12, 0x14
VK_LWIN, VK_RWIN = 0x5B, 0x5C
VK_LEFT, VK_RIGHT, VK_HOME, VK_END = 0x25, 0x27, 0x24, 0x23
VK_LSHIFT, VK_RSHIFT, VK_LCONTROL, VK_RCONTROL, VK_LMENU, VK_RMENU = 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5
MODIFIER_VKS = frozenset({VK_SHIFT, VK_CONTROL, VK_MENU, VK_CAPITAL, VK_LWIN, VK_RWIN, VK_LSHIFT, VK_RSHIFT,
                          VK_LCONTROL, VK_RCONTROL, VK_LMENU, VK_RMENU})

MARKER = 0x54415353  # "TASS" - marks our own injected input
SCAN_ALTGR_CTRL = 0x21D  # the Ctrl that Windows invents for AltGr


def altgr_companion(vk: int, scan: int, injected: bool, ours: bool) -> bool:
    """Is this Windows' own Ctrl for an INJECTED AltGr?

    On AltGr layouts (German) Windows invents a left Ctrl with scan code 0x21D
    for every VK_RMENU - also for our re-injected one, then with the injected
    flag but WITHOUT our marker. Treating it as a foreign key, swallowing it and
    injecting it late meant Windows never saw its Ctrl and did not release it
    when AltGr was released either - Ctrl got stuck (Ctrl+€ opened a web
    search, then the keyboard seemed locked), and because it was counted as
    pressed, the modifier watch saw nothing. It belongs to our injection: pass it
    through untouched and do not count it. The physical AltGr Ctrl (without
    injected flag) stays a user key.
    """
    return injected and not ours and vk == VK_LCONTROL and scan == SCAN_ALTGR_CTRL


def altgr_ctrl_physical(vk: int, scan: int, injected: bool) -> bool:
    """The companion Ctrl of a REAL AltGr press.

    When AltGr is pressed, Windows reports a Ctrl with scan code 0x21D, but when
    it is released it reports NO Ctrl release - it releases its companion Ctrl
    internally. If the hook swallowed the press and re-injected it as an
    ordinary Ctrl (scan code 0x1D), nobody released it: Ctrl stayed down until
    the user pressed the real Ctrl. So the hook delivers the release itself
    (LowLevelHook._altgr_ctrl_open).
    """
    return not injected and vk == VK_LCONTROL and scan == SCAN_ALTGR_CTRL

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong
LRESULT = ctypes.c_ssize_t


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, ctypes.c_void_p, wintypes.DWORD]
user32.CallNextHookEx.restype = LRESULT
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
user32.GetAsyncKeyState.restype = wintypes.SHORT
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetKeyState.restype = wintypes.SHORT
user32.GetKeyState.argtypes = [ctypes.c_int]
user32.keybd_event.restype = None
user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ULONG_PTR]
KEYEVENTF_KEYUP = 0x0002
user32.PostThreadMessageW.argtypes =[wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
kernel32.GetModuleHandleW.restype = ctypes.c_void_p
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetCurrentThreadId.restype = wintypes.DWORD


@dataclass(slots=True)
class KeyEvent:
    # Deliberately not frozen: a frozen dataclass sets every field through
    # object.__setattr__, and this type is created in the hook callback, where
    # every microsecond counts.
    vk: int
    scan: int
    down: bool
    extended: bool
    shift: bool
    ctrl: bool
    alt: bool
    win: bool
    caps: bool
    time_ms: int
    injected: bool = False
    ours: bool = False
    epoch: int = -1
    offer: object = None
    target: int = 0
    cursor_epoch: int = 0
    delivered: bool = False
    private: bool = False
    at: float = 0.0             # perf_counter when the pipeline took it (mora/feel.py)

    @property
    def is_modifier(self) -> bool:
        return self.vk in MODIFIER_VKS


@dataclass(slots=True)
class MouseEvent:
    time_ms: int
    x: int = 0
    y: int = 0


class LowLevelHook:
    """Starts a thread with a message loop and installs the keyboard and mouse hook
    there. `on_key(event) -> bool` decides in the callback whether the event is
    swallowed (True). Own events (marker) are never reported and never
    swallowed.
    """

    def __init__(self, on_key: Callable[[KeyEvent], bool],
                 on_mouse: Optional[Callable[[MouseEvent], None]] = None) -> None:
        self.on_key = on_key
        self.on_mouse = on_mouse
        self._thread: Optional[threading.Thread] = None
        self._thread_id = 0
        self._hk = None
        self._hm = None
        self._ready = threading.Event()
        self.error: Optional[str] = None
        self.events_seen = 0
        self.own_seen = 0          # own injections that passed through the hook
        self.altgr_companion = 0   # Windows' Ctrl companion for injected AltGr passes through.
        self.altgr_ctrl_up = 0    # synthesized release of the companion Ctrl
        self._altgr_ctrl_open = False  # companion Ctrl swallowed, its release is still missing
        self.callback_ns_max = 0
        self.passthrough = False       # emergency brake: swallow nothing more
        self._keep = None              # keeps ctypes from freeing the callbacks
        # Modifier state from the events themselves, in order: the physical Shift key
        # is still in the queue when the letter arrives - GetAsyncKeyState would only
        # see it after re-injection.
        self._down: set = set()
        self._inherited: set = set()      # taken over at start, not yet confirmed
        self._inherited_since = 0.0
        self.physical_at = 0.0         # monotonic: last foreign key event

    # For this long a modifier taken over from the system at start counts as held
    # without an event of its own. A modifier that is really held reports itself
    # through key repeat (delay at most 1 s).
    INHERITED_S = 1.5

    def physically_down(self, vks) -> bool:
        """Is the user holding one of these keys (according to the event sequence)?"""
        if self._inherited and time.monotonic() - self._inherited_since >= self.INHERITED_S:
            # If Ctrl was already stuck at start (for example after quiet mode, where
            # there is neither hook nor watch), it counted as held until the next real
            # release - the watch never saw a difference.
            self._down -= self._inherited
            self._inherited = set()
        return bool(self._down & set(vks))

    def start(self) -> bool:
        # What the user already holds at start (for example the shortcut that ends
        # quiet mode) is otherwise unknown to the hook - the modifier watch would
        # consider it stuck. Only side-specific codes: the hook reports their release;
        # a generic code (VK_CONTROL) would stay forever. Only provisional: confirmed
        # by an event of the key itself.
        self._down = {vk for vk in (VK_LSHIFT, VK_RSHIFT, VK_LCONTROL, VK_RCONTROL,
                                    VK_LMENU, VK_RMENU, VK_LWIN, VK_RWIN)
                      if user32.GetAsyncKeyState(vk) & 0x8000}
        self._inherited = set(self._down)
        self._inherited_since = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="llhook", daemon=True)
        self._thread.start()
        self._ready.wait(3.0)
        return self._hk is not None

    def stop(self, timeout: float = 1.0) -> None:
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, float(timeout)))

    def _altgr_ctrl_sequence(self, ev: KeyEvent, swallow: bool) -> None:
        """After deciding about a foreign event: track the companion Ctrl."""
        if ev.down and altgr_ctrl_physical(ev.vk, ev.scan, ev.injected):
            self._altgr_ctrl_open = bool(swallow)
        elif (not ev.down and ev.vk == VK_RMENU and not ev.injected
              and self._altgr_ctrl_open):
            self._altgr_ctrl_deliver(ev)

    def _altgr_ctrl_deliver(self, altgr_released: KeyEvent) -> None:
        """In the hook callback of the AltGr release: the missing Ctrl release.

        It takes the same path as a user key - swallowed, it lands in the queue
        behind the AltGr release; passed through, we inject it immediately (behind
        the current event).
        """
        self._altgr_ctrl_open = False
        self._down.discard(VK_LCONTROL)
        d = self._down
        ev = KeyEvent(
            vk=VK_LCONTROL, scan=SCAN_ALTGR_CTRL, down=False, extended=False,
            shift=bool(d & {VK_SHIFT, VK_LSHIFT, VK_RSHIFT}),
            ctrl=bool(d & {VK_CONTROL, VK_RCONTROL}),
            alt=bool(d & {VK_MENU, VK_LMENU}),
            win=bool(d & {VK_LWIN, VK_RWIN}),
            caps=altgr_released.caps, time_ms=altgr_released.time_ms,
        )
        self.altgr_ctrl_up += 1
        if not self.on_key(ev):
            user32.keybd_event(VK_LCONTROL, SCAN_ALTGR_CTRL & 0xFF, KEYEVENTF_KEYUP, MARKER)

    def _run(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()

        def kb_proc(n_code: int, w_param: int, l_param: int) -> int:
            if n_code == 0:
                t0 = time.perf_counter_ns()
                try:
                    st = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    injected = bool(st.flags & LLKHF_INJECTED)
                    ours = injected and st.dwExtraInfo == MARKER
                    if ours:
                        self.own_seen += 1
                    elif altgr_companion(st.vkCode, st.scanCode, injected, ours):
                        self.altgr_companion += 1
                        return user32.CallNextHookEx(self._hk, n_code, w_param, l_param)
                    else:
                        # Also when passing through: the modifier watch (hook.py) compares this state
                        # with the system's.
                        self.physical_at = time.monotonic()
                        if st.vkCode in MODIFIER_VKS:
                            self._inherited.discard(st.vkCode)
                            if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                                self._down.add(st.vkCode)
                            else:
                                self._down.discard(st.vkCode)
                    if not ours and not self.passthrough:
                        down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
                        vk = st.vkCode
                        d = self._down
                        ev = KeyEvent(
                            vk=vk, scan=st.scanCode, down=down,
                            extended=bool(st.flags & LLKHF_EXTENDED),
                            shift=bool(d & {VK_SHIFT, VK_LSHIFT, VK_RSHIFT}),
                            ctrl=bool(d & {VK_CONTROL, VK_LCONTROL, VK_RCONTROL}),
                            alt=bool(st.flags & LLKHF_ALTDOWN) or bool(d & {VK_MENU, VK_LMENU, VK_RMENU}),
                            win=bool(d & {VK_LWIN, VK_RWIN}),
                            caps=bool(user32.GetKeyState(VK_CAPITAL) & 1),
                            time_ms=st.time, injected=injected, ours=False,
                        )
                        self.events_seen += 1
                        swallow = self.on_key(ev)
                        self._altgr_ctrl_sequence(ev, swallow)
                        dt = time.perf_counter_ns() - t0
                        if dt > self.callback_ns_max:
                            self.callback_ns_max = dt
                        if swallow:
                            return 1
                except Exception:
                    log.exception("Hook-Callback")
            return user32.CallNextHookEx(self._hk, n_code, w_param, l_param)

        def ms_proc(n_code: int, w_param: int, l_param: int) -> int:
            if n_code == 0 and w_param in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN) and self.on_mouse:
                try:
                    st = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    if st.dwExtraInfo != MARKER:
                        self.on_mouse(MouseEvent(time_ms=st.time, x=st.pt.x, y=st.pt.y))
                except Exception:
                    log.exception("Maus-Callback")
            return user32.CallNextHookEx(self._hm, n_code, w_param, l_param)

        self._keep = (HOOKPROC(kb_proc), HOOKPROC(ms_proc))
        hmod = kernel32.GetModuleHandleW(None)
        self._hk = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._keep[0], hmod, 0)
        if not self._hk:
            self.error = f"SetWindowsHookEx fehlgeschlagen: {ctypes.get_last_error()}"
            self._ready.set()
            return
        if self.on_mouse is not None:
            self._hm = user32.SetWindowsHookExW(WH_MOUSE_LL, self._keep[1], hmod, 0)
        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        if self._hk:
            user32.UnhookWindowsHookEx(self._hk)
        if self._hm:
            user32.UnhookWindowsHookEx(self._hm)


# ---------------------------------------------------------------------------
# Character from key + state (in the worker thread, not in the hook)
# ---------------------------------------------------------------------------

user32.ToUnicodeEx.restype = ctypes.c_int
user32.ToUnicodeEx.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_ubyte),
                               ctypes.c_wchar_p, ctypes.c_int, wintypes.UINT, ctypes.c_void_p]
user32.GetKeyboardLayout.restype = ctypes.c_void_p
user32.GetKeyboardLayout.argtypes = [wintypes.DWORD]
user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]


def translate(ev: KeyEvent) -> Optional[str]:
    """Which character does this key produce in the target app? Via ToUnicodeEx
    with the layout of the foreground window, without changing the keyboard
    state (flag 4, so dead keys are not swallowed). None = no character.
    """
    state = (ctypes.c_ubyte * 256)()
    if ev.shift:
        state[VK_SHIFT] = 0x80
    if ev.ctrl:
        state[VK_CONTROL] = 0x80
    if ev.alt:
        state[VK_MENU] = 0x80
    if ev.caps:
        state[VK_CAPITAL] = 0x01
    layout = None
    try:
        fg = user32.GetForegroundWindow()
        if fg:
            tid = user32.GetWindowThreadProcessId(fg, None)
            layout = user32.GetKeyboardLayout(tid)
    except Exception:
        layout = None
    buf = ctypes.create_unicode_buffer(8)
    n = user32.ToUnicodeEx(ev.vk, ev.scan, state, buf, 8, 0x4, layout)
    if n <= 0:
        return None
    ch = buf.value[:n]
    if len(ch) != 1 or ord(ch) < 32:
        return None
    return ch


def is_altgr(ev: KeyEvent) -> bool:
    """Is the user holding AltGr - or really Ctrl+Alt?

    Windows reports AltGr as Ctrl+Alt: there is no bit of its own for it. On the
    German keyboard AltGr+Q is '@', AltGr+E is '€'. Not telling them apart takes
    the user's characters away - or worse, triggers a shortcut on every '@'.

    Distinguishing by "left or right Alt" would be wrong, because the layout
    decides which key carries which character: on US English AltGr+Q produces
    nothing and Ctrl+Alt+Q is a free shortcut. So ask the layout itself: if a
    printable character comes out, the key belongs to the user.
    """
    return bool(ev.ctrl and ev.alt) and translate(ev) is not None


# ---------------------------------------------------------------------------
# Character -> key (the other direction, for injection)
# ---------------------------------------------------------------------------

user32.VkKeyScanExW.restype = ctypes.c_short
user32.VkKeyScanExW.argtypes = [ctypes.c_wchar, ctypes.c_void_p]
user32.VkKeyScanW.restype = ctypes.c_short
user32.MapVirtualKeyExW.restype = ctypes.c_uint
user32.MapVirtualKeyExW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
user32.MapVirtualKeyW.restype = ctypes.c_uint
user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]


def foreground_layout() -> Optional[int]:
    """Tastaturbelegung des Vordergrundfensters (None = unbekannt)."""
    try:
        fg = user32.GetForegroundWindow()
        if not fg:
            return None
        tid = user32.GetWindowThreadProcessId(fg, None)
        return user32.GetKeyboardLayout(tid)
    except Exception:
        return None


def scan_of(vk: int, layout: Optional[int] = None) -> int:
    if layout:
        return int(user32.MapVirtualKeyExW(vk, 0, layout))
    return int(user32.MapVirtualKeyW(vk, 0))


def _produces(vk: int, scan: int, shift: bool, caps: bool, layout: Optional[int]) -> Optional[str]:
    """Which character does this key produce in this state? (without changing state)"""
    state = (ctypes.c_ubyte * 256)()
    if shift:
        state[VK_SHIFT] = 0x80
    if caps:
        state[VK_CAPITAL] = 0x01
    buf = ctypes.create_unicode_buffer(8)
    n = user32.ToUnicodeEx(vk, scan, state, buf, 8, 0x4, layout)
    return buf.value[:1] if n == 1 else None


_KEY_CACHE: dict[tuple, Optional[tuple[int, int, bool]]] = {}


def key_for_char(ch: str, layout: Optional[int] = None, caps: bool = False) -> Optional[tuple[int, int, bool]]:
    """Which key produces exactly this character? -> (vk, scan, shift) or None.

    None means: no simple key (dead key, AltGr, foreign alphabet) - only the
    Unicode packet remains. The cross-check with ToUnicodeEx is essential: it
    rules out dead keys and accounts for Caps Lock, which VkKeyScan does not
    know.
    """
    if len(ch) != 1:
        return None
    key = (ch, layout, caps)
    if key in _KEY_CACHE:
        return _KEY_CACHE[key]
    result: Optional[tuple[int, int, bool]] = None
    code = user32.VkKeyScanExW(ch, layout) if layout else user32.VkKeyScanW(ord(ch))
    if code != -1:
        vk, state = code & 0xFF, (code >> 8) & 0xFF
        if vk and not state & ~1:           # neither Ctrl nor Alt (AltGr) needed
            scan = scan_of(vk, layout)
            if scan:
                wanted = bool(state & 1)
                for shift in (wanted, not wanted):
                    if _produces(vk, scan, shift, caps, layout) == ch:
                        result = (vk, scan, shift)
                        break
    _KEY_CACHE[key] = result
    return result


def caps_on() -> bool:
    return bool(user32.GetKeyState(VK_CAPITAL) & 1)


def modifier_held(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)
