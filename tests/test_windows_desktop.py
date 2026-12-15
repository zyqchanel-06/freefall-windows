"""Freefall for Windows desktop panel: settings, DPAPI keys and the log writer.

These run on every OS except the DPAPI and settings paths, which are Windows-only.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop panel")


def _import():
    windows = Path(__file__).resolve().parent.parent / "windows"
    if str(windows) not in sys.path:
        sys.path.insert(0, str(windows))
    from freefall_win import runner, settings

    return settings, runner


def test_settings_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    settings, _ = _import()
    data = settings.load_settings()
    assert data["provider"] == settings.DEFAULTS["provider"]
    data["provider"] = "openai:gpt-6"
    data["voice"] = True
    settings.save_settings(data)
    again = settings.load_settings()
    assert again["provider"] == "openai:gpt-6"
    assert again["voice"] is True


def test_keys_are_dpapi_encrypted_on_disk(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    settings, _ = _import()
    settings.save_keys({"openai": "sk-test-123"})
    raw = settings.keys_path().read_text(encoding="utf-8")
    assert "sk-test-123" not in raw
    assert settings.load_keys()["openai"] == "sk-test-123"
    settings.save_keys({})
    assert settings.load_keys() == {}


def test_line_writer_splits_whole_lines():
    _settings, runner = _import()
    out: list[str] = []
    writer = runner._LineWriter(out.append)
    writer.write("one\ntwo")
    writer.write(" and a half\nthree\n")
    writer.flush()
    assert out == ["one", "two and a half", "three"]

def test_base_url_setting_survives(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    settings, _ = _import()
    data = settings.load_settings()
    data["base_url"] = "http://127.0.0.1:11434/v1"
    data["provider"] = "openai-compatible:my-model"
    settings.save_settings(data)
    again = settings.load_settings()
    assert again["base_url"] == "http://127.0.0.1:11434/v1"
    assert again["provider"] == "openai-compatible:my-model"


def test_request_base_url_overrides_the_vendor_address(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    _settings, _runner = _import()
    from freefall_win.runner import Request, Runner

    runner = Runner(lambda line: None, lambda code: None)
    _args, cfg = runner._build(Request(provider="openai-compatible:my-model", decider="local",
                                      base_url="http://127.0.0.1:11434/v1"))
    assert cfg.base_url("openai-compatible") == "http://127.0.0.1:11434/v1"
