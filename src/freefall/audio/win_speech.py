"""Local Windows speech-to-text: the System.Speech desktop recognizer.

STT spec: `windows:<culture>` (e.g. windows:zh-CN); `windows:` or no culture
uses the first installed recognizer. No API key and no network: Windows' own
offline dictation engine, driven through a small persistent PowerShell helper
that reads WAV files sent over stdin and answers one JSON line per file.

One helper process is started on first use and reused, so the recognizer is
loaded once; `close()` (also called at exit) stops it.
"""
from __future__ import annotations

import asyncio
import atexit
import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .stt import pcm_to_wav

HELPER = r"""
param([string]$Culture = "")
$ErrorActionPreference = "Stop"
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech
$all = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers()
$rec = $null
if ($Culture) { $rec = $all | Where-Object { $_.Culture.Name -eq $Culture } | Select-Object -First 1 }
if (-not $rec) { $rec = $all | Select-Object -First 1 }
if (-not $rec) { [Console]::Out.WriteLine('{"ok":false,"error":"no System.Speech recognizer installed"}'); [Console]::Out.Flush(); exit 2 }
$engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine($rec)
$engine.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
[Console]::Out.WriteLine((@{ok=$true; name=$rec.Name; culture=$rec.Culture.Name} | ConvertTo-Json -Compress))
[Console]::Out.Flush()
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $line = $line.Trim()
    if (-not $line) { continue }
    if ($line -eq "__quit__") { break }
    try {
        $engine.SetInputToWaveFile($line)
        $result = $engine.Recognize()
        $engine.SetInputToNull()
        if ($result) { $obj = @{ok=$true; text=$result.Text; confidence=[math]::Round($result.Confidence, 3)} }
        else { $obj = @{ok=$true; text=""; confidence=0} }
    } catch {
        $obj = @{ok=$false; error=$_.Exception.Message}
        try { $engine.SetInputToNull() } catch {}
    }
    [Console]::Out.WriteLine(($obj | ConvertTo-Json -Compress))
    [Console]::Out.Flush()
}
"""


class WindowsSpeechSTT:
    def __init__(self, culture: str = "") -> None:
        if sys.platform != "win32":
            raise OSError("windows STT runs on Windows only")
        self.culture = (culture or "").strip()
        self.name = f"windows:{self.culture}" if self.culture else "windows"
        self.recognizer = ""
        self.last_ms = 0.0
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        atexit.register(self.close)

    # ------------------------------------------------------------ process
    def _start(self) -> subprocess.Popen:
        shell = "powershell.exe"
        script = Path(tempfile.gettempdir()) / "freefall-win-speech.ps1"
        try:
            script.write_text(HELPER, encoding="utf-8-sig")
        except OSError:
            script = Path(tempfile.mkdtemp(prefix="freefall-stt-")) / "speech.ps1"
            script.write_text(HELPER, encoding="utf-8-sig")
        cmd = [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)]
        if self.culture:
            cmd += ["-Culture", self.culture]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", creationflags=flags,
        )
        line = proc.stdout.readline() if proc.stdout else ""
        try:
            hello = json.loads(line)
        except ValueError:
            err = (proc.stderr.read() if proc.stderr else "").strip()[:300]
            proc.kill()
            raise RuntimeError(f"Windows speech helper did not start: {line or err or 'no answer'}") from None
        if not hello.get("ok"):
            proc.kill()
            raise RuntimeError(f"Windows speech helper: {hello.get('error', 'failed')}")
        self.recognizer = f"{hello.get('name', '')} ({hello.get('culture', '')})"
        return proc

    def _ensure(self) -> subprocess.Popen:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            self._proc = self._start()
        return self._proc

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin and proc.poll() is None:
                proc.stdin.write("__quit__\n")
                proc.stdin.flush()
        except Exception:
            pass
        try:
            proc.wait(timeout=2)
        except Exception:
            proc.kill()

    # ------------------------------------------------------------ speech
    async def transcribe(self, pcm: bytes, rate: int) -> str:
        return await asyncio.to_thread(self._transcribe, pcm, rate)

    def _transcribe(self, pcm: bytes, rate: int) -> str:
        if not pcm:
            return ""
        with self._lock:
            proc = self._ensure()
            fd, name = tempfile.mkstemp(prefix="freefall-stt-", suffix=".wav")
            path = Path(name)
            try:
                with open(fd, "wb") as fh:
                    fh.write(pcm_to_wav(pcm, rate))
                t0 = time.perf_counter()
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(str(path) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                self.last_ms = (time.perf_counter() - t0) * 1000
                if not line:
                    raise RuntimeError("Windows speech helper stopped")
                answer = json.loads(line)
                if not answer.get("ok"):
                    raise RuntimeError(f"Windows speech helper: {answer.get('error', 'failed')}")
                return (answer.get("text") or "").strip()
            finally:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
