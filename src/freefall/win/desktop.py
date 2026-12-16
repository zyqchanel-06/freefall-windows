"""A desktop task session for the Windows panel: capture, modes, executor, overlay and Live.

One DesktopSession owns a capture loop (a display, or Private: one app window), a
line-command executor and a frame ring. It supports the four Freefall modes:

- dry-run     plan only; nothing is injected
- background  act through UI Automation / posted messages; the pointer never moves
- drive       real SendInput (the classic Live mode); Private focuses its window first
- guide       never acts: point and ink are drawn on the panel overlay

The same session serves the live (always-on voice) agent: its raw command
batches go through the same safety gate and executor as a planned task.
"""
from __future__ import annotations

import asyncio
import io
import math
import queue
import sys
import threading
import time
from uuid import uuid4
from typing import Any, Callable

from PIL import Image, ImageChops, ImageStat

from .. import instant
from ..act.executor import INPUT_VERBS, ExecResult, Executor
from ..act.mapping import Mapping
from ..act.quartz import DryRunBackend
from ..brain import Brain, BrainConfig, RunResult
from ..capture.backends import make_backend
from ..capture.capturer import Capturer
from ..capture.displays import cursor_position, pick_display
from ..capture.gate import ChangeGate, downscale
from ..capture.ring import FrameRing
from ..clock import SessionClock
from ..commands import ELEMENT_VERBS, GUIDE_VERBS, SHOW_VERBS, Command
from ..elements import ElementTable
from ..decide import get_decider
from ..providers import get_provider
from ..providers._http import aclose_all
from ..safety import KillSwitch, SafetyGate
from ..server.dispatch import SessionBrain
from ..server.session import NoModel
from ..tasks import TaskStore
from ..types import DisplayGeometry, Frame
from .windows import Window, foreground_window, from_hwnd, focus_window

MODES = ("dry-run", "background", "drive", "guide")

# UI Automation control types -> the AX role names the live Resolver scores.
_AX_ROLE = {
    "button": "AXButton", "edit": "AXTextField", "document": "AXTextArea", "text": "AXStaticText",
    "hyperlink": "AXLink", "checkbox": "AXCheckBox", "radiobutton": "AXRadioButton",
    "tabitem": "AXTab", "menuitem": "AXMenuItem", "combobox": "AXComboBox",
    "listitem": "AXRow", "list": "AXList", "window": "AXWindow", "pane": "AXGroup",
    "group": "AXGroup", "datagrid": "AXTable", "treeitem": "AXRow", "toolbar": "AXToolbar",
    "image": "AXImage", "menubar": "AXMenuBar", "menu": "AXMenu", "spinner": "AXStepper",
}

OVERLAY_LABEL = {
    "click": "点击", "double": "双击", "drag": "拖动", "scroll": "滚动", "move": "移动",
    "type": "输入", "press": "按键", "hold": "按住", "release": "松开", "inspect": "查看",
}


def normalize_mode(mode: str | None) -> str:
    """Map panel spellings (dry, live) to the four canonical mode names."""
    name = (mode or "dry").strip().lower()
    if name in ("dry", "dry-run", "dryrun", "dry_run"):
        return "dry-run"
    if name in ("background", "bg", "back", "后台"):
        return "background"
    if name in ("drive", "live", "foreground", "驱动"):
        return "drive"
    if name in ("guide", "指引"):
        return "guide"
    raise ValueError(f"unknown mode {mode!r}; use one of {MODES}")


class WindowCaptureBackend:
    """Private mode capture: the target window only, never the rest of the screen."""

    name = "window"

    def __init__(self, hwnd: int, snapshot=None):
        self.hwnd = int(hwnd)
        self.last_source = "print"
        self._snapshot = snapshot  # the Window whose geometry display() just returned

    def grab(self, display, max_edge: int) -> Image.Image:
        from .screen import window_image

        window = self._snapshot() if self._snapshot is not None else from_hwnd(self.hwnd)
        if window is None:
            raise LookupError(f"target window {self.hwnd} is gone")
        image, used = window_image(window, source="print")
        if self._snapshot is not None:
            current = from_hwnd(self.hwnd)
            if current is None or (current.pid, current.ax_root, current.rect) != (
                window.pid, window.ax_root, window.rect,
            ):
                raise OSError("Private window changed during PrintWindow; waiting for a fresh capture")
        self.last_source = used
        return downscale(image, max_edge) if max_edge else image


class PrivateDriveBackend:
    """SendInput that re-checks the Private target is in front before every event."""

    name = "sendinput-private"

    def __init__(self, session: "DesktopSession"):
        from ..act.windows import WindowsBackend

        self.s = session
        self.inner = WindowsBackend()
        self.display = None

    def post(self, e) -> None:
        import time

        from .windows import foreground_window as fg, window_at

        if e.kind == "key_up" or (e.kind == "mouse_up" and e.x is None):
            self.inner.post(e)
            return

        target = self.s.target_window()
        if target is None or target.minimized or window_geometry(target) != self.display:
            raise OSError("the Private target window is gone")
        current = fg()
        if current is None or current.hwnd != target.hwnd:
            if not focus_window(target):
                raise OSError("could not bring the target window to the foreground")
            time.sleep(0.02)
        current = fg()
        if current is None or current.hwnd != target.hwnd or current.rect != target.rect:
            raise OSError("the Private target moved or lost focus; capture it again")
        if e.x is not None and e.y is not None:
            hit = window_at(math.floor(e.x), math.floor(e.y))
            if hit is None or hit.hwnd != target.hwnd:
                raise OSError("the Private input point is outside the target window")
        self.inner.post(e)


def window_geometry(window: Window | None) -> DisplayGeometry:
    """The geometry of a window in physical screen pixels, for Mapping."""
    if window is None:
        raise LookupError("no target window")
    if window.minimized:
        raise OSError(f"window {window.hwnd} is minimized")
    x, y, w, h = window.rect
    if w <= 0 or h <= 0:
        raise OSError(f"window {window.hwnd} has an empty rectangle")
    return DisplayGeometry(display_id=0, x=float(x), y=float(y), width_pt=float(w), height_pt=float(h), scale=1.0)


class DesktopExecutor(Executor):
    """Executor with overlay marks, Guide refusal, Private focus and UIA background clicks."""

    def __init__(self, session: "DesktopSession", backend, *, mode: str, overlay=None, show_cursor: bool = True):
        live = mode in ("background", "drive")
        super().__init__(backend, session.clock, session.killswitch, live=live)
        self.s = session
        self.mode = mode
        self.overlay = overlay
        self.show_cursor = show_cursor
        self._automation = None

    # ------------------------------------------------------------ overlay
    def _overlay(self, cmd: dict) -> None:
        if self.overlay is not None:
            try:
                self.overlay.enqueue(cmd)
            except Exception:
                pass

    def _uia(self):
        if self._automation is None and sys.platform == "win32":
            try:
                from .uia import Automation

                self._automation = Automation()
            except Exception:
                return None
        return self._automation

    def _point_global(self, cmd: Command, frame: Frame) -> tuple[float, float] | None:
        m = Mapping.for_frame(frame)
        a = cmd.args
        if "element" in a and isinstance(a["element"], dict):
            el = a["element"]
            try:
                return m.to_global(el["x"] + el["w"] / 2, el["y"] + el["h"] / 2)
            except Exception:
                return None
        if "x" in a:
            return m.to_global(a["x"], a["y"])
        if "x1" in a:
            return m.to_global(a["x1"], a["y1"])
        return None

    def _show(self, cmd: Command, frame: Frame) -> ExecResult:
        """Draw a Guide line (point_at, ink verbs, inspect) on the overlay."""
        now = self.s.clock.now()
        m = Mapping.for_frame(frame)
        verb, a = cmd.verb, cmd.args
        if verb in ("point_at", "el_point"):
            pt = self._point_global(cmd, frame)
            if pt is None:
                return ExecResult(cmd, error="point without coordinates")
            self._overlay({"kind": "point", "x": pt[0], "y": pt[1], "label": a.get("label") or "", "ttl": 6.0})
        elif verb == "circle":
            gx, gy = m.to_global(a["x"], a["y"])
            scale = (m.width_pt / m.shot_w + m.height_pt / m.shot_h) / 2
            self._overlay({"kind": "circle", "x": gx, "y": gy, "r": max(4.0, a["r"] * scale), "ttl": 6.0})
        elif verb == "arrow":
            x1, y1 = m.to_global(a["x1"], a["y1"])
            x2, y2 = m.to_global(a["x2"], a["y2"])
            self._overlay({"kind": "arrow", "x1": x1, "y1": y1, "x2": x2, "y2": y2, "ttl": 6.0})
        elif verb == "highlight":
            x1, y1 = m.to_global(a["x"], a["y"])
            x2, y2 = m.to_global(a["x"] + a["w"], a["y"] + a["h"])
            self._overlay({"kind": "highlight", "x": min(x1, x2), "y": min(y1, y2),
                           "w": abs(x2 - x1), "h": abs(y2 - y1), "ttl": 6.0})
        elif verb == "clear":
            self._overlay({"kind": "clear"})
        elif verb == "inspect":
            x1, y1 = m.to_global(a["x"], a["y"])
            x2, y2 = m.to_global(a["x"] + a["w"], a["y"] + a["h"])
            self._overlay({"kind": "highlight", "x": min(x1, x2), "y": min(y1, y2),
                           "w": abs(x2 - x1), "h": abs(y2 - y1), "ttl": 1.2})
        return ExecResult(cmd, posted_t=now)

    async def execute(self, cmd: Command, frame: Frame) -> ExecResult:
        if cmd.verb in SHOW_VERBS or cmd.verb == "inspect":
            return self._show(cmd, frame)
        if self.mode == "guide":
            if cmd.verb not in GUIDE_VERBS:
                return ExecResult(cmd, error="guide_mode: Guide never acts")
            # say/done/note/task/wait stay legal in Guide (no input side effects).
            return await super().execute(cmd, frame)
        if self.killswitch.stopped:
            return ExecResult(cmd, error="stopped by kill switch")
        if self.s.private and self.mode in ("background", "drive") and cmd.verb in INPUT_VERBS | ELEMENT_VERBS:
            target = self.s.target_window()
            if target is None or target.minimized or window_geometry(target) != frame.display:
                return ExecResult(cmd, error="Private window changed; wait for a fresh capture")
            if self.s.capturer is not None and self.s.capturer.last_error:
                return ExecResult(cmd, error=f"Private capture unavailable: {self.s.capturer.last_error}")
        if cmd.verb in ELEMENT_VERBS:
            if self.mode == "dry-run":
                return ExecResult(cmd, posted_t=self.s.clock.now())
            if self.mode == "background":
                return self.s.execute_element(cmd)
        if self.mode == "background" and cmd.verb == "click":
            a = cmd.args
            if a.get("button", "left") == "left" and a.get("count", 1) == 1 and "x" in a:
                uia = self._uia()
                target = self.s.target_window()
                if uia is not None and target is not None:
                    try:
                        gx, gy = Mapping.for_frame(frame).to_global(a["x"], a["y"])
                        x0, y0, ww, hh = target.rect
                        used = None
                        if x0 <= gx < x0 + ww and y0 <= gy < y0 + hh:
                            used = uia.act_at(
                                math.floor(gx), math.floor(gy), pid=target.pid,
                                actions=("invoke", "toggle", "select", "expand"),
                                root_hwnd=target.ax_root or target.hwnd,
                            )
                    except Exception:
                        used = None
                    if used:
                        self.s.note_uia(used)
                        return ExecResult(cmd, posted_t=self.s.clock.now(), injected=True)
        if self.mode == "drive" and self.s.private and cmd.verb in INPUT_VERBS and cmd.verb != "wait":
            target = self.s.target_window()
            if target is None or not focus_window(target):
                return ExecResult(cmd, error="could not bring the target window to the foreground")
            await asyncio.sleep(0.02)
            if isinstance(self.backend, PrivateDriveBackend):
                self.backend.display = frame.display
        before_target = self.s.target_window() if self.mode == "background" else None
        before_frame = self.s.ring.newest() or frame
        try:
            res = await super().execute(cmd, frame)
        except OSError as exc:
            return ExecResult(cmd, error=str(exc))
        if self.mode == "background" and res.injected and cmd.verb in {"press", "click", "double", "type", "drag", "scroll"}:
            await self.s.report_background_feedback(before_frame, res.posted_t, before_target)
        if res.error is None and cmd.verb == "scroll":
            self.s.last_scroll = (self.s.clock.now(), cmd.args["dx"], cmd.args["dy"])
        if res.error is None and self.show_cursor and self.overlay is not None:
            pt = self._point_global(cmd, frame)
            if pt is not None and cmd.verb in OVERLAY_LABEL:
                self._overlay({"kind": "point", "x": pt[0], "y": pt[1],
                               "label": OVERLAY_LABEL.get(cmd.verb, ""), "ttl": 1.2})
        return res


class WindowsElementTables:
    def __init__(self, session):
        self.session = session
        self.current: ElementTable | None = None

    def for_frame(self, width, height):
        table = self.current
        return table if table is not None and table.fits(width, height) else None

    async def wait_for(self, seq, width, height, timeout=0.3):
        frame = self.session.ring.newest()
        if frame is None or frame.seq != seq:
            self.current = None
            return None
        rows = await self.session.ax_query(frame)
        elements = {i: row for i, row in enumerate(rows or (), 1) if row["rid"]}
        self.current = ElementTable(uuid4().hex, seq, width, height, elements) if elements else None
        return self.current


class LiveAudio:
    """Continuous microphone -> LiveAgent and agent voice -> speakers (PCM16 24 kHz)."""

    TARGET_RATE = 24000

    def __init__(self, session: "DesktopSession"):
        self.s = session
        self.error: str | None = None
        self._in = None
        self._out = None
        self._in_rate = self.TARGET_RATE
        self._stop = threading.Event()
        self._q: "queue.Queue[bytes]" = queue.Queue(maxsize=400)
        self._loop = None
        self._pump: threading.Thread | None = None
        self._suppress_mic_until = 0.0

    def start(self, agent, loop) -> str | None:
        try:
            import sounddevice as sd
        except Exception as exc:
            self.error = f"sounddevice unavailable: {exc}"
            return self.error
        self._loop = loop
        last: Exception | None = None
        for rate in (24000, 48000, 16000):
            try:
                def mic_cb(indata, frames, t, status, _rate=rate):
                    if self._stop.is_set() or time.monotonic() < self._suppress_mic_until:
                        return
                    pcm = bytes(indata)
                    if _rate != self.TARGET_RATE:
                        from ..audio.sources import resample

                        pcm = resample(pcm, _rate, self.TARGET_RATE)
                    try:
                        self._loop.call_soon_threadsafe(self._feed, pcm)
                    except Exception:
                        pass

                self._in = sd.RawInputStream(samplerate=rate, channels=1, dtype="int16",
                                             blocksize=int(rate * 0.03), callback=mic_cb)
                self._in.start()
                self._in_rate = rate
                break
            except Exception as exc:
                last = exc
                self._close_stream(self._in)
                self._in = None
        if self._in is None:
            self.error = f"microphone unavailable: {last}"
        try:
            self._out = sd.RawOutputStream(samplerate=self.TARGET_RATE, channels=1, dtype="int16", blocksize=0)
            self._out.start()
            self._pump = threading.Thread(target=self._play_loop, name="freefall-live-audio", daemon=True)
            self._pump.start()
        except Exception as exc:
            self._close_stream(self._out)
            self._out = None
            self.error = (self.error + "; " if self.error else "") + f"speaker unavailable: {exc}"
        return self.error

    def _feed(self, pcm: bytes) -> None:
        if self._stop.is_set() or time.monotonic() < self._suppress_mic_until:
            return
        agent = self.s.live
        if agent is not None:
            agent.feed_audio(pcm)

    def play(self, pcm: bytes) -> None:
        if self._out is None or not pcm:
            return
        try:
            self._q.put_nowait(pcm)
        except queue.Full:
            pass

    def _play_loop(self) -> None:
        while not self._stop.is_set():
            try:
                chunk = self._q.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                if self._out is not None:
                    duration = len(chunk) / (2 * self.TARGET_RATE)
                    self._suppress_mic_until = time.monotonic() + duration + 0.15
                    self._out.write(chunk)
                    self._suppress_mic_until = max(self._suppress_mic_until, time.monotonic() + 0.15)
            except Exception as exc:
                self.error = f"speaker: {exc}"
                return

    def stop(self) -> None:
        self._stop.set()
        for stream in (self._in, self._out):
            if stream is not None:
                try:
                    stream.abort()
                except Exception:
                    pass
        if self._pump is not None:
            self._pump.join(timeout=1.0)
        for stream in (self._in, self._out):
            self._close_stream(stream)
        self._in = self._out = None

    @staticmethod
    def _close_stream(stream) -> None:
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass


class DesktopSession:
    """Capture + executor + tasks for one Windows panel task or one Live session."""

    def __init__(
        self,
        cfg,
        *,
        mode: str = "dry-run",
        private: bool = False,
        target_hwnd: int | None = None,
        overlay=None,
        confirm: Callable[[object, object], bool] | None = None,
        on_event: Callable[[str, dict], None] | None = None,
        instant_state: dict | None = None,
        printer: Callable[[str], None] = print,
    ):
        self._printer = printer
        self.cfg = cfg
        self.mode = normalize_mode(mode)
        self.private = bool(private)
        self.target_hwnd = int(target_hwnd) if target_hwnd else None
        self.overlay = overlay
        self.confirm = confirm
        self.on_event = on_event
        self.instant_state = instant_state if instant_state is not None else {}
        self.clock = SessionClock()
        self.ring = FrameRing(cfg.ring_size)
        self.tasks = TaskStore()
        self.killswitch = KillSwitch()
        self.capturer: Capturer | None = None
        self.executor: DesktopExecutor | None = None
        self.monitor = None
        self.decider = None
        self._target: Window | None = None
        self._display = None
        self._display_window: Window | None = None
        self._started = False
        self.live = None
        self.live_audio: LiveAudio | None = None
        self.job = None
        self._live_action: asyncio.Task | None = None
        self._emergency_stop = threading.Event()
        self.current: int | None = None
        self.serial = 0
        self.cmd_id = ""
        self.state: dict[str, Any] = {}
        self.held: set[str] = set()
        self.local = True
        self.last_scroll = None
        self.status = "Listening"
        self.stopping = False
        self._stopped: set[int] = set()
        self._fresh_after: float | None = None
        self.guide_history: list[tuple[str, str]] = self.instant_state.setdefault("guide_history", [])
        self.uia_actions = 0
        self._elements = WindowsElementTables(self)
        self._uia_read = None
        self._uia_read_key = None
        self._uia_cache = None
        self.last_result: RunResult | None = None

    # ------------------------------------------------------------- targets
    def target_window(self) -> Window | None:
        if self.target_hwnd is None:
            return None
        window = from_hwnd(self.target_hwnd)
        if window is not None and self._target is not None:
            if (window.pid, window.ax_root) != (self._target.pid, self._target.ax_root):
                return None
        return window

    def _window_display(self) -> DisplayGeometry:
        # Remember the exact window snapshot: WindowCaptureBackend prints this
        # same snapshot, so the image and the Frame geometry cannot drift apart.
        window = self.target_window()
        self._display_window = window
        return window_geometry(window)

    def _resolve_target(self) -> None:
        window = None
        if self.target_hwnd:
            window = self.target_window()
            if window is None:
                raise LookupError(f"the chosen window (hwnd {self.target_hwnd}) is no longer open")
        if window is not None:
            self._target = window
            self.target_hwnd = int(window.hwnd)
        if self.private and window is None:
            raise ValueError("Private 模式需要先选择一个目标窗口")
        if self.mode == "background" and window is None:
            raise ValueError("后台模式需要先选择一个目标窗口 (target window)")

    def note_uia(self, action: str) -> None:
        self.uia_actions += 1
        self._uia_cache = None
        self._printer(f"  background: UI Automation {action}")

    @staticmethod
    def _target_pixels(frame: Frame, rect):
        m = Mapping.for_frame(frame)
        x, y, w, h = rect
        scale_x, scale_y = m.shot_w / m.width_pt, m.shot_h / m.height_pt
        bounds = (
            max(0, math.floor((x - m.origin_x) * scale_x)),
            max(0, math.floor((y - m.origin_y) * scale_y)),
            min(frame.width, math.ceil((x + w - m.origin_x) * scale_x)),
            min(frame.height, math.ceil((y + h - m.origin_y) * scale_y)),
        )
        if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
            return None
        with Image.open(io.BytesIO(frame.jpeg)) as image:
            return image.crop(bounds).convert("L").resize((96, 96))

    async def report_background_feedback(self, frame: Frame, posted_t: float, target: Window | None) -> None:
        try:
            baseline = await asyncio.to_thread(self._target_pixels, frame, target.rect) if target else None
            if baseline is not None:
                deadline = time.monotonic() + self.cfg.app_response_timeout_s
                while time.monotonic() < deadline:
                    sample = await self.ring.wait_for(
                        lambda f: f.t > posted_t and f.display == frame.display,
                        max(0.0, deadline - time.monotonic()),
                    )
                    current = self.target_window()
                    if sample is None or current is None or current.rect != target.rect:
                        break
                    posted_t = sample.t
                    pixels = await asyncio.to_thread(self._target_pixels, sample, target.rect)
                    if pixels is not None and ImageStat.Stat(ImageChops.difference(baseline, pixels)).mean[0] > 2:
                        return
        except (OSError, ValueError):
            pass
        self._printer("  background: no target-window change confirmed; switch to Drive if input did not take effect")

    def _on_emergency_stop(self) -> None:
        self._emergency_stop.set()
        self.killswitch.trigger("Esc pressed twice")
        self._printer("KILL SWITCH: Esc x2, stopping")

    def _live_emergency_stopped(self) -> bool:
        return self._emergency_stop.is_set() or self.killswitch.reason == "Esc pressed twice"

    @staticmethod
    def _scripted(spec: str | None) -> bool:
        return (spec or "").partition(":")[0].strip().lower() == "fake"

    def _scripted_allowed(self) -> bool:
        """Scripted models never act outside dry-run/Guide (upstream rule)."""
        return self.mode in ("dry-run", "guide") or (
            self.mode == "background" and self.private and self._target is not None
        )

    # ------------------------------------------------------------- UIA tree
    async def ax_query(self, frame: Frame | None = None) -> list[dict] | None:
        """UI Automation elements of the target window as Resolver candidates.

        Used by the live agent to resolve spoken targets ("the search field")
        without a macOS AX server or a vision grounder. Coordinates are in the
        newest frame's pixels. None means the tree could not be read.
        """
        if sys.platform != "win32" or self.executor is None:
            return None
        try:
            target = self.target_window() if self.target_hwnd else (
                None if self.private or self.mode == "background" else foreground_window()
            )
            if target is None:
                return None
            frame = frame or self.ring.newest()
            if frame is None:
                return None
            elements = await self._uia_snapshot(target, frame)
            if elements is None:
                return None
        except Exception:
            return None
        m = Mapping.for_frame(frame)
        if m.width_pt <= 0 or m.height_pt <= 0:
            return None
        sx, sy = frame.width / m.width_pt, frame.height / m.height_pt
        out: list[dict] = []
        for el in elements:
            x = (target.rect[0] + el["rect"][0] - m.origin_x) * sx
            y = (target.rect[1] + el["rect"][1] - m.origin_y) * sy
            w, h = el["rect"][2] * sx, el["rect"][3] * sy
            if w <= 0 or h <= 0 or not (0 <= x + w / 2 < frame.width and 0 <= y + h / 2 < frame.height):
                continue
            aid = el.get("aid") or ""
            out.append({
                "title": el.get("name", ""), "label": el.get("name", ""), "placeholder": aid, "id": aid,
                "value": el.get("value", ""), "role": _AX_ROLE.get(el.get("role", ""), "AXGroup"),
                "rid": el["rid"], "enabled": bool(el.get("enabled", True)),
                "password": bool(el.get("password", False)),
                "target": (target.hwnd, target.pid, target.ax_root, target.rect),
                "x": round(x, 1), "y": round(y, 1), "w": round(w, 1), "h": round(h, 1),
            })
        return out

    async def _uia_snapshot(self, target: Window, frame: Frame):
        key = (target.hwnd, target.pid, target.ax_root, target.rect, frame.display, frame.width, frame.height)
        cache = self._uia_cache
        if cache is not None and cache[0] == key and time.monotonic() - cache[1] < 0.25:
            return cache[2]
        if self._uia_read is None or self._uia_read.done():
            self._uia_read_key = key
            self._uia_read = asyncio.create_task(asyncio.to_thread(self._read_elements, target))
        if self._uia_read_key != key:
            return None
        elements = await asyncio.wait_for(asyncio.shield(self._uia_read), timeout=0.5)
        current = self.target_window() if self.target_hwnd else foreground_window()
        if current is None or (current.hwnd, current.pid, current.ax_root, current.rect) != key[:4]:
            return None
        self._uia_cache = (key, time.monotonic(), elements)
        return elements

    @staticmethod
    def _read_elements(target):
        from .uia import automation

        rows = []
        for element in automation().elements(target, max_elements=120):
            row = element.to_dict()
            # to_dict() omits empty/False optional fields; the table rows below
            # are consumed with direct indexing in places, so make the shape
            # uniform here.
            row.setdefault("aid", "")
            row.setdefault("password", False)
            rows.append(row)
        return rows

    def execute_element(self, cmd: Command) -> ExecResult:
        table = self._elements.current
        row = table.get(cmd.args["el"]) if table is not None and table.table == cmd.args["table"] else None
        target = self.target_window()
        if target is None or row is None or row["target"] != (target.hwnd, target.pid, target.ax_root, target.rect):
            return ExecResult(cmd, error="element table is stale; observe the target window again")
        if self.killswitch.stopped:
            return ExecResult(cmd, error="stopped by kill switch")
        uia = self.executor._uia()
        if uia is None:
            return ExecResult(cmd, error="UI Automation unavailable")
        actions = {
            "el_press": ("invoke", "toggle", "select", "expand"),
            "el_type": ("set_value",),
            "el_focus": ("focus",),
        }
        try:
            matches = [el for el in uia.elements(target, max_elements=120) if el.rid == row["rid"]]
            if len(matches) != 1:
                raise ValueError("element identity changed")
            element = matches[0]
            if not element.enabled or element.offscreen or element.password or element.name != row["title"]:
                raise ValueError("element is unavailable or changed")
            action = next((name for name in actions.get(cmd.verb, ()) if name in element.actions), None)
            if action is None:
                raise ValueError("the element does not support this background action")
            current = self.target_window()
            if self.killswitch.stopped or current is None or current.rect != target.rect:
                raise ValueError("target changed or input was stopped")
            used = uia.act(element, action, cmd.args.get("text"))
        except Exception as exc:
            return ExecResult(cmd, error=str(exc))
        self.note_uia(used)
        return ExecResult(cmd, posted_t=self.clock.now(), injected=True)

    # --------------------------------------------------------------- start
    async def open(self) -> None:
        if self._started:
            return
        cfg = self.cfg
        self._resolve_target()
        if self.private:
            if self._target is None:
                raise ValueError("Private 模式需要先选择一个目标窗口")
            # Fail early (and never fall back to a screen grab of this rectangle).
            window_geometry(self._target)
            display = self._window_display
            backend = WindowCaptureBackend(self._target.hwnd, snapshot=lambda: self._display_window)
        else:
            display = pick_display(cfg.display)
            backend = make_backend("auto", [])
            self._display = display
        self.capturer = Capturer(
            backend, display, self.clock, self.ring,
            fps=cfg.fps, max_edge=cfg.max_edge, jpeg_quality=cfg.jpeg_quality,
            gate=ChangeGate(cfg.change_threshold, cfg.heartbeat_s),
        ).start()
        fresh = await self.ring.wait_first(timeout=8.0)
        if fresh is None:
            err = self.capturer.last_error if self.capturer else None
            await self.close()
            raise RuntimeError(f"capture produced no frame{': ' + err if err else ''}")
        from ..cli import _vendor_has_key

        spec = cfg.decider
        if not _vendor_has_key(cfg, spec):
            spec = "local"
        self.decider = get_decider(spec, cfg)
        target = self._target
        if self.mode == "background":
            from .background import BackgroundBackend

            backend_in = BackgroundBackend(self.target_window)
        elif self.mode == "drive":
            from ..act.windows import WindowsBackend

            try:
                backend_in = PrivateDriveBackend(self) if self.private else WindowsBackend()
            except Exception as exc:
                await self.close()
                raise RuntimeError(f"input backend unavailable: {exc}") from exc
        else:
            backend_in = DryRunBackend()
        self.executor = DesktopExecutor(self, backend_in, mode=self.mode, overlay=self.overlay, show_cursor=True)
        if self.mode in ("drive", "background"):
            from ..act.interrupt import UserInputMonitor

            self.monitor = UserInputMonitor(
                self.killswitch, on_user_input=None,
                on_kill=self._on_emergency_stop,
            ).start()
            if self.monitor.error:
                await self.close()
                raise RuntimeError(f"refusing {self.mode} mode without the input monitor: {self.monitor.error}")
            else:
                self._printer("input tap on: Esc twice within 1 s stops everything")
        if self.private and target is not None:
            where = f"window {target.title!r} ({target.exe})"
        else:
            where = "the screen"
            if target is not None:
                where += f"; target window {target.title!r} ({target.exe})"
        self._printer(f"capture: {self.capturer.backend.name} of {where}; mode={self.mode}" + (", private" if self.private else ""))
        self._started = True

    async def close(self) -> None:
        self._uia_cache = None
        self._elements.current = None
        if self._uia_read is not None:
            self._uia_read.cancel()
            await asyncio.gather(self._uia_read, return_exceptions=True)
            self._uia_read = None
        try:
            await self.live_stop(notify=False)
        except Exception:
            pass
        job, self.job = self.job, None
        if job is not None and not job.done():
            job.cancel()
            try:
                await job
            except BaseException:
                pass
        if self.executor is not None:
            try:
                self.executor.release_all()
            except Exception:
                pass
        if self.monitor is not None:
            try:
                self.monitor.stop()
            except Exception:
                pass
        if self.capturer is not None:
            try:
                self.capturer.stop()
            except Exception:
                pass
        try:
            self.tasks.close()
        except Exception:
            pass
        try:
            await aclose_all()
        except Exception:
            pass
        self._started = False

    # ------------------------------------------------------------- brains
    def _brain_config(self) -> BrainConfig:
        cfg = self.cfg
        return BrainConfig(
            max_turns=cfg.max_turns, max_seconds=cfg.max_seconds, max_tokens=cfg.max_tokens,
            frames_per_turn=cfg.frames_per_turn, app_response_timeout_s=cfg.app_response_timeout_s,
            coordinate_space=cfg.coordinate_space,
            # Windows background mode never uses SendInput: its UIA/PostMessage
            # sink cannot reach system shortcuts, so the macOS-focused
            # background prompt/refusal rules stay off.
            dry_run=self.mode == "dry-run", guide=self.mode == "guide", background=False,
        )

    def _gate(self) -> SafetyGate:
        cfg = self.cfg
        live = self.mode in ("background", "drive")

        async def ask(cmd, verdict):
            if self.confirm is None:
                return False
            try:
                return bool(await asyncio.to_thread(self.confirm, cmd, verdict))
            except Exception:
                return False

        return SafetyGate(
            self.decider, threshold=cfg.risk_threshold, timeout_s=cfg.risk_timeout_s,
            mode=cfg.risk_check if not live else "mutating", confirm=ask, live=live,
            confirmations=cfg.confirmations,
        )

    def _planner_brain(self) -> Brain:
        provider = get_provider(self.cfg.provider, self.cfg)
        brain = Brain(
            provider=provider, decider=self.decider, ring=self.ring, executor=self.executor,
            gate=self._gate(), clock=self.clock, tasks=self.tasks, killswitch=self.killswitch,
            printer=self._printer, cursor=cursor_position, ax_chain=None, config=self._brain_config(),
            elements=self._elements if self.target_hwnd and self.mode != "drive" else None,
        )
        if self.mode == "guide" and self.guide_history:
            brain.hints.append("Earlier in this conversation (oldest first):\n" + "\n".join(
                f"- User asked: {q!r}; you answered: {a}" for q, a in self.guide_history[-6:]))
        return brain

    def _raw_brain(self) -> SessionBrain:
        return SessionBrain(
            provider=NoModel(), decider=self.decider, ring=self.ring, executor=self.executor,
            gate=self._gate(), clock=self.clock, tasks=self.tasks, printer=self._printer,
            pointer=None, elements=None, telemetry=None, config=self._brain_config(),
        )

    # ------------------------------------------------------------- running
    async def run_task(self, text: str) -> RunResult:
        text = (text or "").strip()
        if not text:
            return RunResult("error", error="nothing to do")
        # "again" only within the last 15 s: keep absolute monotonic marks in
        # instant_state and convert them to this session's clock (each task has
        # its own SessionClock that starts at 0).
        stored = self.instant_state.get("last_scroll")
        last_scroll = None
        if stored:
            try:
                last_scroll = (float(stored[0]) - self.clock.t0_mono, int(stored[1]), int(stored[2]))
            except Exception:
                last_scroll = None
        intent = instant.match(text, last_scroll=last_scroll, now=self.clock.now())
        if intent is None and self._scripted(self.cfg.provider) and not self._scripted_allowed():
            error = "the scripted provider (fake:) runs in dry-run only; pick a real model for Background or Drive"
            self._printer(f"error: {error}")
            return RunResult("error", error=error)
        await self.open()
        self.killswitch = KillSwitch()
        if self.executor is not None:
            self.executor.killswitch = self.killswitch
        if self.monitor is not None:
            self.monitor.killswitch = self.killswitch
        self._printer(f"task: {text}")
        if intent is not None:
            result = await self._run_instant(intent, text)
        else:
            brain = self._planner_brain()
            try:
                async with asyncio.timeout(self.cfg.max_seconds):
                    result = await brain.run(text)
            except TimeoutError:
                result = RunResult("timeout", error="task exceeded its time limit")
            if self.mode == "guide":
                shown = "; ".join(brain.said) or "; ".join(
                    c for c in brain.confirmed if c.split(" ", 1)[0] in
                    ("point", "circle", "arrow", "highlight", "clear", "inspect")
                ) or "(nothing)"
                self.guide_history.append((text[:300], shown[:600]))
                del self.guide_history[:-6]
        if self.last_scroll is not None:
            self.instant_state["last_scroll"] = (
                self.clock.t0_mono + self.last_scroll[0], self.last_scroll[1], self.last_scroll[2])
        self.last_result = result
        if result.status == "unverified":
            self._printer(f"result: unverified after {result.turns} turn(s): {result.summary}" + (f" ({result.error})" if result.error else ""))
        else:
            self._printer(f"result: {result.status} after {result.turns} turn(s), {result.commands} command(s)"
                  + (f": {result.summary}" if result.summary else "") + (f" [{result.error}]" if result.error else ""))
        return result

    async def _run_instant(self, intent, text: str) -> RunResult:
        if self.mode == "guide":
            self._printer("instant: Guide mode never acts; switch to Background or Drive to run it")
            return RunResult("error", error="guide_mode: Guide mode never acts")
        frame = self.ring.newest() or await self.ring.wait_first(timeout=5.0)
        if frame is None:
            return RunResult("error", error="no frames captured")
        pointer = None
        if intent.kind == "click":
            try:
                gx, gy = cursor_position()
                pointer = Mapping.for_frame(frame).to_shot(gx, gy)
            except Exception:
                pointer = None
        try:
            lines = instant.plan(intent, frame.width, frame.height, pointer)
        except instant.InstantError as exc:
            self._printer(f"instant: {exc}")
            return RunResult("error", error=str(exc))
        self._printer("instant: " + "; ".join(lines))
        brain = self._raw_brain()
        try:
            await brain.raw(lines)
        except Exception as exc:
            try:
                self.executor.release_all()
            except Exception:
                pass
            return RunResult("error", error=f"{type(exc).__name__}: {exc}")
        failed = [t for t in brain.timings if t.extra.get("error") or t.extra.get("verdict") == "deny"]
        error = None
        if failed:
            error = failed[0].extra.get("error") or "denied by the safety gate"
        return RunResult("error" if failed else "done", summary="; ".join(brain.confirmed) or "instant command",
                         turns=0, commands=len(lines), timings=list(brain.timings), error=error)

    # --------------------------------------------------------------- tasks
    async def fresh(self) -> None:
        if self._fresh_after is not None:
            await self.ring.wait_for(lambda f: f.t > self._fresh_after, 5)
            self._fresh_after = None

    def describe(self, t) -> dict:
        if t is None:
            raise ValueError("unknown task")
        return dict(task_id=t.id, title=t.title, state="stopped" if t.id in self._stopped else t.status,
                    notes=self.tasks.notes(t.id))

    async def publish_tasks(self) -> None:
        pass

    async def label(self, value: str) -> None:
        self.status = value

    # ---------------------------------------------------------------- live
    async def start_live(self, provider: str | None = None) -> str:
        await self.open()
        if self.live is not None:
            return self.live.backend.name
        from ..config import split_spec
        from ..live import LiveAgent, ProviderGrounder, Resolver, make_backend

        spec = provider or self.cfg.live_provider
        vendor, _model = split_spec(spec)
        kw: dict[str, Any] = {"silence_ms": self.cfg.live_silence_ms}
        if vendor in ("openai", "openai-realtime", "realtime", "qwen", "qwen-omni", "dashscope"):
            kw["speak"] = True
        backend = make_backend(spec, self.cfg, **kw)
        grounder = None
        if self.cfg.grounder:
            try:
                grounder = ProviderGrounder(self.cfg.grounder, self.cfg)
            except Exception as exc:
                self._printer(f"live grounder unavailable: {exc}")
        resolver = Resolver(self.ax_query, grounder, self.ring.newest, chooser=self.decider)
        agent = LiveAgent(self, backend, resolver, self.decider)
        await agent.start()
        self.live = agent
        self.live_audio = LiveAudio(self)
        audio_error = self.live_audio.start(agent, asyncio.get_running_loop())
        if audio_error:
            self._printer(f"live audio: {audio_error}")
        await self.emit("live.state", on=True, provider=backend.name, fps=backend.max_fps, audio_rate=24000)
        return backend.name

    async def live_stop(self, notify: bool = True, *, disconnected: bool = False) -> None:
        agent, self.live = self.live, None
        if self.job is not None or self._live_action is not None:
            await self.stop()
        audio, self.live_audio = self.live_audio, None
        if audio is not None:
            audio.stop()
        if agent is None:
            return
        try:
            await agent.close()
        finally:
            if notify:
                detail = {"error": "live session closed"} if disconnected else {}
                await self.emit("live.state", on=False, provider=agent.backend.name, **detail)

    async def live_act(self, lines: list[str]) -> list[str]:
        if self._live_emergency_stopped():
            return ["stopped: Esc pressed twice"]
        if self.stopping or self._live_action is not None or (self.job and not self.job.done()):
            return ["busy: a delegated task is running (task stop to cancel it)"]
        self._live_action = asyncio.current_task()
        try:
            return await self._live_act(lines)
        finally:
            self._live_action = None

    async def _live_act(self, lines: list[str]) -> list[str]:
        if self.mode == "guide":
            return ["denied: guide mode never acts"]
        backend_name = getattr(getattr(self.live, "backend", None), "name", "")
        if self._scripted(backend_name) and not self._scripted_allowed():
            return ["denied: the scripted live model runs in dry-run only"]
        await self.fresh()
        if self.ring.newest() is None and not await self.ring.wait_first(timeout=5.0):
            return ["error: no screen frame"]
        if self._live_emergency_stopped():
            return ["stopped: Esc pressed twice"]
        # Each live batch gets a fresh kill switch, like the server's per-brain
        # executor: one denied/failed line must not lock the rest of the live
        # session out. (A real Esc x2 still stops the current batch.)
        self.killswitch = KillSwitch()
        if self.executor is not None:
            self.executor.killswitch = self.killswitch
        if self.monitor is not None:
            self.monitor.killswitch = self.killswitch
        if self._live_emergency_stopped():
            return ["stopped: Esc pressed twice"]
        brain = self._raw_brain()
        try:
            confirmed = await brain.raw([str(line) for line in lines])
        except Exception as exc:
            try:
                self.executor.release_all()
            except Exception:
                pass
            return [f"error: {type(exc).__name__}: {exc}"]
        return [str(c) for c in confirmed] or ["no result"]

    async def stop(self) -> None:
        self.stopping = True
        self._fresh_after = self.clock.now()
        action = self._live_action
        if action is not None and action is not asyncio.current_task():
            action.cancel()
            await asyncio.gather(action, return_exceptions=True)
        job, self.job = self.job, None
        if job is not None and not job.done():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        if self.current is not None:
            self._stopped.add(self.current)
            self.tasks.done(self.current)
            self.current = None
        self.stopping = False
        await self.publish_tasks()

    async def start(self, text: str, **kw):  # noqa: F811 - LiveAgent delegate entry
        if self.live is None:
            raise ValueError("start() is only available while a live session is running")
        if self._live_emergency_stopped():
            raise ValueError("stopped: Esc pressed twice")
        if self.stopping or self._live_action is not None or (self.job and not self.job.done()):
            raise ValueError("busy, stop the active task first")
        if self._scripted(self.cfg.provider) and not self._scripted_allowed():
            raise ValueError("the scripted provider (fake:) runs in dry-run only")
        agent = self.live
        await self.fresh()
        if self.live is not agent or self._live_emergency_stopped():
            raise ValueError("stopped: live session is no longer active")
        if self.stopping or self._live_action is not None or (self.job and not self.job.done()):
            raise ValueError("busy, stop the active task first")
        t = self.tasks.add(text, activate=True)
        self._stopped.discard(t.id)
        self.current = t.id
        self.job = asyncio.create_task(self._delegate(t.id, text))
        return self.describe(t)

    async def _delegate(self, task_id: int, text: str) -> None:
        try:
            brain = self._planner_brain()
            async with asyncio.timeout(self.cfg.max_seconds):
                result = await brain.run(text)
            self.tasks.note((result.summary or result.status)[:500], task_id)
            self._printer(f"delegated task #{task_id}: {result.status} {result.summary or ''}")
        except asyncio.CancelledError:
            self._stopped.add(task_id)
            self.tasks.note("stopped", task_id)
            raise
        except Exception as exc:
            self.tasks.note(f"{type(exc).__name__}: {exc}"[:300], task_id)
        finally:
            self.current = None
            self.tasks.done(task_id)

    # --------------------------------------------------------------- emit
    def overlay_cmd(self, cmd: dict) -> None:
        if self.overlay is not None:
            try:
                self.overlay.enqueue(cmd)
            except Exception:
                pass

    async def emit(self, kind: str, **data) -> None:
        if kind == "ink.draw":
            self._emit_ink(data)
        elif kind == "live.transcript":
            if data.get("final"):
                role = "你" if data.get("role") == "user" else "鲸鲸"
                text = str(data.get("text") or "").strip()
                if text:
                    self._printer(f"live {role}: {text[-400:]}")
        elif kind == "live.state":
            state = "on" if data.get("on") else "off"
            err = f" ({data['error']})" if data.get("error") else ""
            self._printer(f"live: {state} {data.get('provider', '')}{err}")
        elif kind == "say":
            self._printer(f'say: "{data.get("text", "")}"')
        elif kind == "error":
            self._printer(f"error: {data.get('message') or data.get('code') or 'live error'}")
        elif kind in ("task.updated", "computer.safety.started", "computer.safety.finished", "clock.report", "live.activity"):
            pass
        if self.on_event is not None:
            try:
                self.on_event(kind, data)
            except Exception:
                pass

    def _emit_ink(self, data: dict) -> None:
        frame = self.ring.newest()
        if frame is None:
            return
        m = Mapping.for_frame(frame)
        shape = data.get("shape")
        p = data.get("params") or {}
        raw_ttl = data.get("ttl_ms")
        try:
            ttl = 1.2 if raw_ttl is None else max(0.0, float(raw_ttl) / 1000.0)
        except (TypeError, ValueError):
            ttl = 1.2
        if shape == "rect" and all(k in p for k in ("x", "y", "w", "h")):
            x1, y1 = m.to_global(p["x"], p["y"])
            x2, y2 = m.to_global(p["x"] + p["w"], p["y"] + p["h"])
            self.overlay_cmd({"kind": "highlight", "x": min(x1, x2), "y": min(y1, y2),
                              "w": abs(x2 - x1), "h": abs(y2 - y1), "ttl": ttl})
        elif shape == "circle" and all(k in p for k in ("x", "y", "w", "h")):
            gx, gy = m.to_global(p["x"] + p["w"] / 2, p["y"] + p["h"] / 2)
            scale = (m.width_pt / m.shot_w + m.height_pt / m.shot_h) / 2
            self.overlay_cmd({"kind": "circle", "x": gx, "y": gy, "r": max(6.0, p["w"] * scale / 2), "ttl": ttl})
        elif shape == "arrow" and all(k in p for k in ("x1", "y1", "x2", "y2")):
            x1, y1 = m.to_global(p["x1"], p["y1"])
            x2, y2 = m.to_global(p["x2"], p["y2"])
            self.overlay_cmd({"kind": "arrow", "x1": x1, "y1": y1, "x2": x2, "y2": y2, "ttl": ttl})

    async def emit_media(self, kind: int, payload: bytes) -> None:
        if kind == 3 and self.live_audio is not None and payload:
            self.live_audio.play(payload)
