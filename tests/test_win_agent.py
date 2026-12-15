"""freefall win: the Windows agent backend (windows, shots, UIA, input).

Pure helpers run on any OS. The live round trip drives a real WinForms dialog
with UI Automation (no pointer, no keyboard), so it only runs when a desktop
is available: set FREEFALL_WIN_LIVE=1.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from freefall.win.cli import build_parser
from freefall.win.uia import Element, select


def test_cli_lists_every_command():
    text = build_parser().format_help()
    for name in ("windows", "info", "shot", "tree", "observe", "act", "click", "type", "key", "focus", "wait"):
        assert name in text


def test_element_dict_shape():
    e = Element(index=2, rid="1.2", role="button", name="Save", enabled=False, rect=(1, 2, 3, 4),
                actions=["invoke"], depth=1)
    d = e.to_dict()
    assert (d["i"], d["rid"], d["role"], d["name"]) == (2, "1.2", "button", "Save")
    assert d["enabled"] is False and d["rect"] == [1, 2, 3, 4] and d["actions"] == ["invoke"]
    assert "value" in d and "password" not in d


def test_select_by_rid_and_index():
    els = [Element(index=1, rid="1.1", role="button"), Element(index=2, rid="1.2", role="edit")]
    assert select(els, rid="1.2").role == "edit"
    assert select(els, index=1).rid == "1.1"
    with pytest.raises(LookupError):
        select(els, rid="9.9")
    with pytest.raises(LookupError):
        select(els, index=7)
    with pytest.raises(ValueError):
        select(els)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows key mapping")
def test_windows_input_helpers():
    from freefall.win.input import _lparam, combo_keys

    assert _lparam(5, 7) == (7 << 16) | 5
    assert combo_keys("ctrl+shift+t") == ["control", "shift", "t"]
    assert combo_keys("alt+f4") == ["option", "f4"]
    with pytest.raises(ValueError):
        combo_keys("hyper+nope")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_find_window_rejects_unknown_and_empty():
    from freefall.win.windows import find_window

    with pytest.raises(LookupError):
        find_window("")
    with pytest.raises(LookupError):
        find_window("freefall-no-such-window-xyz")


FIXTURE = r"""
Add-Type -AssemblyName System.Windows.Forms
$form = New-Object System.Windows.Forms.Form
$form.Text = 'FreefallAgentFixture'
$form.Width = 420; $form.Height = 220
$box = New-Object System.Windows.Forms.TextBox
$box.Name = 'Input'
$box.Location = New-Object System.Drawing.Point(20, 20)
$box.Width = 360
$box.Text = 'initial'
$form.Controls.Add($box)
$btn = New-Object System.Windows.Forms.Button
$btn.Name = 'Apply'
$btn.Text = 'Apply'
$btn.Location = New-Object System.Drawing.Point(20, 60)
$form.Controls.Add($btn)
$label = New-Object System.Windows.Forms.Label
$label.Name = 'Status'
$label.Text = 'idle'
$label.Location = New-Object System.Drawing.Point(20, 100)
$label.AutoSize = $true
$form.Controls.Add($label)
$btn.Add_Click({ $label.Text = 'applied ' + $box.Text })
[void]$form.ShowDialog()
"""


@pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("FREEFALL_WIN_LIVE") != "1",
    reason="set FREEFALL_WIN_LIVE=1 on a Windows desktop to drive a real dialog",
)
def test_uia_round_trip_on_a_real_dialog(tmp_path):
    from freefall.win.uia import automation, select
    from freefall.win.windows import find_window

    script = Path(tempfile.gettempdir()) / f"freefall-agent-fixture-{os.getpid()}.ps1"
    script.write_text(FIXTURE, encoding="utf-8")
    proc = subprocess.Popen(["pwsh", "-NoProfile", "-File", str(script)])
    try:
        window = None
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                window = find_window("FreefallAgentFixture")
                break
            except LookupError:
                time.sleep(0.25)
        assert window is not None, "the fixture dialog never appeared"

        elements = automation().elements(window)
        edit = next(e for e in elements if e.role == "edit" and e.aid == "Input")
        button = next(e for e in elements if e.role == "button" and e.name == "Apply")
        assert edit.value == "initial"
        automation().act(edit, "set_value", "hello agent")
        automation().act(button, "invoke")

        label = None
        deadline = time.time() + 5
        while time.time() < deadline:
            fresh = automation().elements(window, with_actions=False)
            label = next((e for e in fresh if e.aid == "Status"), None)
            if label is not None and label.name == "applied hello agent":
                break
            time.sleep(0.1)
        assert label is not None and label.name == "applied hello agent"
    finally:
        proc.kill()
        proc.wait(timeout=5)
        script.unlink(missing_ok=True)

def test_store_app_frame_attribution():
    """wnd.rs rule: a UWP frame belongs to its CoreWindow's process, not the frame host."""
    from freefall.win.windows import CORE_WINDOW_CLASS, FRAME_HOST_CLASS, attribute_owner

    hosted = [
        (11, "ApplicationFrameTitleBarWindow", 500),
        (12, CORE_WINDOW_CLASS, 42),
    ]
    assert attribute_owner(500, FRAME_HOST_CLASS, hosted) == (42, 12)
    assert attribute_owner(500, FRAME_HOST_CLASS, hosted[:1]) == (500, None), "suspended app: stays with the host"
    assert attribute_owner(7, "Notepad", [(12, CORE_WINDOW_CLASS, 42)]) == (7, None), "only frames are re-attributed"
    assert attribute_owner(500, FRAME_HOST_CLASS, [(12, CORE_WINDOW_CLASS, 500)]) == (500, None), "same pid is the host"


def test_serve_request_argv_maps_json_to_cli_flag():
    from freefall.win.serve import request_argv

    assert request_argv({"cmd": "observe", "window": "计算器", "max_edge": 800, "all": True}) == [
        "observe", "--window", "计算器", "--max-edge", "800", "--all"
    ]
    assert request_argv({"cmd": "wait", "gone": True, "timeout": 2.5}) == ["wait", "--gone", "--timeout", "2.5"]
    assert request_argv({"cmd": "tree", "id": 7, "no_actions": True}) == ["tree", "--no-actions"]
    with pytest.raises(ValueError):
        request_argv({"id": 1})
    with pytest.raises(ValueError):
        request_argv({"cmd": "--help"})


def test_serve_answers_bad_json_and_help_without_dying():
    from freefall.win.serve import handle

    bad = handle("not json")
    assert bad["ok"] is False and "bad JSON" in bad["error"]
    h = handle(json.dumps({"cmd": "help", "id": 3}))
    assert h["ok"] is True and h["id"] == 3 and "observe" in h["help"]