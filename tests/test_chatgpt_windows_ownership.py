"""Windows trust checks and .cmd/.bat launching for the ChatGPT plan provider.

No real Codex CLI, no network. The pure owner/DACL logic is tested with fake
ACE tuples; the real Win32 calls and cmd.exe quoting are exercised on Windows
with a throwaway .cmd file.
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from freefall.providers import chatgpt

WIN = sys.platform == "win32"
windows_only = pytest.mark.skipif(not WIN, reason="Windows-only behaviour")

EVERYONE = "S-1-1-0"
USERS = "S-1-5-32-545"
AUTH_USERS = "S-1-5-11"
GUESTS = "S-1-5-32-546"
ANONYMOUS = "S-1-5-7"
CURRENT = "S-1-5-21-1-2-3-1001"
SYSTEM = "S-1-5-18"
ADMINS = "S-1-5-32-544"
TRUSTED_INSTALLER = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
ALLOW = 0x00
DENY = 0x01
READ_EXEC = 0x1200A0  # FILE_GENERIC_READ | FILE_GENERIC_EXECUTE
WRITE_DATA = 0x00000002
APPEND_DATA = 0x00000004
DELETE_CHILD = 0x00000040
DELETE = 0x00010000
WRITE_DAC = 0x00040000
WRITE_OWNER = 0x00080000
GENERIC_ALL = 0x10000000
GENERIC_WRITE = 0x40000000
COMSPEC = r"C:\Windows\System32\cmd.exe"


def ace(sid, mask=WRITE_DATA, ace_type=ALLOW, flags=0):
    return (ace_type, flags, sid, mask)


# ------------------------------------------------------------------- owner + DACL
@pytest.mark.parametrize("owner", [CURRENT, SYSTEM, ADMINS, TRUSTED_INSTALLER])
def test_owner_may_be_current_user_system_administrators_or_trustedinstaller(owner):
    assert chatgpt._win_trusted_owner(owner, CURRENT)
    assert chatgpt._win_security_ok(owner, CURRENT, ())


def test_missing_or_foreign_owner_is_refused():
    assert not chatgpt._win_trusted_owner(None, CURRENT)
    assert not chatgpt._win_trusted_owner("", CURRENT)
    assert not chatgpt._win_trusted_owner("S-1-5-21-9-9-9-9999", CURRENT)
    assert not chatgpt._win_trusted_owner(CURRENT, None)
    assert chatgpt._win_trusted_owner(CURRENT.lower(), CURRENT)  # SID compare ignores case


@pytest.mark.parametrize("sid", [EVERYONE, USERS, AUTH_USERS, GUESTS, ANONYMOUS])
@pytest.mark.parametrize("mask", [WRITE_DATA, APPEND_DATA, GENERIC_WRITE, GENERIC_ALL, WRITE_DAC, WRITE_OWNER,
                                  DELETE, DELETE_CHILD])
def test_broad_principal_write_rights_are_refused(sid, mask):
    assert not chatgpt._win_dacl_safe([ace(sid, mask)])
    assert not chatgpt._win_security_ok(CURRENT, CURRENT, [ace(sid, mask)])


@pytest.mark.parametrize("sid", [EVERYONE, USERS, AUTH_USERS, GUESTS, ANONYMOUS])
def test_broad_principal_read_execute_is_fine(sid):
    assert chatgpt._win_dacl_safe([ace(sid, READ_EXEC)])


def test_deny_aces_and_writes_by_narrow_principals_are_fine():
    aces = [ace(EVERYONE, GENERIC_ALL, ace_type=DENY), ace(CURRENT, GENERIC_ALL), ace(ADMINS, GENERIC_WRITE)]
    assert chatgpt._win_dacl_safe(aces)


def test_inherit_only_broad_write_is_still_refused():
    assert not chatgpt._win_dacl_safe([ace(EVERYONE, WRITE_DATA, flags=0x08 | 0x10)])


@pytest.mark.parametrize("ace_type,flags,offset", [
    (0x00, 0, 8), (0x09, 0, 8), (0x05, 0, 12), (0x05, 1, 28), (0x05, 2, 28), (0x05, 3, 44),
    (0x0B, 0, 12), (0x01, 0, None), (0x11, 0, None),
])
def test_ace_sid_offsets(ace_type, flags, offset):
    assert chatgpt._win_ace_sid_offset(ace_type, flags) == offset


# --------------------------------------------------------------- platform branches
@windows_only
def test_ownership_issue_windows_uses_the_native_check(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert chatgpt.ownership_issue() is None
    assert chatgpt._win32_security() is not None


def test_ownership_issue_fails_closed_when_win32_api_is_missing(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(chatgpt, "_win32_security", lambda: None)
    assert "ownership" in (chatgpt.ownership_issue() or "")
    assert chatgpt._safe_owner(Path(__file__)) is False
    assert chatgpt.find_codex(None, env={}, home=Path(__file__).parent) is None


@pytest.mark.skipif(WIN, reason="POSIX getuid branch")
def test_posix_branch_keeps_the_getuid_check(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert chatgpt.ownership_issue() is None
    monkeypatch.delattr(os, "getuid", raising=False)
    assert chatgpt.ownership_issue() is not None


@windows_only
def test_safe_owner_uses_fake_win32_owner_and_dacl(monkeypatch, tmp_path):
    monkeypatch.setattr(chatgpt, "_windows_current_user_sid", lambda: CURRENT)
    monkeypatch.setattr(chatgpt, "_windows_security_info", lambda path: (CURRENT, ()))
    assert chatgpt._safe_owner(tmp_path) is True
    monkeypatch.setattr(chatgpt, "_windows_security_info",
                        lambda path: (CURRENT, (ace(EVERYONE, GENERIC_WRITE),)))
    assert chatgpt._safe_owner(tmp_path) is False
    monkeypatch.setattr(chatgpt, "_windows_security_info", lambda path: ("S-1-5-21-9-9-9-9999", ()))
    assert chatgpt._safe_owner(tmp_path) is False

    monkeypatch.setattr(chatgpt, "_windows_security_info", lambda path: (CURRENT, ()))

    def broken(path):
        raise OSError("no security descriptor")

    monkeypatch.setattr(chatgpt, "_windows_security_info", broken)
    assert chatgpt._safe_owner(tmp_path) is False

    monkeypatch.setattr(chatgpt, "_windows_security_info", lambda path: (CURRENT, ()))

    def no_token():
        raise OSError("no token")

    monkeypatch.setattr(chatgpt, "_windows_current_user_sid", no_token)
    assert chatgpt._safe_owner(tmp_path) is False


@windows_only
def test_real_win32_security_descriptor_accepts_own_temp_folder_and_file(tmp_path):
    # Exercises the ctypes calls for real: owner + DACL of a temp folder and file.
    assert chatgpt._safe_owner(tmp_path) is True
    exe = tmp_path / "codex.cmd"
    exe.write_text("@echo off\r\n", encoding="ascii")
    assert chatgpt._safe_owner(exe) is True
    assert chatgpt.trusted_executable(exe) == str(exe)


@windows_only
def test_real_acl_with_everyone_write_is_refused(tmp_path):
    icacls = shutil.which("icacls")
    if not icacls:
        pytest.skip("icacls is not available")
    exe = tmp_path / "codex.cmd"
    exe.write_text("@echo off\r\n", encoding="ascii")
    assert chatgpt.trusted_executable(exe) == str(exe)
    grant = subprocess.run([icacls, str(exe), "/grant", "*S-1-1-0:(W)"], capture_output=True, text=True)
    if grant.returncode != 0:
        pytest.skip(f"could not change the test ACL: {grant.stderr or grant.stdout}")
    try:
        assert chatgpt._safe_owner(exe) is False
        assert chatgpt.trusted_executable(exe) is None
    finally:
        subprocess.run([icacls, str(exe), "/remove:g", "*S-1-1-0"], capture_output=True, text=True)
    assert chatgpt.trusted_executable(exe) == str(exe)


# ------------------------------------------------------------ candidates and discovery
@windows_only
def test_windows_candidate_dirs_and_system_path(tmp_path):
    home = tmp_path / "home"
    dirs = chatgpt._candidate_dirs(home)
    assert dirs[0] == str(home / "AppData" / "Roaming" / "npm")
    for expected in (home / ".local" / "bin", home / ".cargo" / "bin",
                     home / "AppData" / "Local" / "Programs" / "codex"):
        assert str(expected) in dirs
    assert all(d.startswith(str(home)) for d in dirs)
    assert not any(d.startswith("/usr/") or d.startswith("/opt/") for d in dirs)
    assert any(p.lower().endswith("\\system32") for p in chatgpt._SYSTEM_PATH)
    root = os.environ.get("SystemRoot", r"C:\Windows").lower()
    assert all(p.lower().startswith(root) for p in chatgpt._SYSTEM_PATH)
    assert "PATH" not in chatgpt._ENV_KEEP
    assert {"SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
            "HOMEDRIVE", "HOMEPATH", "TEMP", "TMP", "SYSTEMDRIVE", "OS", "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE"} <= chatgpt._ENV_KEEP


@windows_only
def test_windows_find_codex_tries_exe_then_cmd_then_bat(tmp_path):
    home = tmp_path / "home"
    bindir = Path(chatgpt._candidate_dirs(home)[0])
    bindir.mkdir(parents=True)
    exe, cmd, bat = (bindir / name for name in ("codex.exe", "codex.cmd", "codex.bat"))
    for f in (exe, cmd, bat):
        f.write_text("@echo off\r\n", encoding="ascii")
    early = tmp_path / "early"
    early.mkdir()
    (early / "codex.exe").write_text("MZ", encoding="ascii")
    env = {"PATH": str(early)}  # an earlier PATH folder must not shadow the usual install folder
    assert chatgpt.find_codex(None, env=env, home=home) == str(exe)
    exe.unlink()
    assert chatgpt.find_codex(None, env=env, home=home) == str(cmd)
    cmd.unlink()
    assert chatgpt.find_codex(None, env=env, home=home) == str(bat)
    bat.unlink()
    (early / "codex.exe").unlink()
    assert chatgpt.find_codex(None, env=env, home=home) is None


@windows_only
def test_windows_explicit_codex_bin_accepts_cmd_and_bat_only(tmp_path):
    good = tmp_path / "codex.cmd"
    good.write_text("@echo off\r\n", encoding="ascii")
    bat = tmp_path / "codex.bat"
    bat.write_text("@echo off\r\n", encoding="ascii")
    for path in (good, bat):
        assert chatgpt.find_codex(SimpleNamespace(codex_bin=str(path)), env={}, home=tmp_path) == str(path)
    ps1 = tmp_path / "codex.ps1"
    ps1.write_text("1", encoding="ascii")
    assert chatgpt.find_codex(SimpleNamespace(codex_bin=str(ps1)), env={}, home=tmp_path) is None
    assert chatgpt.find_codex(SimpleNamespace(codex_bin="codex.cmd"), env={}, home=tmp_path) is None
    assert chatgpt.find_codex(SimpleNamespace(codex_bin=str(tmp_path / "missing.cmd")), env={},
                              home=tmp_path) is None


@windows_only
def test_windows_trusted_executable_accepts_only_exe_cmd_bat(tmp_path):
    for index, name in enumerate(("codex.exe", "codex.cmd", "codex.bat", "codex.CMD")):
        sub = tmp_path / f"d{index}"
        sub.mkdir()
        f = sub / name
        f.write_text("x", encoding="ascii")
        assert chatgpt.trusted_executable(f) == str(f)
    for index, name in enumerate(("codex", "codex.ps1", "codex.js", "codex.cmd.txt")):
        sub = tmp_path / f"n{index}"
        sub.mkdir()
        f = sub / name
        f.write_text("x", encoding="ascii")
        assert chatgpt.trusted_executable(f) is None
    assert chatgpt.trusted_executable("codex.cmd") is None
    assert chatgpt.trusted_executable(tmp_path / "missing.cmd") is None


# ------------------------------------------------------------- .cmd/.bat wrapping
@windows_only
def test_process_argv_wraps_cmd_and_bat_under_cmd_exe():
    env = {"COMSPEC": COMSPEC}
    for script in (r"C:\Tools\codex.cmd", r"C:\Tools\codex.bat"):
        argv = [script, "app-server", "-c", 'web_search="disabled"']
        assert chatgpt.process_argv(argv, env) == [COMSPEC, "/d", "/s", "/c", *argv]
    exe = [r"C:\Tools\codex.exe", "app-server"]
    assert chatgpt.process_argv(exe, env) == exe
    assert chatgpt.process_argv([r"C:\Tools\codex.cmd"]) == [os.environ.get("COMSPEC", COMSPEC),
                                                                 "/d", "/s", "/c", r"C:\Tools\codex.cmd"]


@pytest.mark.skipif(WIN, reason="POSIX never wraps in cmd.exe")
def test_process_argv_leaves_posix_argv_alone():
    argv = ["/usr/local/bin/codex", "app-server"]
    assert chatgpt.process_argv(argv) == argv


@windows_only
def test_cmd_command_line_quotes_every_token():
    argv = [r"C:\Program Files\A & B\codex.cmd", "app-server", "arg & more", 'say "hi"']
    line = chatgpt._cmd_command_line(argv, {"COMSPEC": COMSPEC})
    assert line == (r'"C:\Windows\System32\cmd.exe" /d /s /c '
                    r'""C:\Program Files\A & B\codex.cmd" "app-server" "arg & more" "say ""hi""""')


@windows_only
def test_spawn_process_uses_the_wrapped_command_line(monkeypatch):
    seen = {}

    async def fake_spawn(cmdline, *, cwd, env):
        seen["cmdline"], seen["cwd"], seen["env"] = cmdline, cwd, env
        return "fake-process"

    monkeypatch.setattr(chatgpt, "_spawn_command_line", fake_spawn)
    env = {"COMSPEC": COMSPEC}
    out = asyncio.run(chatgpt._spawn_process([r"C:\Tools\codex.cmd", "app-server"], cwd=None, env=env))
    assert out == "fake-process"
    assert seen["cmdline"].startswith(r'"C:\Windows\System32\cmd.exe" /d /s /c ')
    assert r'"C:\Tools\codex.cmd" "app-server"' in seen["cmdline"]


@windows_only
def test_run_and_process_transport_launch_a_real_cmd_with_awkward_arguments(tmp_path):
    script = tmp_path / "argdump.py"
    script.write_text("import json, sys\nprint(json.dumps({'argv': sys.argv[1:]}))\n", encoding="utf-8")
    cmd = tmp_path / "arg dump.cmd"
    cmd.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="ascii")
    args = ["app-server", "-c", 'web_search="disabled"', "arg & more", 'say "hi"', ""]
    done = chatgpt._run([str(cmd), *args])
    assert done is not None and done.returncode == 0, done
    assert json.loads(done.stdout)["argv"] == args

    async def go():
        transport = chatgpt.ProcessTransport([str(cmd), *args])
        try:
            await transport.start()
            return await transport.recv()
        finally:
            await transport.close()

    assert asyncio.run(go()) == {"argv": args}


# -------------------------------------------------------------------- child_env
@windows_only
def test_child_env_windows_rebuilds_path_and_never_leaks_api_keys(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    codex = bindir / "codex.cmd"
    codex.write_text("@echo off\r\n", encoding="ascii")
    home = tmp_path / "home"
    npm = home / "AppData" / "Roaming" / "npm"
    npm.mkdir(parents=True)
    system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    env = {
        "SYSTEMROOT": system_root, "WINDIR": system_root, "COMSPEC": os.environ.get("COMSPEC", COMSPEC),
        "PATHEXT": ".EXE;.CMD;.BAT", "USERPROFILE": str(home), "APPDATA": str(home / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(home / "AppData" / "Local"), "HOMEDRIVE": "C:", "HOMEPATH": "\\Users\\test",
        "TEMP": str(tmp_path), "TMP": str(tmp_path), "SYSTEMDRIVE": "C:", "OS": "Windows_NT",
        "NUMBER_OF_PROCESSORS": "8", "PROCESSOR_ARCHITECTURE": "AMD64",
        "PATH": os.pathsep.join([str(bindir), "/usr/bin", "/opt/homebrew/bin", "relative"]),
        "OPENAI_API_KEY": "sk-not-for-codex", "OPENROUTER_API_KEY": "sk-or-not-for-codex",
        "FREEFALL_APP_KEYS": "OPENAI_API_KEY", "LC_TEST": "1",
    }
    out = chatgpt.child_env(str(codex), env=env, home=home)
    assert not {"OPENAI_API_KEY", "OPENROUTER_API_KEY", "FREEFALL_APP_KEYS"} & set(out)
    for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                "HOMEDRIVE", "HOMEPATH", "TEMP", "TMP", "SYSTEMDRIVE", "OS", "NUMBER_OF_PROCESSORS",
                "PROCESSOR_ARCHITECTURE"):
        assert out[key] == env[key]
    assert "LC_TEST" in out
    entries = out["PATH"].split(os.pathsep)
    assert all(os.path.isabs(e) for e in entries)
    assert str(bindir) in entries and str(npm) in entries
    assert not {"/usr/bin", "/opt/homebrew/bin", "relative"} & set(entries)
    assert all(entry.lower().startswith(system_root.lower()) or os.path.isdir(entry) for entry in entries)
