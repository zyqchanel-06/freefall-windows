"""Windows push-to-talk hotkey: pure edge logic plus a hook install/stop smoke test.

No input is synthesized; the hook is installed and removed again.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows low-level keyboard hook")


def _hotkey():
    windows = Path(__file__).resolve().parent.parent / "windows"
    if str(windows) not in sys.path:
        sys.path.insert(0, str(windows))
    from freefall_win import hotkey

    return hotkey


def test_press_emits_down_once_until_released():
    h = _hotkey()
    state = h.HotkeyState()
    assert state.feed(h.VK_SPACE, True, ctrl=True, alt=True) == "down"
    assert state.feed(h.VK_SPACE, True, ctrl=True, alt=True) is None
    assert state.feed(h.VK_SPACE, True, ctrl=True, alt=True) is None


def test_releasing_space_emits_up_once():
    h = _hotkey()
    state = h.HotkeyState()
    assert state.feed(h.VK_SPACE, True, ctrl=True, alt=True) == "down"
    assert state.feed(h.VK_SPACE, False, ctrl=True, alt=True) == "up"
    assert state.feed(h.VK_SPACE, False, ctrl=True, alt=True) is None


@pytest.mark.parametrize("released", [0x11, 0x12])  # VK_CONTROL, VK_MENU
def test_releasing_either_modifier_emits_up(released):
    h = _hotkey()
    state = h.HotkeyState()
    assert state.feed(h.VK_SPACE, True, ctrl=True, alt=True) == "down"
    assert state.feed(released, False, ctrl=True, alt=True) == "up"
    assert state.feed(released, False, ctrl=True, alt=True) is None


def test_unrelated_keyup_does_not_end_while_modifiers_stay_held():
    h = _hotkey()
    state = h.HotkeyState()
    assert state.feed(h.VK_SPACE, True, ctrl=True, alt=True) == "down"
    assert state.feed(0x41, False, ctrl=True, alt=True) is None
    assert state.feed(h.VK_SPACE, False, ctrl=True, alt=True) == "up"


def test_unrelated_keyup_ends_recording_when_modifiers_already_released():
    h = _hotkey()
    state = h.HotkeyState()
    assert state.feed(h.VK_SPACE, True, ctrl=True, alt=True) == "down"
    assert state.feed(0x41, False, ctrl=False, alt=False) == "up"


@pytest.mark.parametrize(("ctrl", "alt"), [(False, False), (True, False), (False, True)])
def test_space_without_both_modifiers_never_triggers(ctrl, alt):
    h = _hotkey()
    state = h.HotkeyState()
    assert state.feed(h.VK_SPACE, True, ctrl=ctrl, alt=alt) is None
    assert state.feed(h.VK_SPACE, False, ctrl=ctrl, alt=alt) is None


def test_keyup_without_an_active_press_is_ignored():
    h = _hotkey()
    state = h.HotkeyState()
    assert state.feed(h.VK_SPACE, False, ctrl=True, alt=True) is None
    assert state.feed(h.VK_CONTROL, False, ctrl=False, alt=True) is None


def test_second_press_after_up_emits_a_new_down():
    h = _hotkey()
    state = h.HotkeyState()
    assert state.feed(h.VK_SPACE, True, ctrl=True, alt=True) == "down"
    assert state.feed(h.VK_SPACE, False) == "up"
    assert state.feed(h.VK_SPACE, True, ctrl=True, alt=True) == "down"


def test_other_keys_are_ignored_while_idle():
    h = _hotkey()
    state = h.HotkeyState()
    assert state.feed(0x41, True, ctrl=True, alt=True) is None
    assert state.feed(h.VK_CONTROL, True, ctrl=True, alt=True) is None


def test_hotkey_installs_and_stops_cleanly():
    h = _hotkey()
    hk = h.GlobalHotkey().start()
    try:
        assert hk.error is None, hk.error
    finally:
        hk.stop()
    assert not hk._thread.is_alive()
