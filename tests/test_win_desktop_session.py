"""Windows desktop session core: modes, Guide overlay commands, Private capture, pixels."""
from __future__ import annotations

import asyncio
import sys

import pytest
from PIL import Image

from freefall.act.quartz import DryRunBackend
from freefall.capture.capturer import Capturer
from freefall.capture.gate import ChangeGate
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import Command, parse_line
from freefall.config import Config
from freefall.decide.local import LocalDecider
from freefall.types import DisplayGeometry, Frame
from freefall.win.desktop import (
    DesktopExecutor,
    DesktopSession,
    LiveAudio,
    WindowCaptureBackend,
    normalize_mode,
    window_geometry,
)
from freefall.win.windows import Window


class Sink:
    def __init__(self) -> None:
        self.cmds: list[dict] = []

    def enqueue(self, cmd: dict) -> None:
        self.cmds.append(cmd)


def make_frame(width: int = 100, height: int = 100) -> Frame:
    return Frame(jpeg=b"jpeg", width=width, height=height, t=0.0,
                 display=DisplayGeometry(0, 0.0, 0.0, float(width), float(height), 1.0))


def make_window(rect=(10, 10, 100, 100)) -> Window:
    return Window(hwnd=1, pid=2, ax_root=1, exe="x.exe", title="Fixture", class_name="c",
                  rect=rect, client=rect, visible=True, minimized=False, foreground=False,
                  cloaked=False, tool=False, enabled=True)


def make_session(mode: str, sink=None) -> DesktopSession:
    s = DesktopSession(Config(provider="fake:demo", decider="local"), mode=mode, overlay=sink)
    s.decider = LocalDecider()
    s.executor = DesktopExecutor(s, DryRunBackend(), mode=s.mode, overlay=sink)
    return s


def test_planner_and_raw_brains_print_through_the_session_printer():
    session = make_session("dry-run")
    try:
        session.decider = LocalDecider()
        assert session._planner_brain().print == session._printer
        assert session._raw_brain().print == session._printer
    finally:
        session.tasks.close()


def test_capturer_clears_previous_error_on_a_successful_grab():
    from freefall.capture.capturer import Capturer
    from freefall.capture.gate import ChangeGate
    from freefall.capture.ring import FrameRing
    from freefall.clock import SessionClock

    class Backend:
        name = "fake"

        def grab(self, display, max_edge):
            return Image.new("RGB", (20, 10), "white")

    capturer = Capturer(
        Backend(), DisplayGeometry(0, 0.0, 0.0, 20.0, 10.0, 1.0),
        SessionClock(), FrameRing(), gate=ChangeGate(),
    )
    capturer.last_error = "old failure"
    assert capturer.capture_once() is not None
    assert capturer.last_error is None


def test_ax_query_accepts_elements_without_optional_fields(monkeypatch):
    session = make_session("dry-run")
    window = make_window()
    session.target_hwnd = window.hwnd
    session._target = window
    frame = make_frame(200, 100)
    session.ring.push(frame)
    rows = [{
        "i": 1, "rid": "42.1", "role": "button", "name": "Apply", "value": "",
        "enabled": True, "rect": [0, 0, 10, 10], "actions": ["invoke"],
    }]

    async def snapshot(target, f):
        return rows

    monkeypatch.setattr(session, "_uia_snapshot", snapshot)
    monkeypatch.setattr(session, "target_window", lambda: window)
    cands = asyncio.run(session.ax_query(frame))
    assert cands and cands[0]["id"] == "" and cands[0]["password"] is False
    assert cands[0]["role"] == "AXButton" and cands[0]["title"] == "Apply"
    session.tasks.close()


def test_ax_query_does_not_read_foreground_when_selected_window_disappears(monkeypatch):
    session = make_session("guide")
    session.private = True
    session.target_hwnd = 1
    monkeypatch.setattr(session, "target_window", lambda: None)
    queries = []
    monkeypatch.setattr("freefall.win.desktop.foreground_window", lambda: queries.append("foreground"))
    monkeypatch.setattr(session.executor, "_uia", lambda: object())

    assert asyncio.run(session.ax_query()) is None
    assert queries == []


def test_selected_window_rejects_reused_handle(monkeypatch):
    from dataclasses import replace

    session = make_session("background")
    session._target = make_window()
    session.target_hwnd = session._target.hwnd
    reused = replace(session._target, pid=999)
    monkeypatch.setattr("freefall.win.desktop.from_hwnd", lambda hwnd: reused)

    assert session.target_window() is None


def test_live_batch_preserves_escape_stop():
    session = make_session("dry")
    session.killswitch.on_escape(1.0)
    session.killswitch.on_escape(1.1)
    assert "stopped" in asyncio.run(session.live_act(["click 10 10"]))[0]


def test_background_reports_rejected_post(monkeypatch):
    from freefall.win import background
    from types import SimpleNamespace

    backend = background.BackgroundBackend(make_window())
    monkeypatch.setattr(background, "user32", SimpleNamespace(PostMessageW=lambda *args: False))
    with pytest.raises(OSError, match="PostMessage"):
        backend._post(1, background.WM_KEYDOWN, 67, 0)
    assert backend.dropped == 1


def test_live_audio_closes_streams_that_fail_to_start(monkeypatch):
    from types import SimpleNamespace

    streams = []

    class Stream:
        closed = False

        def __init__(self, **kwargs):
            streams.append(self)

        def start(self):
            raise OSError("device busy")

        def close(self):
            self.closed = True

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
        RawInputStream=Stream, RawOutputStream=Stream,
    ))
    audio = LiveAudio(make_session("dry"))
    assert "device busy" in audio.start(None, None)
    assert len(streams) == 4
    assert all(stream.closed for stream in streams)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows client coordinate mapping")
def test_background_rejects_failed_screen_to_client(monkeypatch):
    from freefall.win import background

    monkeypatch.setattr(background.user32, "ScreenToClient", lambda *args: False)
    monkeypatch.setattr(background.user32, "ChildWindowFromPointEx", lambda *args: 0)
    with pytest.raises(OSError, match="ScreenToClient"):
        background.BackgroundBackend(make_window())._target_at(20, 20)


def test_live_batch_reserves_executor_before_waiting(monkeypatch):
    async def run():
        session = make_session("dry")
        session.live = object()
        waiting = asyncio.Event()
        resume = asyncio.Event()

        async def fresh():
            waiting.set()
            await resume.wait()

        monkeypatch.setattr(session, "fresh", fresh)
        batch = asyncio.create_task(session.live_act(["click 10 10"]))
        try:
            await asyncio.wait_for(waiting.wait(), 1)
            with pytest.raises(ValueError, match="busy"):
                await asyncio.wait_for(session.start("delegate"), 0.1)
        finally:
            batch.cancel()
            await asyncio.gather(batch, return_exceptions=True)

    asyncio.run(run())


@pytest.mark.parametrize("raw,expected", [
    ("dry", "dry-run"), ("dry-run", "dry-run"), ("background", "background"), ("bg", "background"),
    ("drive", "drive"), ("live", "drive"), ("guide", "guide"),
])
def test_normalize_mode(raw, expected):
    assert normalize_mode(raw) == expected


def test_normalize_mode_rejects_unknown():
    with pytest.raises(ValueError):
        normalize_mode("turbo")


def test_guide_shows_marks_and_refuses_actions():
    sink = Sink()
    s = make_session("guide", sink)
    f = make_frame()
    m = s.executor

    async def run(line: str):
        cmd = parse_line(line, width=f.width, height=f.height)
        assert isinstance(cmd, Command), line
        return await m.execute(cmd, f)

    try:
        res = asyncio.run(run('point 10 20 "click here"'))
        assert res.error is None
        point = sink.cmds[-1]
        assert point["kind"] == "point" and point["label"] == "click here"
        assert point["x"] == 10.5 and point["y"] == 20.5

        assert asyncio.run(run("circle 50 40 10")).error is None
        assert sink.cmds[-1]["kind"] == "circle" and sink.cmds[-1]["r"] == 10.0

        assert asyncio.run(run("highlight 10 10 20 30")).error is None
        hl = sink.cmds[-1]
        assert hl["kind"] == "highlight" and (hl["w"], hl["h"]) == (20.0, 30.0)

        assert asyncio.run(run("arrow 0 0 30 30")).error is None
        assert sink.cmds[-1]["kind"] == "arrow"

        assert asyncio.run(run("inspect 10 10 20 20")).error is None
        assert sink.cmds[-1]["kind"] == "highlight"

        assert asyncio.run(run("clear")).error is None
        assert sink.cmds[-1] == {"kind": "clear"}

        for allowed in ('say "hello"', "wait 10", 'note "remember"', 'done "finished"'):
            res_allowed = asyncio.run(run(allowed))
            assert res_allowed.error is None, allowed

        denied = asyncio.run(run("click 10 10"))
        assert denied.error == "guide_mode: Guide never acts"
        denied_type = asyncio.run(run('type "hi"'))
        assert denied_type.error and denied_type.error.startswith("guide_mode")
    finally:
        s.tasks.close()


def test_dry_run_shows_companion_cursor_at_mapped_point():
    sink = Sink()
    s = make_session("dry-run", sink)
    f = Frame(jpeg=b"jpeg", width=100, height=100, t=0.0,
              display=DisplayGeometry(0, 100.0, 50.0, 200.0, 200.0, 1.0))
    try:
        cmd = parse_line("click 10 20", width=f.width, height=f.height)
        res = asyncio.run(s.executor.execute(cmd, f))
        assert res.error is None
        assert sink.cmds[-1]["kind"] == "point"
        assert sink.cmds[-1]["label"] == "点击"
        assert abs(sink.cmds[-1]["x"] - (100.0 + 10.5 * 2)) < 1e-6
    finally:
        s.tasks.close()


def test_ink_from_live_find_maps_circle_radius():
    sink = Sink()
    s = make_session("dry-run", sink)
    f = make_frame()
    s.ring.push(f)
    try:
        s._emit_ink({"shape": "circle", "params": {"x": 10, "y": 10, "w": 20, "h": 20}, "ttl_ms": 900})
        cmd = sink.cmds[-1]
        assert cmd["kind"] == "circle"
        assert (cmd["x"], cmd["y"]) == (20.5, 20.5)
        assert cmd["r"] == 10.0
        assert 0.2 <= cmd["ttl"] <= 1.0
    finally:
        s.tasks.close()


def test_window_geometry_is_the_window_rectangle():
    geo = window_geometry(make_window((10, 20, 300, 200)))
    assert (geo.x, geo.y, geo.width_pt, geo.height_pt, geo.scale) == (10.0, 20.0, 300.0, 200.0, 1.0)
    with pytest.raises(LookupError):
        window_geometry(None)


def test_private_capture_uses_print_only(monkeypatch):
    calls = {}

    def fake_window_image(window, *, source="auto"):
        calls["source"] = source
        calls["hwnd"] = window.hwnd
        return Image.new("RGB", (60, 45), "red"), "print"

    monkeypatch.setattr("freefall.win.desktop.from_hwnd", lambda hwnd: make_window())
    monkeypatch.setattr("freefall.win.screen.window_image", fake_window_image)
    backend = WindowCaptureBackend(1)
    out = backend.grab(None, 30)
    assert calls == {"source": "print", "hwnd": 1}
    assert max(out.size) == 30 and backend.last_source == "print"


def test_private_without_a_window_is_refused(monkeypatch):
    monkeypatch.setattr("freefall.win.desktop.foreground_window", lambda: None)
    s = DesktopSession(Config(), mode="dry-run", private=True)
    try:
        with pytest.raises(ValueError, match="Private"):
            asyncio.run(s.open())
    finally:
        s.tasks.close()


def test_private_gone_window_is_refused(monkeypatch):
    monkeypatch.setattr("freefall.win.desktop.from_hwnd", lambda hwnd: None)
    s = DesktopSession(Config(), mode="dry-run", target_hwnd=123)
    try:
        with pytest.raises(LookupError, match="no longer open"):
            asyncio.run(s.open())
    finally:
        s.tasks.close()


def test_capturer_follows_a_callable_display():
    class Backend:
        name = "fake"

        def __init__(self):
            self.seen = []

        def grab(self, display, max_edge):
            self.seen.append((display, max_edge))
            color = "white" if display.x == 0 else "black"
            return Image.new("RGB", (int(display.width_pt), int(display.height_pt)), color)

    a = DisplayGeometry(0, 0.0, 0.0, 20.0, 10.0, 1.0)
    b = DisplayGeometry(0, 7.0, 3.0, 20.0, 10.0, 1.0)
    current = {"geo": a}
    backend = Backend()
    ring = FrameRing()
    cap = Capturer(backend, lambda: current["geo"], SessionClock(), ring,
                   gate=ChangeGate(threshold=0.0, heartbeat_s=999.0))
    assert cap.capture_once() is not None
    current["geo"] = b
    assert cap.capture_once() is not None
    assert [d for d, _ in backend.seen] == [a, b]
    assert ring.newest().display == b


@pytest.mark.skipif(sys.platform != "win32", reason="win32 PostMessage bounds check")
def test_background_refuses_points_outside_the_target_window():
    from freefall.win.background import BackgroundBackend

    backend = BackgroundBackend(make_window((10, 10, 100, 100)))
    with pytest.raises(ValueError, match="outside the target window"):
        backend._target_at(5, 5)
    with pytest.raises(ValueError, match="outside the target window"):
        backend._target_at(10 + 100, 50)

