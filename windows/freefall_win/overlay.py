"""Screen-side companion cursor and ink overlay for the Freefall Windows panel.

A layered, click-through Toplevel over the whole virtual desktop: a guide cursor
flies to a point with a label, and circle/arrow/highlight shapes stay for their
TTL. Commands may be queued from any thread with enqueue(); only drain() touches
Tk and must run on the UI thread. Nothing here moves the real cursor or sends
input. On non-Windows, or when the window cannot be created, the Overlay stays
constructed with available=False and a reason in error; commands are then no-ops.
"""
from __future__ import annotations

import ctypes
import math
import queue
import sys
import time
from dataclasses import dataclass, field

try:  # pragma: no cover - depends on the Python build
    import tkinter as tk
except Exception:  # pragma: no cover - Python built without Tk
    tk = None  # type: ignore[assignment]

DEFAULT_TTL = 4.0
FLIGHT_FRAMES = 12
FLIGHT_MS = 21  # 12 frames over roughly 0.25 s

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

TRANSPARENT_COLOR = "#010203"  # color key: every pixel of this color is see-through
ACCENT = "#4c8dff"
GLOW = "#ffd166"
LABEL_BG = "#14161c"
LABEL_FG = "#ffffff"
SHAPE_WIDTH = 4
LABEL_FONT = ("Segoe UI", 11, "bold")

# Tip of the arrow at (0, 0), body down-right; drawn relative to the cursor.
_CURSOR_POINTS = ((0, 0), (0, 17), (4, 13), (7, 20), (10, 19), (7, 12), (13, 12))

_IS_WIN = sys.platform == "win32"
_win32_api: tuple | None = None


def _number(value: object) -> float | None:
    """A finite float from a JSON-like number; bools and junk are rejected."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def command_ttl(cmd: dict, default: float = DEFAULT_TTL) -> float | None:
    """Seconds a mark stays: default when absent, 0 to keep it until cleared."""
    if cmd.get("ttl") is None:
        return default
    ttl = _number(cmd.get("ttl"))
    if ttl is None:
        return None
    return ttl if ttl > 0 else 0.0


def expires_at(ttl: float, now: float) -> float | None:
    """Monotonic deadline for a positive TTL; None means no deadline."""
    return now + ttl if ttl > 0 else None


def to_canvas(x: float, y: float, origin: tuple[int, int]) -> tuple[int, int]:
    """Overlay canvas coordinates for a virtual-desktop (physical px) point."""
    return int(round(x - origin[0])), int(round(y - origin[1]))


def parse_command(cmd: object) -> dict | None:
    """Validate and normalize one overlay command. Unknown or malformed -> None."""
    if not isinstance(cmd, dict):
        return None
    kind = cmd.get("kind")
    if kind in ("clear", "hide", "show"):
        return {"kind": kind}
    ttl = command_ttl(cmd)
    if ttl is None:
        return None
    if kind == "point":
        x, y = _number(cmd.get("x")), _number(cmd.get("y"))
        label = cmd.get("label")
        if label is None:
            label = ""
        if x is None or y is None or not isinstance(label, str):
            return None
        return {"kind": "point", "x": x, "y": y, "label": label, "ttl": ttl}
    if kind == "circle":
        x, y, r = _number(cmd.get("x")), _number(cmd.get("y")), _number(cmd.get("r"))
        if x is None or y is None or r is None or r <= 0:
            return None
        return {"kind": "circle", "x": x, "y": y, "r": r, "ttl": ttl}
    if kind == "arrow":
        x1, y1 = _number(cmd.get("x1")), _number(cmd.get("y1"))
        x2, y2 = _number(cmd.get("x2")), _number(cmd.get("y2"))
        if x1 is None or y1 is None or x2 is None or y2 is None:
            return None
        return {"kind": "arrow", "x1": x1, "y1": y1, "x2": x2, "y2": y2, "ttl": ttl}
    if kind == "highlight":
        x, y = _number(cmd.get("x")), _number(cmd.get("y"))
        w, h = _number(cmd.get("w")), _number(cmd.get("h"))
        if x is None or y is None or w is None or h is None or w <= 0 or h <= 0:
            return None
        return {"kind": "highlight", "x": x, "y": y, "w": w, "h": h, "ttl": ttl}
    return None


def _rounded_points(x1: float, y1: float, x2: float, y2: float, radius: float) -> list[float]:
    """Flat polygon points for a rounded rectangle drawn with smooth=True."""
    r = max(0.0, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    return [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]


def _win32():
    """Configured user32 Win32 functions, loaded on first Windows use."""
    global _win32_api
    if _win32_api is not None:
        return _win32_api
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    if hasattr(user32, "GetWindowLongPtrW"):
        get_long = user32.GetWindowLongPtrW
        get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        get_long.restype = ctypes.c_ssize_t
    else:  # 32-bit Windows only has the LONG forms.
        get_long = user32.GetWindowLongW
        get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        get_long.restype = ctypes.c_long
    if hasattr(user32, "SetWindowLongPtrW"):
        set_long = user32.SetWindowLongPtrW
        set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_long.restype = ctypes.c_ssize_t
    else:
        set_long = user32.SetWindowLongW
        set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        set_long.restype = ctypes.c_long
    _win32_api = (user32, get_long, set_long)
    return _win32_api


@dataclass
class _Mark:
    """Canvas items that appear and expire together."""

    items: list[int] = field(default_factory=list)
    expires: float | None = None
    timer: str | None = None


class Overlay:
    """A transparent, always-on-top, click-through overlay across all monitors."""

    def __init__(self, root: "tk.Tk") -> None:
        self.root = root
        self.available = False
        self.error: str | None = None
        self._queue: "queue.Queue[object]" = queue.Queue()
        self._win = None
        self._canvas = None
        self._origin = (0, 0)
        self._size = (0, 0)
        self._marks: dict[int, _Mark] = {}
        self._next_mark = 0
        self._point_mark: int | None = None
        self._cursor_items: list[int] = []
        self._cursor_pos = (0, 0)
        self._hidden = False
        self._anim_after: str | None = None
        self._anim_frame = 0
        self._anim_from = (0, 0)
        self._anim_to = (0, 0)
        self._anim_label = ""
        self._anim_ttl = 0.0
        if not _IS_WIN:
            self.error = "overlay requires Windows (win32)"
            return
        if tk is None:
            self.error = "tkinter is not available"
            return
        try:
            self._build()
        except Exception as exc:  # never let a missing display break the panel
            self.error = f"{type(exc).__name__}: {exc}"
            self._discard_window()
            return
        self.available = True

    # ------------------------------------------------------------- window
    def _build(self) -> None:
        from freefall.win.windows import virtual_screen

        vx, vy, vw, vh = virtual_screen()
        if vw <= 0 or vh <= 0:
            raise RuntimeError(f"empty virtual screen {vw}x{vh} at {vx},{vy}")
        self._origin = (vx, vy)
        self._size = (vw, vh)
        win = tk.Toplevel(self.root)
        self._win = win
        win.withdraw()
        win.overrideredirect(True)
        win.title("Freefall Overlay")
        win.configure(bg=TRANSPARENT_COLOR)
        win.attributes("-topmost", True)
        win.attributes("-transparentcolor", TRANSPARENT_COLOR)
        canvas = tk.Canvas(
            win, bg=TRANSPARENT_COLOR, highlightthickness=0, bd=0, width=vw, height=vh,
        )
        canvas.pack(fill="both", expand=True)
        self._canvas = canvas
        win.geometry(f"{vw}x{vh}+{vx}+{vy}")
        win.update_idletasks()
        self._apply_styles()  # before the first map, so the window never activates
        self._cursor_pos = (vw // 2, vh // 2)
        win.deiconify()
        win.update_idletasks()
        self._apply_styles()

    def _hwnd(self) -> int:
        """The wrapper HWND: Tk's winfo_id() is its child window."""
        if self._win is None:
            return 0
        user32, _get_long, _set_long = _win32()
        child = int(self._win.winfo_id())
        return int(user32.GetParent(child) or child)

    def _apply_styles(self) -> None:
        hwnd = self._hwnd()
        if not hwnd:
            raise OSError("overlay window has no Windows handle")
        _user32, get_long, set_long = _win32()
        style = int(get_long(hwnd, GWL_EXSTYLE)) & 0xFFFFFFFF
        wanted = style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        if wanted == style:
            return
        ctypes.set_last_error(0)
        previous = set_long(hwnd, GWL_EXSTYLE, wanted)
        if previous == 0 and ctypes.get_last_error():
            raise ctypes.WinError(ctypes.get_last_error())

    def exstyle(self) -> int | None:
        """Current extended style of the overlay wrapper, or None when unavailable."""
        if not self.available or self._win is None:
            return None
        try:
            hwnd = self._hwnd()
            if not hwnd:
                return None
            _user32, get_long, _set_long = _win32()
            return int(get_long(hwnd, GWL_EXSTYLE)) & 0xFFFFFFFF
        except Exception:
            return None

    def _show_window(self) -> None:
        if self._win is None:
            return
        self._hidden = False
        self._win.deiconify()
        self._apply_styles()

    def _ensure_visible(self) -> None:
        if self._hidden:
            self._show_window()

    def _hide_window(self) -> None:
        self._hidden = True
        if self._win is not None:
            self._win.withdraw()

    def _discard_window(self) -> None:
        """Tear down a half-built or failed window; available stays False."""
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None
            self._canvas = None
        self._cancel_animation()
        self._marks.clear()
        self._point_mark = None
        self._cursor_items = []

    # ---------------------------------------------------------- commands
    def enqueue(self, cmd: dict) -> None:
        """Queue one command from any thread; the UI thread applies it in drain()."""
        self._queue.put(cmd)

    def drain(self) -> int:
        """Apply every queued command (UI thread only). Returns how many were consumed."""
        if self.available and self._win is not None:
            from freefall.win.windows import virtual_screen

            x, y, width, height = virtual_screen()
            if width > 0 and height > 0 and ((x, y), (width, height)) != (self._origin, self._size):
                try:
                    self._clear()
                    self._discard_window()
                    self._build()
                    if self._hidden:
                        self._hide_window()
                except Exception as exc:
                    self.error = f"could not resize overlay: {exc}"
                    self._discard_window()
                    self.available = False
        consumed = 0
        while True:
            try:
                cmd = self._queue.get_nowait()
            except queue.Empty:
                break
            consumed += 1
            if not self.available or self._canvas is None or self._win is None:
                continue
            parsed = parse_command(cmd)
            if parsed is None:
                continue
            try:
                self._apply(parsed)
            except Exception:
                # One bad command (or a root torn down mid-pump) must not stop the panel.
                continue
        return consumed

    def _apply(self, cmd: dict) -> None:
        kind = cmd["kind"]
        if kind == "point":
            self._apply_point(cmd["x"], cmd["y"], cmd["label"], cmd["ttl"])
        elif kind == "circle":
            self._draw_circle(cmd["x"], cmd["y"], cmd["r"], cmd["ttl"])
        elif kind == "arrow":
            self._draw_arrow(cmd["x1"], cmd["y1"], cmd["x2"], cmd["y2"], cmd["ttl"])
        elif kind == "highlight":
            self._draw_highlight(cmd["x"], cmd["y"], cmd["w"], cmd["h"], cmd["ttl"])
        elif kind == "clear":
            self._clear()
        elif kind == "hide":
            self._hide_window()
        elif kind == "show":
            self._show_window()

    # ------------------------------------------------------------ marks
    def _new_mark(self, items: list[int]) -> int:
        self._next_mark += 1
        mark_id = self._next_mark
        self._marks[mark_id] = _Mark(items=list(items))
        return mark_id

    def _arm_mark(self, mark_id: int, ttl: float) -> None:
        mark = self._marks.get(mark_id)
        if mark is None:
            return
        mark.expires = expires_at(ttl, time.monotonic())
        if ttl > 0 and self._win is not None:
            mark.timer = self._win.after(
                max(1, int(ttl * 1000)), lambda mid=mark_id: self._expire(mid)
            )

    def _add_mark(self, items: list[int], ttl: float) -> int:
        mark_id = self._new_mark(items)
        self._arm_mark(mark_id, ttl)
        return mark_id

    def _expire(self, mark_id: int) -> None:
        mark = self._marks.pop(mark_id, None)
        if mark is None:
            return
        self._delete_items(mark.items)
        if mark_id == self._point_mark:
            self._point_mark = None
            self._cursor_items = []

    def _drop_mark(self, mark_id: int) -> None:
        mark = self._marks.pop(mark_id, None)
        if mark is None:
            return
        self._cancel_timer(mark.timer)
        self._delete_items(mark.items)

    def _cancel_timer(self, timer: str | None) -> None:
        if timer is None or self._win is None:
            return
        try:
            self._win.after_cancel(timer)
        except Exception:
            pass

    def _delete_items(self, items: list[int]) -> None:
        canvas = self._canvas
        if canvas is None:
            return
        for item in items:
            try:
                canvas.delete(item)
            except Exception:
                pass

    def _clear(self) -> None:
        self._cancel_animation()
        for mark_id in list(self._marks):
            mark = self._marks.pop(mark_id)
            self._cancel_timer(mark.timer)
            self._delete_items(mark.items)
        self._marks.clear()
        self._point_mark = None
        self._cursor_items = []

    # ------------------------------------------------------------ shapes
    def _draw_circle(self, x: float, y: float, r: float, ttl: float) -> None:
        self._ensure_visible()
        cx, cy = to_canvas(x, y, self._origin)
        item = self._canvas.create_oval(
            cx - r, cy - r, cx + r, cy + r, outline=GLOW, width=SHAPE_WIDTH
        )
        self._add_mark([item], ttl)

    def _draw_arrow(
        self, x1: float, y1: float, x2: float, y2: float, ttl: float
    ) -> None:
        self._ensure_visible()
        ax, ay = to_canvas(x1, y1, self._origin)
        bx, by = to_canvas(x2, y2, self._origin)
        item = self._canvas.create_line(
            ax, ay, bx, by, fill=ACCENT, width=SHAPE_WIDTH, arrow=tk.LAST,
            arrowshape=(18, 22, 8), capstyle=tk.ROUND, joinstyle=tk.ROUND,
        )
        self._add_mark([item], ttl)

    def _draw_highlight(
        self, x: float, y: float, w: float, h: float, ttl: float
    ) -> None:
        self._ensure_visible()
        hx, hy = to_canvas(x, y, self._origin)
        item = self._canvas.create_rectangle(
            hx, hy, hx + w, hy + h, outline=ACCENT, width=SHAPE_WIDTH
        )
        self._add_mark([item], ttl)

    # ------------------------------------------------------------- point
    def _apply_point(self, x: float, y: float, label: str, ttl: float) -> None:
        self._ensure_visible()
        self._cancel_animation()
        if self._point_mark is not None:
            self._drop_mark(self._point_mark)
            self._point_mark = None
            self._cursor_items = []
        target = to_canvas(x, y, self._origin)
        start = self._cursor_pos
        self._cursor_items = self._draw_cursor(start)
        self._point_mark = self._new_mark(self._cursor_items)
        self._anim_from = start
        self._anim_to = target
        self._anim_frame = 0
        self._anim_label = label
        self._anim_ttl = ttl
        if start == target:
            self._finish_point()
        else:
            self._anim_after = self._win.after(FLIGHT_MS, self._flight_step)

    def _draw_cursor(self, pos: tuple[int, int]) -> list[int]:
        x, y = pos
        points: list[float] = []
        for dx, dy in _CURSOR_POINTS:
            points.extend((x + dx, y + dy))
        item = self._canvas.create_polygon(
            points, fill=GLOW, outline=LABEL_BG, width=2, joinstyle=tk.ROUND
        )
        return [item]

    def _move_cursor(self, pos: tuple[int, int]) -> None:
        dx = pos[0] - self._cursor_pos[0]
        dy = pos[1] - self._cursor_pos[1]
        self._cursor_pos = pos
        if (dx or dy) and self._canvas is not None:
            for item in self._cursor_items:
                self._canvas.move(item, dx, dy)

    def _cancel_animation(self) -> None:
        if self._anim_after is not None:
            self._cancel_timer(self._anim_after)
            self._anim_after = None

    def _flight_step(self) -> None:
        self._anim_after = None
        if self._canvas is None:
            return
        self._anim_frame += 1
        t = min(1.0, self._anim_frame / FLIGHT_FRAMES)
        eased = 1.0 - (1.0 - t) ** 3
        sx, sy = self._anim_from
        tx, ty = self._anim_to
        pos = (int(round(sx + (tx - sx) * eased)), int(round(sy + (ty - sy) * eased)))
        self._move_cursor(pos)
        if self._anim_frame >= FLIGHT_FRAMES:
            self._finish_point()
        else:
            self._anim_after = self._win.after(FLIGHT_MS, self._flight_step)

    def _finish_point(self) -> None:
        self._anim_after = None
        mark = self._marks.get(self._point_mark) if self._point_mark is not None else None
        if mark is None:
            return
        self._move_cursor(self._anim_to)
        if self._anim_label:
            mark.items.extend(self._draw_label(self._anim_to, self._anim_label))
        self._arm_mark(self._point_mark, self._anim_ttl)

    def _draw_label(self, pos: tuple[int, int], text: str) -> list[int]:
        canvas = self._canvas
        px, py = pos
        text_item = canvas.create_text(
            0, 0, text=text, anchor="nw", font=LABEL_FONT, fill=LABEL_FG
        )
        bbox = canvas.bbox(text_item) or (0, 0, 0, 0)
        tw, th = max(1, bbox[2] - bbox[0]), max(1, bbox[3] - bbox[1])
        pad_x, pad_y = 10, 6
        box_w, box_h = tw + pad_x * 2, th + pad_y * 2
        width, height = self._size
        bx, by = px + 18, py + 22
        if bx + box_w > width - 4:
            bx = px - 18 - box_w
        if by + box_h > height - 4:
            by = py - 22 - box_h
        bx = max(4, min(bx, max(4, width - box_w - 4)))
        by = max(4, min(by, max(4, height - box_h - 4)))
        box_item = canvas.create_polygon(
            _rounded_points(bx, by, bx + box_w, by + box_h, 10),
            smooth=True, fill=LABEL_BG, outline=ACCENT, width=2,
        )
        canvas.tag_lower(box_item, text_item)
        canvas.coords(text_item, bx + pad_x, by + pad_y)
        return [box_item, text_item]

    # ------------------------------------------------------------ teardown
    def destroy(self) -> None:
        """Cancel timers and close the overlay Toplevel (never destroys the root)."""
        if self._win is not None:
            self._cancel_animation()
            for mark_id in list(self._marks):
                mark = self._marks.pop(mark_id)
                self._cancel_timer(mark.timer)
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None
            self._canvas = None
        self._marks.clear()
        self._point_mark = None
        self._cursor_items = []
        self._anim_label = ""
        self.available = False
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
