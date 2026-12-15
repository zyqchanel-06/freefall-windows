"""freefall win: the Windows agent backend on the command line, in JSON.

Every command prints one JSON object on stdout and exits 0 when ok. The
typical agent loop is:

    freefall win observe --window notepad --out shot.jpg
    freefall win act --window notepad --rid 42.9310088 --action set_value --text "hello"
    freefall win observe --window notepad --out shot.jpg   # look at the result

Coordinates: the window shot and every element rect are in WINDOW pixels
(origin = the window rectangle top-left, the same space as the screenshot).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path


def _emit(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False))


# The last tree read per window. In a one-shot CLI it lives for this call only;
# under `freefall win serve` it survives between requests, so an act by rid
# reuses the live UI Automation object instead of walking the tree again.
_LAST: dict[int, list] = {}


def _fresh(w, *, limit: int, depth: int, include_offscreen: bool, with_actions: bool):
    from .uia import automation

    els = automation().elements(
        w, max_elements=limit, max_depth=depth, include_offscreen=include_offscreen, with_actions=with_actions
    )
    _LAST[w.hwnd] = els
    return els


def _cached(w, *, rid=None, index=None):
    els = _LAST.get(w.hwnd)
    if not els:
        return None
    from .uia import select

    try:
        return select(els, rid=rid, index=index)
    except LookupError:
        return None


def _utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _target(args):
    from .windows import find_window, foreground_window

    query = getattr(args, "window", None)
    if query:
        return find_window(query)
    w = foreground_window()
    if w is None:
        raise LookupError("no foreground window; pass --window <title|exe|hwnd:N|pid:N>")
    return w


def _parse_window(query: str):
    from .windows import find_window

    return find_window(query)


# ------------------------------------------------------------------ reading
def cmd_windows(args) -> dict:
    from .windows import list_windows

    windows = list_windows(
        include_hidden=args.all, include_untitled=args.all, include_tool=args.all
    )
    fg = next((w.hwnd for w in windows if w.foreground), None)
    return {"ok": True, "foreground": fg, "count": len(windows), "windows": [w.to_dict() for w in windows]}


def cmd_info(args) -> dict:
    w = _target(args)
    return {"ok": True, "window": w.to_dict()}


def cmd_shot(args) -> dict:
    from .screen import capture, write

    w = None if args.screen else _target(args)
    shot = capture(w, max_edge=args.max_edge, source=args.source, quality=args.quality)
    path = write(shot, args.out)
    return {"ok": True, "shot": shot.to_dict(path), "window": w.to_dict() if w else None}


def _elements(w, *, limit: int, depth: int, include_offscreen: bool, with_actions: bool):
    return _fresh(w, limit=limit, depth=depth, include_offscreen=include_offscreen, with_actions=with_actions)


def cmd_tree(args) -> dict:
    w = _target(args)
    els = _elements(w, limit=args.max, depth=args.depth, include_offscreen=args.all, with_actions=not args.no_actions)
    return {"ok": True, "window": w.to_dict(), "count": len(els), "elements": [e.to_dict() for e in els]}


def cmd_observe(args) -> dict:
    from .screen import capture, write

    w = _target(args)
    shot = capture(w, max_edge=args.max_edge, source=args.source, quality=args.quality)
    path = write(shot, args.out)
    els = _elements(w, limit=args.max, depth=args.depth, include_offscreen=args.all, with_actions=not args.no_actions)
    return {
        "ok": True,
        "window": w.to_dict(),
        "shot": shot.to_dict(path),
        "count": len(els),
        "elements": [e.to_dict() for e in els],
    }


# ------------------------------------------------------------------ acting
def _do_act(w, el, args) -> dict:
    from .uia import automation
    from . import input as win_input

    if args.action == "click":
        if "invoke" in el.actions:
            automation().act(el, "invoke")
            return {"ok": True, "action": "click", "via": "invoke", "element": el.to_dict()}
        x = el.rect[0] + el.rect[2] // 2
        y = el.rect[1] + el.rect[3] // 2
        done = win_input.click(w, x, y, how="foreground")
        return {"ok": True, "action": "click", "via": "click", "element": el.to_dict(), "input": done}
    via = automation().act(el, args.action, args.text)
    after = el.to_dict()
    if args.action == "set_value" and el.rid:
        # show the value the app now reports, not the one read before the action
        try:
            fresh = _elements(w, limit=400, depth=16, include_offscreen=True, with_actions=False)
            for e in fresh:
                if e.rid == el.rid:
                    after = e.to_dict()
                    break
        except Exception:
            pass
    return {"ok": True, "action": args.action, "via": via, "element": after}


def cmd_act(args) -> dict:
    from .uia import select

    w = _target(args)
    el = None if getattr(args, "all", False) else _cached(w, rid=args.rid, index=args.i)
    used_cache = el is not None
    if el is None:
        els = _elements(w, limit=400, depth=16, include_offscreen=bool(getattr(args, "all", False)), with_actions=True)
        el = select(els, rid=args.rid, index=args.i)
    try:
        return _do_act(w, el, args)
    except Exception:
        if not used_cache:
            raise
        # The cached element went stale (the app rebuilt the control): read the
        # tree again and retry once, same id.
        els = _elements(w, limit=400, depth=16, include_offscreen=True, with_actions=True)
        fresh = select(els, rid=args.rid, index=args.i)
        return _do_act(w, fresh, args)


def cmd_click(args) -> dict:
    from . import input as win_input

    w = _target(args)
    done = win_input.click(w, args.x, args.y, button=args.button, count=args.count, how=args.how)
    return {"ok": True, "window": w.to_dict(), "point": [args.x, args.y], "button": args.button, "input": done}


def _element_for_text(args, w):
    if not getattr(args, "rid", None) and not getattr(args, "i", None):
        return None
    from .uia import select

    els = _elements(w, limit=400, depth=16, include_offscreen=True, with_actions=True)
    return select(els, rid=args.rid, index=args.i)


def cmd_type(args) -> dict:
    from . import input as win_input
    from .uia import automation

    w = _target(args)
    text = args.text
    if args.text_file:
        text = Path(args.text_file).read_text(encoding="utf-8")
    if text is None:
        raise ValueError("give --text or --text-file")
    el = _element_for_text(args, w)
    if el is not None and args.how != "background":
        automation().act(el, "focus")
    done = win_input.type_text(w, text, how=args.how, hwnd=el.hwnd if el else None)
    return {"ok": True, "window": w.to_dict(), "input": done,
            "element": el.to_dict() if el is not None else None}


def cmd_key(args) -> dict:
    from . import input as win_input
    from .uia import automation

    w = _target(args)
    el = _element_for_text(args, w)
    if el is not None and args.how != "background":
        automation().act(el, "focus")
    done = win_input.send_keys(w, args.keys, how=args.how, hwnd=el.hwnd if el else None)
    return {"ok": True, "window": w.to_dict(), "input": done,
            "element": el.to_dict() if el is not None else None}


def cmd_focus(args) -> dict:
    from .windows import focus_window

    w = _target(args)
    ok = focus_window(w)
    return {"ok": bool(ok), "foreground": bool(ok), "window": w.to_dict()}


def cmd_wait(args) -> dict:
    w = _target(args)
    deadline = time.monotonic() + max(0.1, args.timeout)
    waited = 0.0
    last = 0
    started = time.monotonic()
    while True:
        els = _elements(w, limit=args.max, depth=args.depth, include_offscreen=False, with_actions=False)
        last = len(els)
        hits = [
            e for e in els
            if (not args.rid or e.rid == args.rid)
            and (not args.name or args.name.lower() in e.name.lower())
            and (not args.role or e.role == args.role)
        ]
        matched = bool(hits)
        if matched != bool(args.gone):
            waited = round(time.monotonic() - started, 2)
            return {"ok": True, "waited_s": waited, "found": hits[0].to_dict() if hits else None,
                    "matches": len(hits), "count": last}
        if time.monotonic() >= deadline:
            break
        time.sleep(max(0.05, args.interval))
    what = " ".join(x for x in (args.role, repr(args.name) if args.name else "", args.rid or "") if x) or "the element"
    return {
        "ok": False,
        "error": f"timeout after {args.timeout}s waiting until {what} is 'gone'" if args.gone
        else f"timeout after {args.timeout}s waiting for {what}",
        "count": last,
    }


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="freefall win", description="Windows agent backend: windows, shots, UI Automation, input")
    sub = p.add_subparsers(dest="cmd", required=True)

    def window_arg(sp, required=False):
        sp.add_argument("--window", "-w", required=required,
                        help="title substring, exe name, hwnd:N or pid:N (default: the foreground window)")

    sp = sub.add_parser("windows", help="list top-level windows (JSON)")
    sp.add_argument("--all", action="store_true", help="also hidden, untitled and tool windows")
    sp.set_defaults(func=cmd_windows)

    sp = sub.add_parser("info", help="one window's geometry and process")
    window_arg(sp)
    sp.set_defaults(func=cmd_info)

    def shot_args(sp, window=True):
        if window:
            window_arg(sp)
        sp.add_argument("--out", help="JPEG path (default: under LOCALAPPDATA Freefall shots)")
        sp.add_argument("--max-edge", type=int, default=None, help="downscale so the longest edge is at most N px")
        sp.add_argument("--source", choices=["auto", "print", "screen"], default="auto",
                        help="auto: PrintWindow, falling back to a screen grab when it is blank")
        sp.add_argument("--quality", type=int, default=80)

    sp = sub.add_parser("shot", help="screenshot one window (or the whole screen with --screen)")
    shot_args(sp)
    sp.add_argument("--screen", action="store_true", help="capture the whole virtual screen")
    sp.set_defaults(func=cmd_shot)

    def tree_args(sp, window=True):
        if window:
            window_arg(sp)
        sp.add_argument("--max", type=int, default=200, help="at most N elements")
        sp.add_argument("--depth", type=int, default=12)
        sp.add_argument("--all", action="store_true", help="include offscreen elements")
        sp.add_argument("--no-actions", action="store_true", help="skip the pattern probes (faster)")

    sp = sub.add_parser("tree", help="the window's UI Automation elements")
    tree_args(sp)
    sp.set_defaults(func=cmd_tree)

    sp = sub.add_parser("observe", help="one window: screenshot + elements in one call")
    window_arg(sp)
    shot_args(sp, window=False)
    tree_args(sp, window=False)
    sp.set_defaults(func=cmd_observe)

    from .uia import ACTIONS

    sp = sub.add_parser("act", help="run a UI Automation action on an element (or click it)")
    window_arg(sp)
    sp.add_argument("--rid", help="the element's runtime id from tree/observe")
    sp.add_argument("--i", type=int, help="its index in the newest tree (1-based)")
    sp.add_argument("--action", required=True, choices=[*ACTIONS, "click"])
    sp.add_argument("--text", help="text for set_value")
    sp.add_argument("--all", action="store_true")
    sp.set_defaults(func=cmd_act)

    sp = sub.add_parser("click", help="click a window pixel")
    window_arg(sp)
    sp.add_argument("--x", type=int, required=True)
    sp.add_argument("--y", type=int, required=True)
    sp.add_argument("--button", choices=["left", "right", "middle"], default="left")
    sp.add_argument("--count", type=int, default=1)
    sp.add_argument("--how", choices=["auto", "foreground", "background"], default="auto")
    sp.set_defaults(func=cmd_click)

    sp = sub.add_parser("type", help="type text into the window's focused control")
    window_arg(sp)
    sp.add_argument("--text")
    sp.add_argument("--text-file", help="read the text from a UTF-8 file")
    sp.add_argument("--rid")
    sp.add_argument("--i", type=int)
    sp.add_argument("--how", choices=["auto", "foreground", "background"], default="auto")
    sp.set_defaults(func=cmd_type)

    sp = sub.add_parser("key", help="press a key combo, e.g. ctrl+a or alt+f4")
    window_arg(sp)
    sp.add_argument("--keys", required=True)
    sp.add_argument("--rid")
    sp.add_argument("--i", type=int)
    sp.add_argument("--how", choices=["auto", "foreground", "background"], default="auto")
    sp.set_defaults(func=cmd_key)

    sp = sub.add_parser("focus", help="bring the window to the foreground (restoring it if minimized)")
    window_arg(sp)
    sp.set_defaults(func=cmd_focus)

    sp = sub.add_parser("serve", help="long-lived JSON over stdio: one request per line, one answer per line")
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("wait", help="wait until an element appears (or disappears with --gone)")
    window_arg(sp)
    sp.add_argument("--rid")
    sp.add_argument("--name", help="substring of the element name")
    sp.add_argument("--role", help="element role, e.g. dialog, button, edit")
    sp.add_argument("--timeout", type=float, default=10.0)
    sp.add_argument("--interval", type=float, default=0.25)
    sp.add_argument("--gone", action="store_true", help="wait until it disappears")
    sp.add_argument("--max", type=int, default=300)
    sp.add_argument("--depth", type=int, default=14)
    sp.set_defaults(func=cmd_wait)
    return p


def cmd_serve(args=None):
    from .serve import serve

    serve()
    return None  # serve writes its own answers


def main(argv: list[str] | None = None) -> int:
    _utf8_stdout()
    args = build_parser().parse_args(argv)
    try:
        result = args.func(args)
    except SystemExit:
        raise
    except Exception as exc:
        _emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1
    if result is None:
        return 0
    _emit(result)
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
