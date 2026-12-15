"""Push-to-talk microphone capture for the Windows panel.

The panel records 16 kHz mono int16 PCM while Ctrl+Alt+Space is held and
hands the bytes to any STT configured for Freefall (see freefall.audio.stt).
"""
from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from freefall.audio.stt import make_stt

if TYPE_CHECKING:  # pragma: no cover
    from freefall.config import Config

RATE = 16000
CHANNELS = 1
BLOCKSIZE = 480  # 30 ms of audio at 16 kHz
MIN_DURATION_S = 0.25
_BYTES_PER_SAMPLE = 2  # int16


class PushToTalkRecorder:
    """Record mono PCM between start() and stop().

    start() raises RuntimeError (with a readable message also stored in
    ``error``) when sounddevice is missing or the microphone cannot be opened;
    the process keeps running. One instance can be started and stopped again.
    """

    def __init__(self, rate: int = RATE, min_duration_s: float = MIN_DURATION_S) -> None:
        self.rate = rate
        self.min_duration_s = min_duration_s
        self.error: str | None = None
        self._stream = None
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._recording = False
        self._duration = 0.0

    @property
    def duration(self) -> float:
        """Captured seconds: live while recording, the finished take after stop."""
        with self._lock:
            if self._recording:
                return len(self._buf) / (_BYTES_PER_SAMPLE * self.rate)
        return self._duration

    def _callback(self, indata, frames, time_info, status) -> None:
        try:
            chunk = bytes(indata)
        except Exception as exc:  # pragma: no cover - defensive
            self.error = f"could not read the microphone buffer: {exc}"
            return
        with self._lock:
            self._buf.extend(chunk)

    def start(self) -> "PushToTalkRecorder":
        if self._recording:
            return self
        self.error = None
        try:
            import sounddevice as sd
        except Exception as exc:
            self.error = "push-to-talk needs sounddevice: pip install 'freefall[voice]'"
            raise RuntimeError(self.error) from exc
        with self._lock:
            self._buf = bytearray()
        self._duration = 0.0
        stream = None
        try:
            stream = sd.RawInputStream(
                samplerate=self.rate,
                channels=CHANNELS,
                dtype="int16",
                blocksize=BLOCKSIZE,
                callback=self._callback,
            )
            stream.start()
        except Exception as exc:
            self.error = f"could not open the microphone: {exc}"
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
            raise RuntimeError(self.error) from exc
        self._stream = stream
        self._recording = True
        return self

    def stop(self) -> tuple[bytes, int]:
        """Stop and close the stream, returning (pcm_bytes, rate).

        Takes shorter than ``min_duration_s`` (0.25 s) return empty bytes,
        which callers can treat as "nothing was said".
        """
        stream, self._stream = self._stream, None
        self._recording = False
        if stream is not None:
            try:
                stream.stop()
            except Exception as exc:
                self.error = f"could not stop the microphone: {exc}"
            finally:
                try:
                    stream.close()
                except Exception:
                    pass
        with self._lock:
            pcm = bytes(self._buf)
            self._buf = bytearray()
        self._duration = len(pcm) / (_BYTES_PER_SAMPLE * self.rate)
        if self._duration < self.min_duration_s:
            return b"", self.rate
        return pcm, self.rate


async def transcribe_pcm(cfg: "Config", stt_spec: str, pcm: bytes, rate: int) -> str:
    """Transcribe mono PCM16 captured by PushToTalkRecorder."""
    if not pcm:
        return ""
    stt = make_stt(stt_spec, cfg)
    return await stt.transcribe(pcm, rate)
