"""Panel diagnostics: uncaught errors land in %APPDATA%\\Freefall\\panel.log.

A windowed Python app has no console, so a startup crash would otherwise be
silent. The log holds tracebacks only, never task output or keys.
"""
from __future__ import annotations

import sys
import threading
import time
import traceback
from pathlib import Path

from .settings import app_dir


def log_path() -> Path:
    return app_dir() / "panel.log"


def log(text: str) -> None:
    try:
        with log_path().open("a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {text.rstrip()}\n")
    except Exception:
        pass


def install() -> None:
    def hook(exc_type, exc, tb):
        log("".join(traceback.format_exception(exc_type, exc, tb)))
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = hook

    def thread_hook(args):
        if args.exc_type is SystemExit:
            return
        log("".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))

    threading.excepthook = thread_hook
