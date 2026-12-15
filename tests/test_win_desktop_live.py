"""Live mode and the panel Runner on a real Windows desktop (FREEFALL_WIN_LIVE=1)."""
from __future__ import annotations

import asyncio
import os
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("FREEFALL_WIN_LIVE") != "1",
    reason="set FREEFALL_WIN_LIVE=1 on a Windows desktop",
)


def test_live_agent_runs_through_the_desktop_session():
    from freefall.config import load_config
    from freefall.win.desktop import DesktopSession

    class Sink:
        def __init__(self):
            self.cmds = []

        def enqueue(self, cmd):
            self.cmds.append(cmd)

    async def run():
        sink = Sink()
        cfg = load_config(None, {"provider": "fake:demo", "decider": "local", "grounder": ""})
        s = DesktopSession(cfg, mode="dry-run", overlay=sink)
        try:
            name = await s.start_live("fake:fixture")
            assert name == "fake:fixture" and s.live is not None
            out = await s.live_act(["click 200 200", 'type "hi"'])
            assert any("ok, simulated" in line for line in out)
            assert any(c["kind"] == "point" for c in sink.cmds)
            d = await s.start("show me a dry run")
            assert d["task_id"] == 1
            await s.job
            assert s.tasks.get(1).status == "done"
            assert s.tasks.notes(1)
            await s.live_stop()
            assert s.live is None
        finally:
            await s.close()

    asyncio.run(run())


def test_runner_task_and_live_round_trip():
    from pathlib import Path

    windows = Path(__file__).resolve().parent.parent / "windows"
    if str(windows) not in sys.path:
        sys.path.insert(0, str(windows))
    from freefall_win.runner import Request, Runner

    lines: list[str] = []
    done: list[int] = []
    runner = Runner(lines.append, done.append)

    def wait_done(timeout=30.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if done:
                return done[-1]
            time.sleep(0.05)
        raise AssertionError("runner did not finish: " + "\n".join(lines[-20:]))

    assert runner.start(Request(text="show me a dry run", provider="fake:demo", decider="local", mode="dry"))
    code = wait_done()
    assert code == 0, lines[-10:]
    assert any("result: done" in line for line in lines)

    lines.clear()
    done.clear()
    req = Request(provider="fake:demo", decider="local", mode="dry", live_provider="fake:fixture")
    assert runner.start_live(req)
    deadline = time.time() + 25
    while time.time() < deadline and not any("connected to fake:fixture" in line for line in lines):
        time.sleep(0.1)
    assert any("connected to fake:fixture" in line for line in lines), lines[-20:]
    assert runner.is_live
    runner.stop()
    code = wait_done()
    assert code in (0, 130), lines[-10:]
    assert not runner.running
