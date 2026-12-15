"""Input for the Windows agent backend: foreground SendInput, background PostMessage.

Two ways to act on a window:

- foreground (the default): raise the window, then SendInput. The pointer moves
  and keys go to the focused control. Works with every app.
- background: PostMessage to the window, no pointer movement and no focus
  change. Classic Win32 controls (edit boxes, buttons) honour it; some modern
  apps ignore posted messages. Use it when the agent must not steal the
  foreground, and fall back to foreground when the screen does not change.

Every coordinate here is a WINDOW pixel: the same space as the window shot
(origin = the window rectangle top-left), not the client area.
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

from ..act.keys import parse_combo
from .windows import Window, focus_window

_IS_WIN = sys.platform == "win32"

if _IS_WIN:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ScreenToClient.restype = wintypes.BOOL
    user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    user32.MapVirtualKeyW.restype = wintypes.UINT
else:  # pragma: no cover - Windows only
    user32 = None

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_CHAR = 0x0102
WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x020A, 0x020E

MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002
MK_MBUTTON = 0x0010

_BUTTONS = {
    "left": (WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON),
    "right": (WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON),
    "middle": (WM_MBUTTONDOWN, WM_MBUTTONUP, MK_MBUTTON),
}

_EXTENDED_VKS = {0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0x5B, 0x5C, 0xA3, 0xA5}


def _windows_only() -> None:
    if not _IS_WIN:
        raise OSError("Windows input runs on Windows only")


def _lparam(x: int, y: int) -> int:
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


def client_point(window: Window, x: int, y: int) -> tuple[int, int]:
    """A window pixel (shot space) to the window's client coordinates."""
    _windows_only()
    pt = wintypes.POINT(window.rect[0] + int(x), window.rect[1] + int(y))
    user32.ScreenToClient(window.hwnd, ctypes.byref(pt))
    return int(pt.x), int(pt.y)


# ------------------------------------------------------------ background
def background_click(window: Window, x: int, y: int, button: str = "left", count: int = 1) -> int:
    """Post a click at a window pixel. Returns the number of messages posted."""
    _windows_only()
    if button not in _BUTTONS:
        raise ValueError(f"unknown button {button!r}; use left, right or middle")
    down, up, mk = _BUTTONS[button]
    cx, cy = client_point(window, x, y)
    lp = _lparam(cx, cy)
    posted = 1 if user32.PostMessageW(window.hwnd, WM_MOUSEMOVE, 0, lp) else 0
    for _ in range(max(1, int(count))):
        if user32.PostMessageW(window.hwnd, down, mk, lp):
            posted += 1
        if user32.PostMessageW(window.hwnd, up, 0, lp):
            posted += 1
        time.sleep(0.01)
    return posted


def background_text(hwnd: int, text: str) -> int:
    """Post WM_CHAR for every UTF-16 unit: no clipboard, no keyboard layout."""
    _windows_only()
    raw = text.encode("utf-16-le")
    posted = 0
    for i in range(0, len(raw), 2):
        code = raw[i] | (raw[i + 1] << 8)
        if code == 0x0A:  # a lone LF is Enter to most edit controls
            code = 0x0D
        if user32.PostMessageW(int(hwnd), WM_CHAR, code, 1):
            posted += 1
    return posted


def background_key(hwnd: int, vk: int, up: bool = False) -> bool:
    """Post one virtual-key event to one window handle."""
    _windows_only()
    scan = int(user32.MapVirtualKeyW(int(vk), 0)) & 0xFF
    lparam = 1 | (scan << 16)
    if int(vk) in _EXTENDED_VKS:
        lparam |= 1 << 24
    if up:
        lparam |= (1 << 30) | (1 << 31)
    return bool(user32.PostMessageW(int(hwnd), WM_KEYUP if up else WM_KEYDOWN, int(vk), lparam))


def background_keys(hwnd: int, keys: list[str]) -> int:
    """Post a key combo (canonical names) to one window handle."""
    _windows_only()
    from ..act.windows import VK_NAMES

    def vk(name: str) -> int:
        code = VK_NAMES.get(name)
        if code is None:
            raise ValueError(f"unavailable key on Windows: {name!r}")
        return code

    posted = 0
    for k in keys:
        posted += int(background_key(hwnd, vk(k), False))
    for k in reversed(keys):
        posted += int(background_key(hwnd, vk(k), True))
    return posted


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", wintypes.RECT),
    ]


def focused_child(window: Window) -> int:
    """The control that receives typed input in this window's thread.

    GetGUIThreadInfo reports the thread's focus window even when the window is
    not in the foreground, which is exactly the target for posted WM_CHAR.
    Falls back to the top-level window itself when no child has focus.
    """
    _windows_only()
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(_GUITHREADINFO)]
    user32.GetGUIThreadInfo.restype = wintypes.BOOL
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    tid = user32.GetWindowThreadProcessId(window.hwnd, None)
    info = _GUITHREADINFO()
    info.cbSize = ctypes.sizeof(_GUITHREADINFO)
    if tid and user32.GetGUIThreadInfo(tid, ctypes.byref(info)) and info.hwndFocus:
        # Same thread can own another top-level window (dialogs): only a focus
        # inside the target window's own tree is a valid background target.
        root = int(user32.GetAncestor(info.hwndFocus, 2) or 0)  # GA_ROOT
        if root in (int(window.hwnd), int(window.ax_root)):
            return int(info.hwndFocus)
    return int(window.hwnd)


def background_scroll(window: Window, screen_x: int, screen_y: int, dx: int, dy: int) -> int:
    """Post wheel messages at a screen point (lParam is screen coordinates)."""
    _windows_only()
    lp = _lparam(int(screen_x), int(screen_y))
    posted = 0
    if dy:
        delta = (int(dy) * 120) & 0xFFFF
        wparam = delta << 16
        if user32.PostMessageW(window.hwnd, WM_MOUSEWHEEL, wparam, lp):
            posted += 1
    if dx:
        delta = (-int(dx) * 120) & 0xFFFF
        wparam = delta << 16
        if user32.PostMessageW(window.hwnd, WM_MOUSEHWHEEL, wparam, lp):
            posted += 1
    return posted


# ------------------------------------------------------------ foreground
def _backend():
    from ..act.backend import live_backend

    return live_backend()


def foreground_click(screen_x: int, screen_y: int, button: str = "left", count: int = 1) -> None:
    from ..act.events import OSEvent

    if button not in _BUTTONS:
        raise ValueError(f"unknown button {button!r}; use left, right or middle")
    backend = _backend()
    backend.post(OSEvent("mouse_move", x=float(screen_x), y=float(screen_y)))
    time.sleep(0.03)
    for _ in range(max(1, int(count))):
        backend.post(OSEvent("mouse_down", x=float(screen_x), y=float(screen_y), button=button))
        backend.post(OSEvent("mouse_up", x=float(screen_x), y=float(screen_y), button=button))
        time.sleep(0.01)


def foreground_text(text: str) -> None:
    from ..act.events import OSEvent

    backend = _backend()
    if text:
        backend.post(OSEvent("unicode", text=text))


def foreground_keys(keys: list[str]) -> None:
    from ..act.events import OSEvent

    backend = _backend()
    try:
        for k in keys:
            backend.post(OSEvent("key_down", key=k))
            time.sleep(0.02)
        for k in reversed(keys):
            backend.post(OSEvent("key_up", key=k))
            time.sleep(0.01)
    except BaseException:
        for k in reversed(keys):
            try:
                backend.post(OSEvent("key_up", key=k))
            except Exception:
                pass
        raise


def combo_keys(combo: str) -> list[str]:
    keys = parse_combo(combo)
    if keys is None:
        raise ValueError(f"unknown key combo: {combo!r}")
    return keys


# ------------------------------------------------------------ the agent API
def click(window: Window, x: int, y: int, button: str = "left", count: int = 1, how: str = "auto") -> dict:
    """Click a window pixel. auto/foreground raise the window then SendInput."""
    if how == "background":
        posted = background_click(window, x, y, button, count)
        return {"how": "background", "messages": posted,
                "note": "posted messages are ignored by some apps; retry with how=foreground if nothing changed"}
    if how not in ("auto", "foreground"):
        raise ValueError("how must be auto, foreground or background")
    raised = focus_window(window)
    time.sleep(0.08)
    foreground_click(window.rect[0] + int(x), window.rect[1] + int(y), button, count)
    return {"how": "foreground", "foreground": raised}


def type_text(window: Window, text: str, how: str = "auto", hwnd: int | None = None) -> dict:
    """Type into the window's focused control (or the control with handle hwnd)."""
    if how == "background":
        target = int(hwnd or window.hwnd)
        return {"how": "background", "target_hwnd": target, "chars": background_text(target, text)}
    if how not in ("auto", "foreground"):
        raise ValueError("how must be auto, foreground or background")
    raised = focus_window(window)
    time.sleep(0.08)
    foreground_text(text)
    return {"how": "foreground", "foreground": raised, "chars": len(text)}


def send_keys(window: Window, combo: str, how: str = "auto", hwnd: int | None = None) -> dict:
    keys = combo_keys(combo)
    if how == "background":
        target = int(hwnd or window.hwnd)
        return {"how": "background", "target_hwnd": target, "keys": keys,
                "messages": background_keys(target, keys)}
    if how not in ("auto", "foreground"):
        raise ValueError("how must be auto, foreground or background")
    raised = focus_window(window)
    time.sleep(0.08)
    foreground_keys(keys)
    return {"how": "foreground", "foreground": raised, "keys": keys}
