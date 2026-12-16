"""Background input for the Windows agent: UI Automation and posted messages.

The pointer never moves and the foreground window is never changed. A click is
first offered to the UI Automation element under the point (Invoke, Toggle,
SelectionItem, ExpandCollapse); anything else is posted to the child window
under the point (WM_LBUTTONDOWN/UP, WM_CHAR, WM_KEYDOWN/UP, WM_MOUSEWHEEL).
Classic Win32 controls honour those messages; some modern (GPU/DirectInput)
apps ignore posted input, which is why Drive mode exists.
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from typing import Callable

from ..act.events import OSEvent
from .windows import Window

_IS_WIN = sys.platform == "win32"

if _IS_WIN:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ScreenToClient.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.ChildWindowFromPointEx.argtypes = [wintypes.HWND, wintypes.POINT, wintypes.UINT]
    user32.ChildWindowFromPointEx.restype = wintypes.HWND
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
else:  # pragma: no cover - Windows only
    user32 = None

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_LBUTTONDBLCLK, WM_RBUTTONDBLCLK, WM_MBUTTONDBLCLK = 0x0203, 0x0206, 0x0209
WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x020A, 0x020E
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_CHAR = 0x0102
MK_LBUTTON, MK_RBUTTON, MK_MBUTTON = 0x0001, 0x0002, 0x0010
GA_ROOT = 2
CWP_SKIPINVISIBLE, CWP_SKIPDISABLED = 0x0001, 0x0002

_BUTTON = {
    "left": (WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON),
    "right": (WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON),
    "middle": (WM_MBUTTONDOWN, WM_MBUTTONUP, MK_MBUTTON),
}
_DBLCLICK = {"left": WM_LBUTTONDBLCLK, "right": WM_RBUTTONDBLCLK, "middle": WM_MBUTTONDBLCLK}


def _lparam(x: int, y: int) -> int:
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


def window_point(window: Window, screen_x: int, screen_y: int) -> tuple[int, int]:
    """Screen point in window pixel space (origin = the window rect top-left)."""
    return int(screen_x) - window.rect[0], int(screen_y) - window.rect[1]


class BackgroundBackend:
    """OSEvent sink that acts without moving the pointer or changing focus."""

    name = "background"

    def __init__(self, window: Callable[[], Window | None] | Window):
        self._window = window if callable(window) else (lambda: window)
        self._last_screen: tuple[int, int] | None = None
        self._last_child: int | None = None
        # button -> (hwnd, client x, client y) recorded at mouse_down, so the
        # matching mouse_up always reaches the same control (see post()).
        self._pressed: dict[str, tuple[int, int, int]] = {}
        self.posted = 0  # messages accepted by PostMessage, for diagnostics
        self.dropped = 0  # messages the target refused

    # ------------------------------------------------------------- target
    def window(self) -> Window:
        w = self._window()
        if w is None:
            raise LookupError("no target window for background input; pick one first")
        return w

    def _target_at(self, screen_x: int, screen_y: int) -> tuple[int, int, int]:
        """(hwnd, client x, client y) of the deepest window of ours at the point."""
        if not _IS_WIN:
            raise OSError("background input runs on Windows only")
        w = self.window()
        x0, y0, ww, hh = w.rect
        if not (x0 <= screen_x < x0 + ww and y0 <= screen_y < y0 + hh):
            raise ValueError(
                f"point ({screen_x},{screen_y}) is outside the target window; "
                "pick that window or switch to Drive mode"
            )
        # Walk the target window's own child tree. WindowFromPoint would report
        # whichever window is on top (an occluder), and falling back to the
        # top-level hwnd would post to a window that never routes to its child
        # controls. ChildWindowFromPointEx works on the target even when another
        # app covers it.
        hwnd = int(w.hwnd)
        pt = wintypes.POINT(int(screen_x), int(screen_y))
        if not user32.ScreenToClient(hwnd, ctypes.byref(pt)):
            raise OSError("ScreenToClient failed for the target window")
        cx, cy = int(pt.x), int(pt.y)
        flags = CWP_SKIPINVISIBLE | CWP_SKIPDISABLED
        for _ in range(16):
            child = int(user32.ChildWindowFromPointEx(hwnd, wintypes.POINT(cx, cy), flags) or 0)
            if not child or child == hwnd:
                break
            pt2 = wintypes.POINT(int(screen_x), int(screen_y))
            if not user32.ScreenToClient(child, ctypes.byref(pt2)):
                raise OSError("ScreenToClient failed for the target child window")
            hwnd, cx, cy = child, int(pt2.x), int(pt2.y)
        return hwnd, cx, cy

    def _post(self, hwnd: int, msg: int, wparam: int, lparam: int) -> bool:
        ok = bool(user32.PostMessageW(int(hwnd), int(msg), int(wparam), int(lparam)))
        self.posted += int(ok)
        self.dropped += int(not ok)
        if not ok:
            raise OSError(f"PostMessage refused message 0x{msg:04x} for window {hwnd}")
        return ok

    # ---------------------------------------------------------------- post
    def post(self, e: OSEvent) -> None:
        if e.kind == "sleep":
            time.sleep(e.ms / 1000.0)
            return
        w = self.window()
        if e.kind in ("mouse_move", "mouse_drag"):
            if e.x is None or e.y is None:
                return
            self._last_screen = (int(e.x), int(e.y))
            if e.kind == "mouse_drag":
                hwnd, cx, cy = self._target_at(e.x, e.y)
                self._post(hwnd, WM_MOUSEMOVE, MK_LBUTTON, _lparam(cx, cy))
            return
        if e.kind in ("mouse_down", "mouse_up"):
            spec = _BUTTON.get(e.button)
            if spec is None:
                raise ValueError(f"unknown mouse button {e.button!r}")
            down, up, mk = spec
            if e.kind == "mouse_down":
                if e.x is not None and e.y is not None:
                    self._last_screen = (int(e.x), int(e.y))
                if self._last_screen is None:
                    raise ValueError("background mouse input needs a position (move or click with coordinates first)")
                sx, sy = self._last_screen
                hwnd, cx, cy = self._target_at(sx, sy)
                self._last_child = hwnd
                self._post(hwnd, WM_MOUSEMOVE, 0, _lparam(cx, cy))
                msg = _DBLCLICK[e.button] if getattr(e, "click_state", 1) > 1 else down
                self._post(hwnd, msg, mk, _lparam(cx, cy))
                self._pressed[e.button] = (hwnd, cx, cy)
                return
            # mouse_up: always the control that got the down message, even if
            # the pointer is outside the window now or the window moved. Never
            # raise here: release_all() relies on this message delivering.
            saved = self._pressed.pop(e.button, None)
            if saved is not None:
                hwnd, cx, cy = saved
                if e.x is not None and e.y is not None:
                    self._last_screen = (int(e.x), int(e.y))
                    pt = wintypes.POINT(int(e.x), int(e.y))
                    if user32.ScreenToClient(hwnd, ctypes.byref(pt)):
                        cx, cy = int(pt.x), int(pt.y)
                self._post(hwnd, up, 0, _lparam(cx, cy))
                return
            if e.x is not None and e.y is not None:
                self._last_screen = (int(e.x), int(e.y))
            if self._last_screen is None:
                return
            sx, sy = self._last_screen
            try:
                hwnd, cx, cy = self._target_at(sx, sy)
            except ValueError:
                return
            self._post(hwnd, WM_MOUSEMOVE, 0, _lparam(cx, cy))
            self._post(hwnd, up, 0, _lparam(cx, cy))
            return
        if e.kind == "scroll":
            if e.x is None or e.y is None:
                if self._last_screen is None:
                    raise ValueError("background scroll needs a position")
                sx, sy = self._last_screen
            else:
                sx, sy = int(e.x), int(e.y)
            hwnd, _cx, _cy = self._target_at(sx, sy)
            lp = _lparam(sx, sy)
            if e.dy:
                delta = (int(e.dy) * 120) & 0xFFFF
                self._post(hwnd, WM_MOUSEWHEEL, delta << 16, lp)
            if e.dx:
                delta = (-int(e.dx) * 120) & 0xFFFF
                self._post(hwnd, WM_MOUSEHWHEEL, delta << 16, lp)
            return
        if e.kind in ("unicode", "key_down", "key_up"):
            from .input import background_key, background_text, focused_child

            hwnd = self._last_child or 0
            if hwnd:
                try:
                    root = int(user32.GetAncestor(hwnd, GA_ROOT) or 0)
                except Exception:
                    root = 0
                if not user32.IsWindow(hwnd) or root not in (int(w.hwnd), int(w.ax_root)):
                    hwnd = 0
            if not hwnd:
                hwnd = focused_child(w)
            if e.kind == "unicode":
                content = e.text or ""
                sent = background_text(hwnd, content)
                expected = len(content.encode("utf-16-le")) // 2
                self.posted += sent
                self.dropped += expected - sent
                if sent != expected:
                    raise OSError(f"PostMessage accepted only {sent} of {expected} text units")
                return
            from ..act.windows import VK_NAMES

            vk = VK_NAMES.get(e.key or "")
            if vk is None:
                raise ValueError(f"unavailable key on Windows: {e.key!r}")
            self._post(hwnd, WM_KEYUP if e.kind == "key_up" else WM_KEYDOWN, vk, 0)
            return
        raise ValueError(f"unknown event kind {e.kind}")

