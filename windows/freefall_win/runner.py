"""Run one Freefall task in-process on a worker thread.

The panel drives the same brain the CLI and the macOS app use:
`freefall.cli._run_async` captures with mss, pumps the planner loop, gates
every command, and injects input through SendInput on Windows. Running it
in-process (rather than as a subprocess) lets the panel:

- show the brain's own lines live (stdout is redirected into the log box),
- answer confirmation requests with a real dialog instead of a terminal,
- stop cleanly: cancelling the asyncio task runs the brain's own finally,
  which releases held keys and buttons and removes the input hooks.

Only one task runs at a time.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import os
import sys
import threading
import types
from dataclasses import dataclass
from typing import Callable

from .settings import app_dir, key_env_name, load_keys


@dataclass
class Request:
    text: str | None = None
    live: bool = False
    voice: bool = False
    provider: str = ""
    decider: str = ""
    stt: str = ""
    base_url: str = ""  # override the provider vendor's address (your own OpenAI-compatible server)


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
    """One task at a time, on a worker thread with its own asyncio loop."""

    def __init__(
        self,
        on_line: Callable[[str], None],
        on_done: Callable[[int], None],
        confirm: Callable[[object, object], bool] | None = None,
    ) -> None:
        self._on_line = on_line
        self._on_done = on_done
        self._confirm = confirm
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._lock = threading.Lock()
        self.running = False

    # ------------------------------------------------------------- start
    def start(self, req: Request) -> bool:
        with self._lock:
            if self.running:
                return False
            self.running = True
        self._thread = threading.Thread(target=self._worker, args=(req,), name="freefall-task", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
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

    # ------------------------------------------------------------- worker
    def _worker(self, req: Request) -> None:
        code = 1
        writer = _LineWriter(self._on_line)
        try:
            self._apply_keys()
            args, cfg = self._build(req)
            from freefall.cli import _run_async

            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            with self._patch_confirm(), contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
                task = self._loop.create_task(_run_async(args, cfg))
                self._task = task
                try:
                    code = self._loop.run_until_complete(task)
                except asyncio.CancelledError:
                    writer.write("stopped by the user\n")
                    code = 130
            writer.flush()
        except BaseException as exc:  # a missing package, a bad config: show it, do not die
            writer.write(f"error: {type(exc).__name__}: {exc}")
            writer.flush()
            code = 1
        finally:
            loop = self._loop
            if loop is not None:
                try:
                    loop.close()
                except Exception:
                    pass
            self._loop = None
            self._task = None
            with self._lock:
                self.running = False
            try:
                self._on_done(code)
            except Exception:
                pass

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
        if not os.path.isabs(str(cfg.runs_dir)):
            cfg.runs_dir = str(app_dir() / cfg.runs_dir)
        return args, cfg

    @contextlib.contextmanager
    def _patch_confirm(self):
        """Replace the terminal prompt with the panel's dialog for this run."""
        import freefall.safety as safety
        import freefall.safety.gate as gate

        original = gate.terminal_confirm
        had = hasattr(safety, "terminal_confirm")
        original_export = getattr(safety, "terminal_confirm", None)
        confirm = self._confirm

        async def local_confirm(cmd, verdict):
            if confirm is None:
                return False
            return bool(await asyncio.to_thread(confirm, cmd, verdict))

        gate.terminal_confirm = local_confirm
        if had:
            safety.terminal_confirm = local_confirm
        try:
            yield
        finally:
            gate.terminal_confirm = original
            if had:
                safety.terminal_confirm = original_export
