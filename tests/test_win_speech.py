"""Chinese voice path on Windows: instant commands, offline decider, System.Speech STT."""
from __future__ import annotations

import os
import sys

import pytest

from freefall import instant
from freefall.decide.local import LocalDecider, risk_level


@pytest.mark.parametrize(
    ("text", "kind", "dy", "keys"),
    [
        ("向下滚动", "scroll", 360, ()),
        ("向下滚动一点", "scroll", 120, ()),
        ("向上滚动", "scroll", -360, ()),
        ("向上滚动3次", "scroll", -360, ()),
        ("滚动", "scroll", 360, ()),
        ("下 滚", "scroll", 360, ()),  # spaces inside Chinese are ignored
        ("下一个标签页", "press", 0, ("control", "tab")),
        ("上一个标签", "press", 0, ("control", "shift", "tab")),
    ],
)
def test_chinese_instant_commands(text, kind, dy, keys):
    intent = instant.match(text)
    if kind is None:
        assert intent is None
        return
    assert intent is not None and intent.kind == kind
    assert intent.dy == dy and intent.keys == keys


def test_chinese_click_open_and_repeat():
    assert instant.match("双击").count == 2
    assert instant.match("右键点击").button == "right"
    assert instant.match("点击").kind == "click"
    opened = instant.match("打开记事本")
    assert opened is not None and opened.kind == "open" and opened.text == "记事本"
    again = instant.match("再来一次", last_scroll=(10.0, 0, 360), now=12.0)
    assert again is not None and again.kind == "repeat" and again.dy == 360
    assert instant.match("再来一次") is None, "no recent scroll: not an instant command"


def test_english_instant_commands_still_match():
    assert instant.match("scroll down").dy == 360
    assert instant.match("next tab").keys == ("control", "tab")


def test_chinese_decider_words():
    import asyncio

    d = LocalDecider()
    from freefall.decide.base import addressed_to_agent

    q = addressed_to_agent()
    answers = asyncio.run(d.decide([q], text="帮我打开记事本"))
    assert answers[0].probability >= 0.7
    answers = asyncio.run(d.decide([q], text="今天天气不错"))
    assert answers[0].probability < 0.7
    assert risk_level("把邮件发送给老板") == 4.0
    assert risk_level("向下滚动") == 0.0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows speech recognition")
def test_windows_stt_spec_is_registered():
    from freefall.audio.stt import make_stt
    from freefall.config import Config

    stt = make_stt("windows:zh-CN", Config())
    assert stt.name == "windows:zh-CN"


@pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("FREEFALL_WIN_LIVE") != "1",
    reason="set FREEFALL_WIN_LIVE=1 to run the offline recognizer on a synthesized wav",
)
def test_windows_stt_recognizes_synthesized_speech(tmp_path):
    import asyncio
    import subprocess
    import wave

    wav = tmp_path / "speech.wav"
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.SetOutputToWaveFile('" + str(wav) + "'); "
        "$s.Speak('向下滚动'); $s.Dispose()"
    )
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", script], check=True, timeout=60)
    with wave.open(str(wav), "rb") as w:
        pcm = w.readframes(w.getnframes())
        rate = w.getframerate()
    from freefall.audio.win_speech import WindowsSpeechSTT

    stt = WindowsSpeechSTT("zh-CN")
    try:
        text = asyncio.run(stt.transcribe(pcm, rate))
    finally:
        stt.close()
    assert "滚动" in text or "滚" in text