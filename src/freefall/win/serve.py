"""freefall win serve: the agent backend as a long-lived JSON-over-stdio service.

One request per line on stdin, one answer per line on stdout:

    {"id": 1, "cmd": "tree", "window": "notepad", "max": 40}
    {"id": 2, "cmd": "act", "window": "notepad", "rid": "42.9310088", "action": "set_value", "text": "hi"}

The keys are the CLI flags with underscores (--max-edge -> "max_edge", --gone ->
"gone": true, --i -> "i": 3). "id" is echoed back. "cmd": "help" lists them.

The process keeps its UI Automation client and the last element tree per
window, so an act by rid reuses the live element instead of re-walking the
tree, and no Python/COM startup is paid per step. Anything malformed gets an
{"ok": false, "error": ...} answer: one bad request never ends the service.
"""
from __future__ import annotations

import contextlib
import io
import json
import sys

from .cli import build_parser, main as cli_main


def request_argv(req: dict) -> list[str]:
    """A JSON request to the CLI argument vector of the same command."""
    cmd = req.get("cmd")
    if not isinstance(cmd, str) or not cmd or cmd.startswith("-"):
        raise ValueError("a request needs \"cmd\": a subcommand name such as tree, observe or act")
    argv = [cmd]
    for key, value in req.items():
        if key in ("cmd", "id"):
            continue
        if value is None or value is False:
            continue
        if not isinstance(key, str) or not key or key.startswith("-"):
            raise ValueError(f"bad option name {key!r}")
        flag = "--" + key.replace("_", "-")
        if value is True:
            argv.append(flag)
        elif isinstance(value, (str, int, float)):
            argv.extend([flag, str(value)])
        else:
            raise ValueError(f"option {key!r} must be a string, number or boolean")
    return argv


def handle(line: str, parser=None) -> dict:
    """One request line -> one answer object. Never raises."""
    parser = parser or build_parser()
    req_id = None
    try:
        req = json.loads(line)
        if not isinstance(req, dict):
            raise ValueError("a request is one JSON object")
        req_id = req.get("id")
        if req.get("cmd") in ("help", "?"):
            answer = {"ok": True, "help": parser.format_help()}
        else:
            argv = request_argv(req)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = cli_main(argv)
                except SystemExit as exc:  # argparse usage error
                    code = exc.code if isinstance(exc.code, int) else 2
            text = out.getvalue().strip()
            if text:
                answer = json.loads(text.splitlines()[-1])
            else:
                answer = {"ok": False, "error": (err.getvalue().strip() or "no answer")[-500:]}
            answer.setdefault("exit", code)
    except json.JSONDecodeError as exc:
        answer = {"ok": False, "error": f"bad JSON: {exc}"}
    except Exception as exc:
        answer = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if req_id is not None:
        answer["id"] = req_id
    return answer


def serve(stdin=None, stdout=None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for stream in (stdin, stdout):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = build_parser()
    while True:
        line = stdin.readline()
        if not line:
            return 0
        line = line.strip()
        if not line:
            continue
        answer = handle(line, parser)
        stdout.write(json.dumps(answer, ensure_ascii=False) + "\n")
        stdout.flush()
