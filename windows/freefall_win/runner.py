"""Run a Freefall task or a Live voice session in-process on a worker thread.

The Windows panel drives freefall.win.desktop.DesktopSession, which owns the
capture loop, the mode executor (dry-run, background, drive, guide), Private
mode capture and the optional overlay marks:

- a task: DesktopSession.run_task with the panel's provider, mode and target;
- Live: DesktopSession.start_live (Gemini Live / OpenAI Realtime) stays
  connected until Stop, with microphone and speaker on the same session.

stdout is redirected into the panel log box, confirmations are answered with a
real dialog, and Stop cancels the asyncio task so the session's own cleanup
releases held keys/buttons and stops capture. Only one task or Live session
runs at a time.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import os
import threading
import types
from dataclasses import dataclass
from typing import Callable

from .settings import app_dir, key_env_name, load_keys


@dataclass
class Request:
    text: str | None = None
    live: bool = False  # kept for old callers; the mode decides whether input happens
    voice: bool = False
    provider: str = ""
    decider: str = ""
    stt: str = ""
    base_url: str = ""  # override the provider vendor's address (your own OpenAI-compatible server)
    mode: str = "dry"  # dry | background | drive | guide
    private: bool = False  # capture and act only in the target window
    target_hwnd: int = 0
    live_provider: str = ""


class _LineWriter(io.TextIOBase):
    """File-like object that turns brain prints into whole lines."""

    def __init__(self, put: Callable[[str], None]) -> None:
        self._put = put
        self._buf = ""
        self._lock = threading.Lock()

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return False

    def write(self, s: str) -> int:
        with self._lock:
            self._buf += s
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                self._put(line.rstrip("\r"))
        return len(s)

    def flush(self) -> None:
        with self._lock:
            if self._buf:
                self._put(self._buf.rstrip("\r"))
                self._buf = ""


class Runner:
    """One task or Live session at a time, on a worker thread with its own asyncio loop."""

    def __init__(
        self,
        on_line: Callable[[str], None],
        on_done: Callable[[int], None],
        confirm: Callable[[object, object], bool] | None = None,
        overlay=None,
    ) -> None:
        self._on_line = on_line
        self._on_done = on_done
        self._confirm = confirm
        self.overlay = overlay
        self.instant_state: dict = {}
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._lock = threading.Lock()
        self._kind: str | None = None
        self._stop_requested = threading.Event()
        self.running = False

    @property
    def is_live(self) -> bool:
        return bool(self.running and self._kind == "live")

    # ------------------------------------------------------------- start
    def _begin(self, kind: str, worker, req: Request) -> bool:
        with self._lock:
            if self.running:
                return False
            self.running = True
            self._kind = kind
            self._stop_requested.clear()
        self._thread = threading.Thread(target=worker, args=(req,), name=f"freefall-{kind}", daemon=True)
        self._thread.start()
        return True

    def start(self, req: Request) -> bool:
        return self._begin("task", self._task_worker, req)

    def start_live(self, req: Request) -> bool:
        return self._begin("live", self._live_worker, req)

    def stop(self) -> None:
        # The worker needs a moment to import the brain and create its loop.
        # Remember the request so a Stop pressed before _task exists is not lost.
        self._stop_requested.set()
        loop, task = self._loop, self._task
        if loop is not None and task is not None and not task.done():
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass

    def wait(self, timeout: float | None = None) -> None:
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout)

    # ------------------------------------------------------------- workers
    def _loop_run(self, writer: "_LineWriter", main) -> int:
        code = 1
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
            task = self._loop.create_task(main)
            self._task = task
            if self._stop_requested.is_set():
                task.cancel()
            try:
                code = self._loop.run_until_complete(task)
            except asyncio.CancelledError:
                writer.write("stopped by the user\n")
                code = 130
        writer.flush()
        return code

    def _finish(self, code: int) -> None:
        loop = self._loop
        if loop is not None:
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            try:
                loop.close()
            except Exception:
                pass
        self._loop = None
        self._task = None
        self._kind = None
        self._stop_requested.clear()
        with self._lock:
            self.running = False
        try:
            self._on_done(code)
        except Exception:
            pass

    def _task_worker(self, req: Request) -> None:
        code = 1
        writer = _LineWriter(self._on_line)
        try:
            self._apply_keys()
            args, cfg = self._build(req)
            code = self._loop_run(writer, self._task_main(req, cfg))
        except BaseException as exc:  # a missing package, a bad config: show it, do not die
            writer.write(f"error: {type(exc).__name__}: {exc}")
            writer.flush()
            code = 1
        finally:
            self._finish(code)

    def _live_worker(self, req: Request) -> None:
        code = 1
        writer = _LineWriter(self._on_line)
        try:
            self._apply_keys()
            args, cfg = self._build(req)
            code = self._loop_run(writer, self._live_main(req, cfg))
        except BaseException as exc:
            writer.write(f"error: {type(exc).__name__}: {exc}")
            writer.flush()
            code = 1
        finally:
            self._finish(code)

    async def _task_main(self, req: Request, cfg) -> int:
        from freefall.win.desktop import DesktopSession, normalize_mode

        mode = normalize_mode(req.mode)
        session = DesktopSession(
            cfg, mode=mode, private=req.private, target_hwnd=req.target_hwnd or None,
            overlay=self.overlay, confirm=self._confirm, instant_state=self.instant_state,
        )
        try:
            result = await session.run_task(req.text or "")
        finally:
            await session.close()
        ok = {"done", "asked", "max_turns"} | ({"unverified"} if mode in ("dry-run", "guide") else set())
        return 0 if result.status in ok else 1

    async def _live_main(self, req: Request, cfg) -> int:
        from freefall.win.desktop import DesktopSession

        stop = asyncio.Event()

        def on_event(kind: str, data: dict) -> None:
            if kind == "live.state" and not data.get("on"):
                stop.set()

        session = DesktopSession(
            cfg, mode=req.mode, private=req.private, target_hwnd=req.target_hwnd or None,
            overlay=self.overlay, confirm=self._confirm, on_event=on_event,
            instant_state=self.instant_state,
        )
        try:
            name = await session.start_live(provider=req.live_provider or None)
            print(f"live: connected to {name}. Speak naturally; press Stop to end.")
            await stop.wait()
        finally:
            await session.close()
        return 0

    # ------------------------------------------------------------- config
    def _apply_keys(self) -> None:
        """Hand the keys the user saved in the app to the brain, as env vars."""
        for vendor, key in load_keys().items():
            env = key_env_name(vendor)
            if env and key:
                os.environ[env] = key

    def _build(self, req: Request):
        from freefall.cli import _config_from_args

        args = types.SimpleNamespace(
            cmd="run",
            config=None,
            key_env=None,
            display=None,
            exclude_app=None,
            capture_backend="auto",
            provider=req.provider or None,
            decider=req.decider or None,
            text=req.text,
            voice=req.voice,
            voice_file=None,
            dry_run=not req.live,
            live=req.live,
            yes_live=True,
            max_turns=None,
            fps=None,
            runs_dir=None,
            no_tap=False,
            no_confirm=False,
            quiet=False,
            stt=req.stt or None,
        )
        cfg = _config_from_args(args)
        if req.base_url:
            from freefall.config import check_base_url, split_spec

            vendor, _ = split_spec(cfg.provider)
            url = req.base_url.strip()
            check_base_url(vendor, url)  # cleartext http only on loopback, no credentials in the URL
            cfg.base_urls[vendor] = url
        if req.live_provider:
            cfg.live_provider = req.live_provider
        if not os.path.isabs(str(cfg.runs_dir)):
            cfg.runs_dir = str(app_dir() / cfg.runs_dir)
        return args, cfg
