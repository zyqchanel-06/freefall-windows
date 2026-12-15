"""A listen-only global hotkey on Windows (WH_KEYBOARD_LL, ctypes).

Default combo: Ctrl+Alt+Space. Windows IMEs own Ctrl+Space, so the panel's
default avoids it. The hook only observes: it always calls CallNextHookEx and
never blocks the keys, so the combo still reaches the focused app.
"""
from __future__ import annotations

import ctypes
import queue
import threading
import time
from ctypes import wintypes

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104

VK_CONTROL = 0x11
VK_MENU = 0x12
VK_SPACE = 0x20

LRESULT = ctypes.c_ssize_t


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


def _api():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
    user32.SetWindowsHookExW.restype = wintypes.HANDLE
    user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
    user32.UnhookWindowsHookEx.restype = wintypes.BOOL
    user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    user32.CallNextHookEx.restype = LRESULT
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.PeekMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT,
    ]
    user32.PeekMessageW.restype = wintypes.BOOL
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostThreadMessageW.restype = wintypes.BOOL
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HANDLE
    return user32, kernel32


class GlobalHotkey:
    """Ctrl+Alt+Space from any app. Put a tick in `events` when it fires."""

    def __init__(self, debounce_s: float = 0.4) -> None:
        self.events: "queue.Queue[None]" = queue.Queue()
        self.debounce_s = debounce_s
        self.error: str | None = None
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._last = 0.0
        self._ready = threading.Event()

    def start(self) -> "GlobalHotkey":
        self._thread = threading.Thread(target=self._run, name="freefall-hotkey", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)
        return self

    def stop(self) -> None:
        if self._thread_id is None:
            return
        user32, _kernel32 = _api()
        user32.PostThreadMessageW(int(self._thread_id), 0x0012, 0, 0)  # WM_QUIT
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._thread_id = None

    def _run(self) -> None:
        user32, kernel32 = _api()
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        def proc(n_code, wparam, lparam):
            if n_code >= 0 and wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                try:
                    info = KBDLLHOOKSTRUCT.from_address(int(lparam))
                    ctrl = user32.GetAsyncKeyState(VK_CONTROL) & 0x8000
                    alt = user32.GetAsyncKeyState(VK_MENU) & 0x8000
                    if info.vkCode == VK_SPACE and ctrl and alt:
                        now = time.monotonic()
                        if now - self._last >= self.debounce_s:
                            self._last = now
                            self.events.put(None)
                except Exception:
                    pass
            return user32.CallNextHookEx(None, n_code, wparam, lparam)

        hook = HOOKPROC(proc)
        handle = user32.SetWindowsHookExW(WH_KEYBOARD_LL, hook, kernel32.GetModuleHandleW(None), 0)
        if not handle:
            self.error = f"could not install the keyboard hook (Windows error {ctypes.get_last_error()})"
            self._ready.set()
            return
        self._thread_id = int(kernel32.GetCurrentThreadId())
        self._ready.set()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
        finally:
            user32.UnhookWindowsHookEx(handle)
            self._thread_id = None
