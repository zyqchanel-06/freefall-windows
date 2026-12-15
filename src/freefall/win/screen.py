"""Screenshots for the Windows agent backend: one window, or the whole desktop.

A window is captured in-process with PrintWindow (PW_RENDERFULLCONTENT): it
works while the window is behind others and does not move the pointer. Some
GPU-composited windows print a blank frame; when that happens (or when
source="screen"), the window's rectangle is grabbed from the screen with mss.
"""
from __future__ import annotations

import ctypes
import io
import os
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from .windows import Window

_IS_WIN = sys.platform == "win32"

if _IS_WIN:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.PrintWindow.restype = wintypes.BOOL

    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
else:  # pragma: no cover - Windows only
    user32 = gdi32 = None

PW_RENDERFULLCONTENT = 2


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


@dataclass
class Shot:
    jpeg: bytes
    width: int
    height: int
    scale: float  # image pixels = window pixels * scale
    origin: tuple[int, int]  # screen position of the image's top-left corner
    source: str  # "print" | "screen"

    def to_dict(self, path: str | None = None) -> dict:
        out = {
            "width": self.width,
            "height": self.height,
            "scale": round(self.scale, 4),
            "origin": list(self.origin),
            "source": self.source,
        }
        if path:
            out["path"] = str(path)
        return out


def _print_window(hwnd: int, width: int, height: int) -> Image.Image:
    """PrintWindow into a memory bitmap, as RGB."""
    if not _IS_WIN:
        raise OSError("PrintWindow is Windows-only")
    hdc_screen = user32.GetDC(None)
    if not hdc_screen:
        raise ctypes.WinError(ctypes.get_last_error())
    hdc = None
    bitmap = None
    old = None
    try:
        hdc = gdi32.CreateCompatibleDC(hdc_screen)
        bitmap = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
        if not hdc or not bitmap:
            raise ctypes.WinError(ctypes.get_last_error())
        old = gdi32.SelectObject(hdc, bitmap)
        if not user32.PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT):
            raise OSError(ctypes.get_last_error() or 1, "PrintWindow failed")
        # GetDIBits requires the bitmap NOT to be selected into a DC.
        gdi32.SelectObject(hdc, old)
        old = None
        header = _BitmapInfoHeader()
        header.biSize = ctypes.sizeof(_BitmapInfoHeader)
        header.biWidth = width
        header.biHeight = -height  # top-down rows
        header.biPlanes = 1
        header.biBitCount = 32
        header.biCompression = 0  # BI_RGB
        buf = ctypes.create_string_buffer(width * height * 4)
        rows = gdi32.GetDIBits(hdc, bitmap, 0, height, buf, ctypes.byref(header), 0)
        if rows != height:
            raise OSError("GetDIBits returned no rows")
        return Image.frombuffer("RGB", (width, height), buf, "raw", "BGRX", 0, 1)
    finally:
        if old and hdc:
            gdi32.SelectObject(hdc, old)
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if hdc:
            gdi32.DeleteDC(hdc)
        if hdc_screen:
            user32.ReleaseDC(None, hdc_screen)


def _screen_grab(rect: tuple[int, int, int, int]) -> Image.Image:
    import mss

    x, y, w, h = rect
    with mss.MSS() as sct:
        raw = sct.grab({"left": int(x), "top": int(y), "width": int(w), "height": int(h)})
    return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")


def _blank(img: Image.Image) -> bool:
    """True for an all-black frame: the GPU surface printed nothing.

    A uniform white (or any non-black) page is a valid window: an empty
    Notepad or a blank browser tab prints white, not black. Only near-zero
    output is treated as "PrintWindow did not render".
    """
    gray = img.convert("L")
    lo, hi = gray.getextrema()
    return hi <= 2


def window_image(window: Window, *, source: str = "auto") -> tuple[Image.Image, str]:
    """The window's pixels at native size, without any screen fallback for "print".

    "auto": PrintWindow first (also the CoreWindow child of a Store app frame),
    then the window's rectangle from the screen. "print": PrintWindow only, so
    a Private-mode capture can never pick up whatever window is in front.
    Returns (image, "print" | "screen").
    """
    if source not in ("auto", "print", "screen"):
        raise ValueError("source must be auto, print or screen")
    if window.minimized:
        raise OSError(f"window {window.hwnd} is minimized; restore it first (win focus)")
    x, y, w, h = window.rect
    if w <= 0 or h <= 0:
        raise OSError(f"window {window.hwnd} has an empty rectangle")
    if source in ("auto", "print"):
        try:
            candidate = _print_window(window.hwnd, w, h)
            if _blank(candidate) and window.ax_root and window.ax_root != window.hwnd:
                # Store apps: print the CoreWindow child at its own size and
                # paste it at its own place inside the frame-sized image, so
                # Private-mode coordinates stay in the frame's pixel space.
                try:
                    from .windows import from_hwnd

                    child = from_hwnd(window.ax_root)
                    if child is not None and not child.minimized and child.rect[2] > 0 and child.rect[3] > 0:
                        sub = _print_window(window.ax_root, child.rect[2], child.rect[3])
                        if not _blank(sub):
                            canvas = Image.new("RGB", (w, h), "black")
                            canvas.paste(sub, (child.rect[0] - x, child.rect[1] - y))
                            candidate = canvas
                except OSError:
                    pass
            if _blank(candidate):
                raise OSError("PrintWindow returned an all-black frame; try --source screen")
            return candidate, "print"
        except OSError:
            if source == "print":
                raise
    return _screen_grab((x, y, w, h)), "screen"


def capture(
    window: Window | None = None,
    *,
    max_edge: int | None = None,
    source: str = "auto",
    quality: int = 80,
) -> Shot:
    """Screenshot a window (or the whole virtual screen when window is None)."""
    if window is None:
        from .windows import virtual_screen

        x, y, w, h = virtual_screen()
        if w <= 0 or h <= 0:
            raise OSError("no display available")
        image = _screen_grab((x, y, w, h))
        origin = (x, y)
        used = "screen"
    else:
        x, y, w, h = window.rect
        origin = (x, y)
        image, used = window_image(window, source=source)

    scale = 1.0
    if max_edge and max(image.size) > max_edge:
        scale = max_edge / float(max(image.size))
        image = image.resize(
            (max(1, round(image.width * scale)), max(1, round(image.height * scale))),
            Image.LANCZOS,
        )
    buf = io.BytesIO()
    image.convert("RGB").save(buf, "JPEG", quality=quality)
    return Shot(buf.getvalue(), image.width, image.height, scale, origin, used)


def default_shot_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    folder = Path(base) / "Freefall" / "shots"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return folder / f"shot-{stamp}-{os.getpid()}.jpg"


def write(shot: Shot, path: str | os.PathLike | None = None) -> Path:
    target = Path(path) if path else default_shot_path()
    if target.is_dir():
        target = target / default_shot_path().name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(shot.jpeg)
    return target
