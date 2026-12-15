"""Freefall for Windows overlay: pure command logic plus a gated live Tk check.

The pure tests never create a Tk window. The live test creates a real overlay
only with FREEFALL_WIN_LIVE=1 on Windows, and always destroys what it created.
"""
from __future__ import annotations

import math
import os
import sys
import time
from pathlib import Path

import pytest


def _overlay():
    windows = Path(__file__).resolve().parent.parent / "windows"
    if str(windows) not in sys.path:
        sys.path.insert(0, str(windows))
    from freefall_win import overlay

    return overlay


def _offline_overlay(monkeypatch):
    """An Overlay that never touches Tk: the non-Windows constructor path."""
    overlay = _overlay()
    monkeypatch.setattr(overlay, "_IS_WIN", False)
    instance = overlay.Overlay(None)
    assert instance.available is False
    assert instance.error
    return overlay, instance


def test_enqueue_and_drain_consume_every_queued_command(monkeypatch):
    _mod, ov = _offline_overlay(monkeypatch)
    ov.enqueue({"kind": "clear"})
    ov.enqueue({"kind": "circle", "x": 1, "y": 2, "r": 3})
    ov.enqueue({"kind": "hide"})
    assert ov.drain() == 3
    assert ov.drain() == 0
    ov.enqueue({"kind": "show"})
    assert ov.drain() == 1


def test_ttl_defaults_to_four_and_zero_means_until_cleared():
    overlay = _overlay()
    assert overlay.DEFAULT_TTL == 4.0
    assert overlay.command_ttl({"kind": "circle"}) == 4.0
    assert overlay.command_ttl({"ttl": None}) == 4.0
    assert overlay.command_ttl({"ttl": 0}) == 0.0
    assert overlay.command_ttl({"ttl": -3}) == 0.0
    assert overlay.command_ttl({"ttl": 1.5}) == 1.5
    assert overlay.command_ttl({"ttl": "soon"}) is None
    assert overlay.command_ttl({"ttl": math.nan}) is None
    assert overlay.command_ttl({"ttl": True}) is None


def test_expiry_timestamp_is_now_plus_ttl_or_none_when_persistent():
    overlay = _overlay()
    assert overlay.expires_at(4.0, 100.0) == 104.0
    assert overlay.expires_at(0.5, 100.0) == 100.5
    assert overlay.expires_at(0.0, 100.0) is None


def test_screen_points_convert_to_canvas_by_virtual_origin():
    overlay = _overlay()
    assert overlay.to_canvas(100, 50, (0, 0)) == (100, 50)
    assert overlay.to_canvas(-100, -50, (-1920, -200)) == (1820, 150)
    assert overlay.to_canvas(1920, 1080, (-1920, 0)) == (3840, 1080)
    assert overlay.to_canvas(10.6, 20.4, (0, 0)) == (11, 20)


def test_parse_command_normalizes_shapes_and_applies_default_ttl():
    overlay = _overlay()
    assert overlay.parse_command({"kind": "point", "x": 10, "y": 20, "label": "Hi"}) == {
        "kind": "point", "x": 10.0, "y": 20.0, "label": "Hi", "ttl": 4.0,
    }
    assert overlay.parse_command({"kind": "point", "x": 10, "y": 20}) == {
        "kind": "point", "x": 10.0, "y": 20.0, "label": "", "ttl": 4.0,
    }
    assert overlay.parse_command(
        {"kind": "point", "x": 10, "y": 20, "label": "stay", "ttl": 0}
    ) == {"kind": "point", "x": 10.0, "y": 20.0, "label": "stay", "ttl": 0.0}
    assert overlay.parse_command({"kind": "circle", "x": 1, "y": 2, "r": 3, "ttl": 2}) == {
        "kind": "circle", "x": 1.0, "y": 2.0, "r": 3.0, "ttl": 2.0,
    }
    assert overlay.parse_command({"kind": "arrow", "x1": 1, "y1": 2, "x2": 3, "y2": 4}) == {
        "kind": "arrow", "x1": 1.0, "y1": 2.0, "x2": 3.0, "y2": 4.0, "ttl": 4.0,
    }
    assert overlay.parse_command(
        {"kind": "highlight", "x": 1, "y": 2, "w": 30, "h": 40, "ttl": 5}
    ) == {"kind": "highlight", "x": 1.0, "y": 2.0, "w": 30.0, "h": 40.0, "ttl": 5.0}
    for kind in ("clear", "hide", "show"):
        assert overlay.parse_command({"kind": kind, "ttl": 9}) == {"kind": kind}


@pytest.mark.parametrize(
    "cmd",
    [
        None,
        "point",
        42,
        {},
        {"kind": "bogus"},
        {"kind": "point", "x": 1},
        {"kind": "point", "x": "a", "y": 2},
        {"kind": "point", "x": 1, "y": 2, "label": 3},
        {"kind": "point", "x": 1, "y": 2, "ttl": "soon"},
        {"kind": "point", "x": math.inf, "y": 2},
        {"kind": "circle", "x": 1, "y": 2},
        {"kind": "circle", "x": 1, "y": 2, "r": 0},
        {"kind": "circle", "x": 1, "y": 2, "r": -3},
        {"kind": "circle", "x": True, "y": 2, "r": 3},
        {"kind": "arrow", "x1": 1, "y1": 2, "x2": 3},
        {"kind": "highlight", "x": 1, "y": 2, "w": 0, "h": 4},
        {"kind": "highlight", "x": 1, "y": 2, "w": 4, "h": None},
    ],
)
def test_bad_commands_are_ignored_without_raising(cmd):
    overlay = _overlay()
    assert overlay.parse_command(cmd) is None


def test_drain_ignores_malformed_commands_in_the_queue(monkeypatch):
    _mod, ov = _offline_overlay(monkeypatch)
    ov.enqueue(None)
    ov.enqueue({"kind": "archive"})
    ov.enqueue({"kind": "circle", "x": "nope", "y": 1, "r": 2})
    ov.enqueue({"kind": "clear"})
    assert ov.drain() == 4
    assert ov.drain() == 0


def test_creation_failure_marks_overlay_unavailable(monkeypatch):
    overlay = _overlay()
    monkeypatch.setattr(overlay, "_IS_WIN", True)

    def boom(self):
        raise RuntimeError("no display here")

    monkeypatch.setattr(overlay.Overlay, "_build", boom)
    ov = overlay.Overlay(None)
    assert ov.available is False
    assert "no display here" in ov.error
    assert ov.drain() == 0
    ov.destroy()
    ov.destroy()


def test_destroy_is_safe_when_unavailable(monkeypatch):
    _mod, ov = _offline_overlay(monkeypatch)
    ov.enqueue({"kind": "clear"})
    ov.destroy()
    assert ov.available is False
    assert ov.drain() == 0


live = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("FREEFALL_WIN_LIVE") != "1",
    reason="set FREEFALL_WIN_LIVE=1 on Windows to create real Tk windows",
)


@live
def test_live_overlay_is_click_through_draws_and_expires():
    import tkinter as tk

    from freefall.win.windows import virtual_screen

    overlay = _overlay()
    root = tk.Tk()
    root.withdraw()
    ov = None
    try:
        ov = overlay.Overlay(root)
        assert ov.available, ov.error
        style = ov.exstyle()
        assert style is not None
        assert style & overlay.WS_EX_LAYERED
        assert style & overlay.WS_EX_TRANSPARENT
        assert style & overlay.WS_EX_NOACTIVATE
        vx, vy, vw, vh = virtual_screen()
        assert ov._origin == (vx, vy)
        assert ov._size == (vw, vh)
        ov.enqueue({"kind": "point", "x": vx + vw // 2, "y": vy + vh // 2,
                    "label": "live", "ttl": 0.1})
        ov.enqueue({"kind": "circle", "x": vx + 20, "y": vy + 20, "r": 12, "ttl": 0.1})
        ov.enqueue({"kind": "arrow", "x1": vx + 20, "y1": vy + 20,
                    "x2": vx + 80, "y2": vy + 80, "ttl": 0.1})
        ov.enqueue({"kind": "highlight", "x": vx + 20, "y": vy + 20,
                    "w": 40, "h": 30, "ttl": 0.1})
        assert ov.drain() == 4
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and ov._canvas.find_all():
            root.update()
            time.sleep(0.005)
        assert not ov._canvas.find_all()
        ov.enqueue({"kind": "clear"})
        ov.enqueue({"kind": "hide"})
        ov.enqueue({"kind": "show"})
        assert ov.drain() == 3
        root.update()
        assert ov.exstyle() & overlay.WS_EX_TRANSPARENT
    finally:
        if ov is not None:
            ov.destroy()
        root.destroy()
