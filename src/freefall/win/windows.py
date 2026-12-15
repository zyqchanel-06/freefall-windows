"""Top-level windows, geometry and process names for the Windows agent backend.

ctypes only (no pywin32), so the module imports on any OS; the Win32 objects
exist on Windows only. Coordinates are physical virtual-screen pixels: the
process is put in per-monitor DPI-aware mode before any geometry is read.
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass

from .._win32 import ensure_dpi_aware

LRESULT = ctypes.c_ssize_t
ENUMERATE = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

SW_SHOW = 5
SW_RESTORE = 9

# Store (UWP) apps draw inside a frame owned by ApplicationFrameHost.exe; the
# app's own process owns the CoreWindow child inside it. Same rule as the Rust
# client's wnd.rs: attribute the frame to the app, not to the shared host.
FRAME_HOST_CLASS = "ApplicationFrameWindow"
CORE_WINDOW_CLASS = "Windows.UI.Core.CoreWindow"
DWMWA_CLOAKED = 14
GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_VISIBLE = 0x10000000
WS_DISABLED = 0x08000000
WS_MINIMIZE = 0x20000000
WS_EX_TOOLWINDOW = 0x00000080
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79

_IS_WIN = sys.platform == "win32"

if _IS_WIN:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

    user32.EnumWindows.argtypes = [ENUMERATE, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.EnumChildWindows.argtypes = [wintypes.HWND, ENUMERATE, wintypes.LPARAM]
    user32.EnumChildWindows.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsWindowEnabled.argtypes = [wintypes.HWND]
    user32.IsWindowEnabled.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.restype = wintypes.BOOL
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ClientToScreen.restype = wintypes.BOOL
    user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ScreenToClient.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
    user32.AllowSetForegroundWindow.restype = wintypes.BOOL
    user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
    user32.keybd_event.restype = None

    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    dwmapi.DwmGetWindowAttribute.argtypes = [
        wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD
    ]
    dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
else:  # pragma: no cover - Windows only
    user32 = kernel32 = dwmapi = None


def _windows_only() -> None:
    if not _IS_WIN:
        raise OSError("the Windows agent backend runs on Windows only")


@dataclass
class Window:
    hwnd: int
    pid: int  # the app's process: a Store app's CoreWindow pid, not ApplicationFrameHost
    ax_root: int  # where UI Automation starts: the window, or a Store app's CoreWindow
    exe: str
    title: str
    class_name: str
    rect: tuple[int, int, int, int]  # x, y, w, h: the outer frame, screen px
    client: tuple[int, int, int, int]  # x, y, w, h: the client area, screen px
    visible: bool
    minimized: bool
    foreground: bool
    cloaked: bool
    tool: bool
    enabled: bool

    def to_dict(self) -> dict:
        out = {
            "hwnd": self.hwnd,
            "pid": self.pid,
            "exe": self.exe,
            "title": self.title,
            "class": self.class_name,
            "rect": list(self.rect),
            "client": list(self.client),
            "visible": self.visible,
            "minimized": self.minimized,
            "foreground": self.foreground,
            "enabled": self.enabled,
        }
        if self.ax_root and self.ax_root != self.hwnd:
            out["ax_root"] = self.ax_root
        return out


def _window_text(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _process_exe(pid: int) -> str:
    if pid == 0:
        return ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _rect(hwnd: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        raise OSError(ctypes.get_last_error(), "GetWindowRect failed")
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def _client_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    pt = wintypes.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return (pt.x, pt.y, r.right - r.left, r.bottom - r.top)


def _cloaked(hwnd: int) -> bool:
    cloaked = wintypes.DWORD(0)
    hr = dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return hr == 0 and bool(cloaked.value)


def _hosted_children(parent: int) -> list[tuple[int, str, int]]:
    """(hwnd, class, pid) of every child window of a Store app frame."""
    found: list[int] = []

    def collect(hwnd, _lparam):
        found.append(int(hwnd))
        return True

    user32.EnumChildWindows(parent, ENUMERATE(collect), 0)
    out: list[tuple[int, str, int]] = []
    for child in found:
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(child, ctypes.byref(pid))
        out.append((child, _class_name(child), int(pid.value)))
    return out


def attribute_owner(
    window_pid: int, class_name: str, hosted: list[tuple[int, str, int]]
) -> tuple[int, int | None]:
    """(app pid, UI Automation root) for a top-level window.

    Pure, so the rule is tested without Windows: a Store app frame belongs to
    the process that owns its CoreWindow child, and UI Automation must start
    at that child (the frame host has no app elements). A frame whose app is
    suspended has no CoreWindow: it stays with the frame host.
    """
    if class_name == FRAME_HOST_CLASS:
        for hwnd, cls, pid in hosted:
            if cls == CORE_WINDOW_CLASS and pid != window_pid:
                return pid, hwnd
    return window_pid, None


def from_hwnd(hwnd: int) -> Window | None:
    """Describe one window, or None when the handle is not a top-level window."""
    _windows_only()
    ensure_dpi_aware()
    hwnd = int(hwnd)
    if not hwnd or not user32.IsWindow(hwnd):
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    frame_pid = int(pid.value)
    class_name = _class_name(hwnd)
    app_pid, child = attribute_owner(frame_pid, class_name, _hosted_children(hwnd) if class_name == FRAME_HOST_CLASS else [])
    style = user32.GetWindowLongW(hwnd, GWL_STYLE) & 0xFFFFFFFF
    exstyle = user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF
    try:
        rect = _rect(hwnd)
        client = _client_rect(hwnd)
    except OSError:
        rect = client = (0, 0, 0, 0)
    return Window(
        hwnd=hwnd,
        pid=app_pid,
        ax_root=child or hwnd,
        exe=_process_exe(app_pid),
        title=_window_text(hwnd),
        class_name=class_name,
        rect=rect,
        client=client,
        visible=bool(user32.IsWindowVisible(hwnd)),
        minimized=bool(user32.IsIconic(hwnd)) or bool(style & WS_MINIMIZE),
        foreground=bool(user32.GetForegroundWindow() == hwnd),
        cloaked=_cloaked(hwnd),
        tool=bool(exstyle & WS_EX_TOOLWINDOW),
        enabled=bool(user32.IsWindowEnabled(hwnd)) and not bool(style & WS_DISABLED),
    )


def list_windows(
    *,
    include_hidden: bool = False,
    include_untitled: bool = False,
    include_tool: bool = False,
) -> list[Window]:
    """Top-level windows in z-order (front first).

    By default only normal, visible, titled windows: enough for an agent to
    find the app it wants, without overlays, IME bars and hidden helper windows.
    """
    _windows_only()
    ensure_dpi_aware()
    handles: list[int] = []

    def collect(hwnd, _lparam):
        handles.append(int(hwnd))
        return True

    user32.EnumWindows(ENUMERATE(collect), 0)
    out: list[Window] = []
    for hwnd in handles:
        w = from_hwnd(hwnd)
        if w is None:
            continue
        if not w.visible and not include_hidden:
            continue
        if (w.cloaked or w.tool) and not include_hidden and not include_tool:
            continue
        if not w.title and not include_untitled:
            continue
        out.append(w)
    return out


def foreground_window() -> Window | None:
    _windows_only()
    ensure_dpi_aware()
    hwnd = int(user32.GetForegroundWindow() or 0)
    return from_hwnd(hwnd) if hwnd else None


def virtual_screen() -> tuple[int, int, int, int]:
    """The bounding box of all monitors: x, y, width, height (physical px)."""
    _windows_only()
    ensure_dpi_aware()
    return (
        user32.GetSystemMetrics(_SM_XVIRTUALSCREEN),
        user32.GetSystemMetrics(_SM_YVIRTUALSCREEN),
        user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN),
        user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN),
    )


def find_window(query: str) -> Window:
    """Resolve an agent's window reference to one window.

    Accepts: hwnd:<n> / pid:<n> / a bare number (hwnd when it exists, else a
    pid with exactly one window) / the exe name (with or without .exe) / a
    case-insensitive substring of the title. Ambiguity raises LookupError.
    """
    _windows_only()
    q = (query or "").strip()
    if not q:
        raise LookupError("empty window query")
    low = q.lower()
    if low.startswith("hwnd:"):
        hwnd = int(q[5:], 0)
        w = from_hwnd(hwnd)
        if w is None:
            raise LookupError(f"no window with hwnd {hwnd}")
        return w
    if low.startswith("pid:"):
        return _by_pid(int(q[4:]))
    if q.isdigit():
        w = from_hwnd(int(q))
        if w is not None and user32.IsWindow(int(q)):
            return w
        return _by_pid(int(q))

    windows = list_windows(include_untitled=True)
    exact = [w for w in windows if w.title.lower() == low]
    if len(exact) == 1:
        return exact[0]
    by_exe = [w for w in windows if w.exe.lower() in (low, low + ".exe")]
    hay = exact or by_exe or [
        w for w in windows
        if low in w.title.lower() or low in w.class_name.lower()
    ]
    if not hay:
        titles = "; ".join(f"{w.exe}: {w.title!r}" for w in windows[:12])
        raise LookupError(f"no window matches {q!r}. Windows: {titles}")
    if len(hay) > 1:
        listed = "; ".join(f"hwnd:{w.hwnd} {w.exe} {w.title!r}" for w in hay[:12])
        raise LookupError(f"{q!r} matches {len(hay)} windows: {listed}. Use hwnd:<n> to pick one.")
    return hay[0]


def _by_pid(pid: int) -> Window:
    hits = [w for w in list_windows(include_untitled=True) if w.pid == pid]
    if not hits:
        raise LookupError(f"no window belongs to pid {pid}")
    if len(hits) == 1:
        return hits[0]
    listed = "; ".join(f"hwnd:{w.hwnd} {w.title!r}" for w in hits[:12])
    raise LookupError(f"pid {pid} owns {len(hits)} windows: {listed}. Use hwnd:<n> to pick one.")


def focus_window(window: Window | int) -> bool:
    """Bring a window to the foreground (restoring it when minimized). True if it is in front."""
    _windows_only()
    hwnd = int(getattr(window, "hwnd", window))
    if not user32.IsWindow(hwnd):
        raise LookupError(f"no window with hwnd {hwnd}")
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    else:
        user32.ShowWindow(hwnd, SW_SHOW)
    def is_front() -> bool:
        return int(user32.GetForegroundWindow() or 0) == hwnd

    if is_front():
        return True
    # Windows only lets the foreground process call SetForegroundWindow;
    # AttachThreadInput to the current foreground thread and a short ALT tap
    # are the standard ways an automation process earns that right.
    fg = int(user32.GetForegroundWindow() or 0)
    if fg:
        fg_thread = user32.GetWindowThreadProcessId(fg, None)
        cur = kernel32.GetCurrentThreadId()
        try:
            user32.AttachThreadInput(cur, fg_thread, True)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            user32.AttachThreadInput(cur, fg_thread, False)
    else:
        user32.SetForegroundWindow(hwnd)
    for _ in range(20):
        if is_front():
            return True
        time.sleep(0.01)
    # A synthetic ALT press unlocks SetForegroundWindow for this process.
    user32.keybd_event(0x12, 0, 0, 0)  # VK_MENU down
    user32.keybd_event(0x12, 0, 2, 0)  # VK_MENU up
    user32.SetForegroundWindow(hwnd)
    for _ in range(30):
        if is_front():
            return True
        time.sleep(0.01)
    return False


def window_at(x: int, y: int) -> Window | None:
    """The top-level window under a screen point, if any."""
    _windows_only()
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    hwnd = int(user32.WindowFromPoint(wintypes.POINT(int(x), int(y))) or 0)
    if not hwnd:
        return None
    root = int(user32.GetAncestor(hwnd, 2) or 0)  # GA_ROOT
    return from_hwnd(root or hwnd)
