"""Push-to-talk recorder: wiring, graceful failure without hardware, gated live run."""
from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows push-to-talk")

RATE = 16000


def _ptt():
    windows = Path(__file__).resolve().parent.parent / "windows"
    if str(windows) not in sys.path:
        sys.path.insert(0, str(windows))
    from freefall_win import ptt

    return ptt


class _FakeStream:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class _FakeSD:
    """Just enough of sounddevice.RawInputStream to drive the recorder."""

    def __init__(self, fail: str | None = None):
        self.fail = fail
        self.streams: list[_FakeStream] = []
        self.calls: list[dict] = []

    def RawInputStream(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise OSError(self.fail)
        stream = _FakeStream(**kwargs)
        self.streams.append(stream)
        return stream


def test_start_raises_runtime_error_without_sounddevice(monkeypatch):
    ptt = _ptt()
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    rec = ptt.PushToTalkRecorder()
    with pytest.raises(RuntimeError, match="sounddevice"):
        rec.start()
    assert rec.error and "sounddevice" in rec.error


def test_start_raises_runtime_error_without_microphone(monkeypatch):
    ptt = _ptt()
    fake = _FakeSD(fail="No input device available")
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    rec = ptt.PushToTalkRecorder()
    with pytest.raises(RuntimeError, match="microphone"):
        rec.start()
    assert rec.error and "No input device available" in rec.error


def test_records_16k_mono_int16_and_returns_pcm(monkeypatch):
    ptt = _ptt()
    fake = _FakeSD()
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    rec = ptt.PushToTalkRecorder()
    rec.start()
    assert len(fake.calls) == 1
    kwargs = fake.calls[0]
    assert kwargs["samplerate"] == 16000
    assert kwargs["channels"] == 1
    assert kwargs["dtype"] == "int16"
    assert kwargs["blocksize"] == 480
    stream = fake.streams[0]
    assert stream.started
    callback = kwargs["callback"]
    chunk = b"\x01\x00" * 8000  # 0.5 s of 16 kHz int16 mono
    callback(chunk[:8000], 4000, 0.0, None)
    callback(chunk[8000:], 4000, 0.03, None)
    pcm, rate = rec.stop()
    assert (pcm, rate) == (chunk, 16000)
    assert rec.duration == pytest.approx(len(chunk) / 2 / 16000)
    assert stream.stopped and stream.closed
    assert rec.error is None


def test_short_recording_is_gated_to_empty_bytes(monkeypatch):
    ptt = _ptt()
    fake = _FakeSD()
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    rec = ptt.PushToTalkRecorder()
    rec.start()
    callback = fake.calls[0]["callback"]
    callback(b"\x01\x00" * 1600, 1600, 0.0, None)  # 0.1 s
    pcm, rate = rec.stop()
    assert pcm == b""
    assert rate == 16000
    assert rec.duration == pytest.approx(0.1)


def test_recorder_can_be_reused(monkeypatch):
    ptt = _ptt()
    fake = _FakeSD()
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    rec = ptt.PushToTalkRecorder()
    first = b"\x01\x00" * 8000
    second = b"\x02\x00" * 8000
    rec.start()
    fake.calls[0]["callback"](first, 8000, 0.0, None)
    assert rec.stop() == (first, 16000)
    rec.start()
    fake.calls[1]["callback"](second, 8000, 0.0, None)
    assert rec.stop() == (second, 16000)
    assert len(fake.streams) == 2
    assert all(s.stopped and s.closed for s in fake.streams)


def test_stop_without_start_returns_empty(monkeypatch):
    ptt = _ptt()
    rec = ptt.PushToTalkRecorder()
    assert rec.stop() == (b"", 16000)
    assert rec.duration == 0.0


def test_transcribe_pcm_routes_fake_stt():
    ptt = _ptt()
    from freefall.config import Config

    pcm = b"\x00\x00" * 8000  # 0.5 s at 16 kHz
    assert asyncio.run(ptt.transcribe_pcm(Config(), "fake:hello", pcm, 16000)) == "hello"


class _CaptureSTT:
    name = "capture"

    def __init__(self):
        self.seen = None

    async def transcribe(self, pcm, rate):
        self.seen = (pcm, rate)
        return "captured"


def test_transcribe_pcm_passes_pcm_and_rate_unchanged(monkeypatch):
    ptt = _ptt()
    stt = _CaptureSTT()
    calls = []

    def fake_make(spec, cfg):
        calls.append((spec, cfg))
        return stt

    monkeypatch.setattr(ptt, "make_stt", fake_make)
    cfg = object()
    pcm = b"\x02\x00" * 100
    out = asyncio.run(ptt.transcribe_pcm(cfg, "some:spec", pcm, 22050))
    assert out == "captured"
    assert calls == [("some:spec", cfg)]
    assert stt.seen == (pcm, 22050)


def test_transcribe_pcm_empty_returns_empty_without_calling_stt(monkeypatch):
    ptt = _ptt()

    def boom(*args, **kwargs):
        raise AssertionError("make_stt should not be called for empty pcm")

    monkeypatch.setattr(ptt, "make_stt", boom)
    assert asyncio.run(ptt.transcribe_pcm(None, "fake:hello", b"", 16000)) == ""


@pytest.mark.skipif(
    os.environ.get("FREEFALL_WIN_LIVE") != "1",
    reason="set FREEFALL_WIN_LIVE=1 with a microphone to record 0.5 s",
)
def test_live_recording_returns_pcm():
    ptt = _ptt()
    rec = ptt.PushToTalkRecorder()
    try:
        rec.start()
    except RuntimeError as exc:
        pytest.skip(f"no microphone available: {exc}")
    try:
        time.sleep(0.5)
    finally:
        pcm, rate = rec.stop()
    assert rate == 16000
    assert isinstance(pcm, bytes)
    assert len(pcm) > 0 and len(pcm) % 2 == 0
    assert rec.duration >= 0.25
    assert rec.error is None
