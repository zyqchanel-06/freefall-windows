"""ChatGPT plan provider: plans through the user's own Codex CLI.

`chatgpt:` runs the Codex CLI the user already installed and signed in with
(`codex login`), in app-server mode over stdio (JSON-RPC, one JSON object per
line). People with a ChatGPT plan can then run Freefall without an API key.

What Freefall does and does not do here:

- It finds `codex` in the usual install folders, then absolute PATH folders
  (never empty, relative or current-folder entries), or takes an absolute
  `codex_bin` / FREEFALL_CODEX_BIN. The file and its folder must be owned by
  root or the user and not writable by others. It never installs or downloads
  it, and every Codex command runs with that one path, a trimmed environment
  (no API keys) and the home or an empty folder as working folder.
- It never reads, copies or forwards the user's Codex credentials. It only
  runs the CLI, which signs in by itself; sign-in state comes from the
  protocol's `account/read` (account type and plan, no token) or from
  `codex login status`, whose output is classified and never printed.
- Codex runs locked down: the shell, apps, plugins, browser, computer use,
  image tools, sub-agents and web search are off, every configured MCP server
  is disabled for this process (the list must be read in full, and the running
  app-server must then report no MCP server on, or the provider stops), the sandbox is read-only, approvals are never
  granted, threads are ephemeral (not saved) and the working directory is an
  empty folder. The model gets exactly one tool, `freefall_commands`, which
  hands Freefall command lines back.
- Lines from that tool are yielded as plain text, so they go through the same
  LineParser, safety gate and mode (dry-run, background, drive) as every other
  provider. If Codex starts any other tool, the turn is interrupted and the
  step fails closed.

Each `stream()` call is one ephemeral thread with one turn: the brain sends a
fresh system prompt and context every turn, so no history is kept in Codex.
One app-server process is shared per event loop and binary.
"""
from __future__ import annotations

import asyncio
import atexit
import json
import os
import re
import subprocess
import sys
from collections import deque
from glob import glob
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Iterable, Sequence

from .. import __version__
from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec

TOOL_NAME = "freefall_commands"
MAX_LINES_PER_CALL = 24
MAX_LINE_CHARS = 2000

TOOL_DESCRIPTION = (
    "Hand Freefall the next command lines to run on the user's Mac. Each string is one command in the "
    "Freefall grammar from your instructions (for example: press cmd+t, click 412 230, type \"hello\", "
    "done \"summary\"). Freefall checks every line with its safety gate before anything happens."
)
TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "name": TOOL_NAME,
    "description": TOOL_DESCRIPTION,
    "inputSchema": {
        "type": "object",
        "properties": {
            "lines": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "maxItems": MAX_LINES_PER_CALL,
                "description": "Command lines, in order, one command per string.",
            }
        },
        "required": ["lines"],
        "additionalProperties": False,
    },
}

TOOL_PREAMBLE = (
    "You are running inside Freefall through the Codex CLI. You have exactly one tool, "
    f"{TOOL_NAME}. Deliver this turn's command lines by calling {TOOL_NAME} once with all of them, "
    "then end your turn. Do not write the commands as chat text and do not use any other tool.\n\n"
)

# Codex features turned off for the Freefall process, when this Codex version
# has them (an unknown `--disable` name makes Codex refuse to start).
DISABLE_FEATURES = (
    "shell_tool", "unified_exec", "apps", "plugins", "browser_use", "browser_use_external", "computer_use",
    "in_app_browser", "image_generation", "view_image", "multi_agent", "multi_agent_v2", "memories", "hooks",
    "goals", "sleep_tool", "tool_suggest", "web_search_request", "web_search_cached", "standalone_web_search",
    "skill_mcp_dependency_install", "request_permissions_tool",
)
# Fail closed: refuse to run a Codex that cannot turn these off.
REQUIRED_DISABLED = ("shell_tool",)
# Thread items a Freefall turn may contain. Anything else means Codex used a
# tool it should not have: the turn is interrupted and the step fails.
ALLOWED_ITEMS = {"userMessage", "agentMessage", "reasoning", "plan", "dynamicToolCall", "contextCompaction"}
_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")
_V1_APPROVALS = {"execCommandApproval", "applyPatchApproval"}
_V2_APPROVALS = {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}

SIGN_IN_HINT = "Run `codex login` in Terminal and choose Sign in with ChatGPT."
INSTALL_HINT = ("Freefall could not find a trusted Codex CLI. Install it yourself (see developers.openai.com/codex), "
                "run `codex login`, or set codex_bin / FREEFALL_CODEX_BIN to its absolute path.")


# ------------------------------------------------------------------ finding the CLI
# Groups whose members can already act as root (macOS): a folder they may write
# to is as trusted as a root-owned one. Homebrew's /opt/homebrew/bin is admin-writable.
_TRUSTED_GIDS = {0, 80}  # wheel, admin
_POSIX_SYSTEM_PATH = ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]

# Windows: the file types Codex can be installed as, in the order tried.
_WIN_EXEC_EXTS = (".exe", ".cmd", ".bat")

# Owners trusted to hold the Codex CLI besides the current user.
_WIN_TRUSTED_OWNER_SIDS = frozenset({
    "S-1-5-18",  # NT AUTHORITY\SYSTEM
    "S-1-5-32-544",  # BUILTIN\Administrators
    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",  # NT SERVICE\TrustedInstaller
})
# Broad principals that must not be able to write to the CLI or its folder.
_WIN_BROAD_SIDS = frozenset({
    "S-1-1-0",  # Everyone
    "S-1-5-11",  # Authenticated Users
    "S-1-5-32-545",  # BUILTIN\Users
    "S-1-5-32-546",  # BUILTIN\Guests
    "S-1-5-7",  # ANONYMOUS LOGON
    "S-1-5-4",  # INTERACTIVE
    "S-1-5-2",  # NETWORK
    "S-1-5-3",  # BATCH
    "S-1-5-6",  # SERVICE
    "S-1-2-1",  # CONSOLE LOGON
    "S-1-15-2-1",  # ALL APPLICATION PACKAGES
    "S-1-15-2-2",  # ALL RESTRICTED APPLICATION PACKAGES
})
# Access-mask bits that let the holder rewrite or replace the CLI. File and
# folder rights share the low 16 bits; DELETE and WRITE_DAC/WRITE_OWNER let a
# holder remove the file or take it over as well.
_WIN_WRITE_MASK = (
    0x00000002  # FILE_WRITE_DATA / FILE_ADD_FILE
    | 0x00000004  # FILE_APPEND_DATA / FILE_ADD_SUBDIRECTORY
    | 0x00000010  # FILE_WRITE_EA
    | 0x00000040  # FILE_DELETE_CHILD
    | 0x00000100  # FILE_WRITE_ATTRIBUTES
    | 0x00010000  # DELETE
    | 0x00040000  # WRITE_DAC
    | 0x00080000  # WRITE_OWNER
    | 0x10000000  # GENERIC_ALL
    | 0x40000000  # GENERIC_WRITE
)
# ACE types that grant access and whose SID we know how to find.
_WIN_ALLOW_ACE_TYPES = {0x00, 0x05, 0x09, 0x0B}
# ACE types that never grant access: deny, audit/alarm and label ACEs.
_WIN_IGNORED_ACE_TYPES = {
    0x01, 0x02, 0x03, 0x06, 0x07, 0x08, 0x0A, 0x0C, 0x0D, 0x0E, 0x0F, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15,
}

_OWNERSHIP_UNAVAILABLE = ("Freefall could not find a trusted Codex CLI because file ownership checks "
                          "are unavailable on this platform. Choose another provider.")


def _is_windows() -> bool:
    """Read at call time so tests can exercise both platform branches."""
    return sys.platform == "win32"


def _system_path() -> list[str]:
    """The system folders Codex (and cmd.exe) may need on PATH."""
    if not _is_windows():
        return list(_POSIX_SYSTEM_PATH)
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    return [os.path.join(root, "System32"), root, os.path.join(root, "System32", "Wbem"),
            os.path.join(root, "System32", "WindowsPowerShell", "v1.0")]


_SYSTEM_PATH = _system_path()


def _windows_candidate_dirs(home: Path) -> list[str]:
    return [str(home / "AppData" / "Roaming" / "npm"), str(home / ".local" / "bin"),
            str(home / ".cargo" / "bin"), str(home / ".bun" / "bin"), str(home / ".volta" / "bin"),
            str(home / "AppData" / "Local" / "Programs" / "codex"),
            str(home / "AppData" / "Local" / "Programs" / "Codex"),
            str(home / "AppData" / "Local" / "Programs" / "OpenAI" / "Codex"),
            str(home / "scoop" / "shims")]


def _candidate_dirs(home: Path) -> list[str]:
    """Where `codex` usually lives. Searched before PATH, so an earlier PATH
    folder cannot shadow a normal install."""
    if _is_windows():
        return _windows_candidate_dirs(home)
    dirs = [str(home / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin", str(home / ".npm-global/bin"),
            str(home / ".bun/bin"), str(home / ".volta/bin"), str(home / ".cargo/bin")]
    dirs += sorted(glob(str(home / ".nvm/versions/node/*/bin")), reverse=True)
    return dirs


def _win_trusted_owner(owner_sid: str | None, user_sid: str | None) -> bool:
    sid = (owner_sid or "").upper()
    if not sid:
        return False
    return sid in _WIN_TRUSTED_OWNER_SIDS or (bool(user_sid) and sid == user_sid.upper())


def _win_dacl_safe(aces: Iterable[tuple[int, int, str, int]]) -> bool:
    """True when no allow ACE gives a broad principal a way to rewrite the
    file. ACEs are (type, flags, SID string, access mask)."""
    for ace_type, _flags, sid, mask in aces:
        if ace_type in _WIN_ALLOW_ACE_TYPES and (sid or "").upper() in _WIN_BROAD_SIDS and mask & _WIN_WRITE_MASK:
            return False
    return True


def _win_security_ok(owner_sid: str | None, user_sid: str | None,
                     aces: Iterable[tuple[int, int, str, int]]) -> bool:
    """Owner is this user, SYSTEM, Administrators or TrustedInstaller and the
    DACL gives no broad principal write-like access."""
    return _win_trusted_owner(owner_sid, user_sid) and _win_dacl_safe(aces)


def _win_ace_sid_offset(ace_type: int, object_flags: int = 0) -> int | None:
    """Byte offset of the SID in an allow ACE, or None for any other type."""
    if ace_type in (0x00, 0x09):
        return 8
    if ace_type in (0x05, 0x0B):
        return 12 + (16 if object_flags & 0x01 else 0) + (16 if object_flags & 0x02 else 0)
    return None


class _Win32Security:
    """The Win32 calls the trust check needs (ctypes, no new dependencies):
    GetNamedSecurityInfoW for owner and DACL, GetAce for every ACE, and the
    process token's user SID."""

    _SE_FILE_OBJECT = 1
    _OWNER_INFO = 0x00000001
    _DACL_INFO = 0x00000004
    _TOKEN_QUERY = 0x0008
    _TokenUser = 1
    _ERROR_INSUFFICIENT_BUFFER = 122

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes as wt

        self.ctypes = ctypes
        self.wt = wt
        self._user_sid: str | None = None
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        def bind(dll, name, argtypes, restype):
            fn = getattr(dll, name)
            fn.argtypes = argtypes
            fn.restype = restype
            return fn

        self.GetNamedSecurityInfoW = bind(advapi32, "GetNamedSecurityInfoW", [
            wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ], wt.DWORD)
        self.GetSecurityDescriptorDacl = bind(advapi32, "GetSecurityDescriptorDacl", [
            ctypes.c_void_p, ctypes.POINTER(wt.BOOL), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wt.BOOL),
        ], wt.BOOL)
        self.GetAce = bind(advapi32, "GetAce", [ctypes.c_void_p, wt.DWORD, ctypes.POINTER(ctypes.c_void_p)], wt.BOOL)
        self.ConvertSidToStringSidW = bind(advapi32, "ConvertSidToStringSidW",
                                            [ctypes.c_void_p, ctypes.POINTER(wt.LPWSTR)], wt.BOOL)
        self.OpenProcessToken = bind(advapi32, "OpenProcessToken",
                                     [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)], wt.BOOL)
        self.GetTokenInformation = bind(advapi32, "GetTokenInformation",
                                        [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD,
                                         ctypes.POINTER(wt.DWORD)], wt.BOOL)
        self.GetCurrentProcess = bind(kernel32, "GetCurrentProcess", [], wt.HANDLE)
        self.LocalFree = bind(kernel32, "LocalFree", [wt.HLOCAL], wt.HLOCAL)
        self.CloseHandle = bind(kernel32, "CloseHandle", [wt.HANDLE], wt.BOOL)

        class ACE_HEADER(ctypes.Structure):
            _fields_ = [("AceType", ctypes.c_ubyte), ("AceFlags", ctypes.c_ubyte), ("AceSize", ctypes.c_ushort)]

        class ACL(ctypes.Structure):
            _fields_ = [("AclRevision", ctypes.c_ubyte), ("Sbz1", ctypes.c_ubyte), ("AclSize", ctypes.c_ushort),
                        ("AceCount", ctypes.c_ushort), ("Sbz2", ctypes.c_ushort)]

        self.ACE_HEADER, self.ACL = ACE_HEADER, ACL

    def _sid_string(self, sid: int) -> str:
        ctypes = self.ctypes
        text = self.wt.LPWSTR()
        if not self.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            raise OSError(ctypes.get_last_error(), "ConvertSidToStringSidW failed")
        try:
            if not text.value:
                raise OSError(1, "ConvertSidToStringSidW returned no string")
            return str(text.value)
        finally:
            self.LocalFree(ctypes.cast(text, ctypes.c_void_p))

    def current_user_sid(self) -> str:
        if self._user_sid is not None:
            return self._user_sid
        ctypes = self.ctypes
        token = ctypes.c_void_p()
        if not self.OpenProcessToken(self.GetCurrentProcess(), self._TOKEN_QUERY, ctypes.byref(token)):
            raise OSError(ctypes.get_last_error(), "OpenProcessToken failed")
        try:
            size = self.wt.DWORD(0)
            ok = self.GetTokenInformation(token, self._TokenUser, None, 0, ctypes.byref(size))
            err = ctypes.get_last_error()
            if ok or err != self._ERROR_INSUFFICIENT_BUFFER or not size.value:
                raise OSError(err or 1, "GetTokenInformation size failed")
            buf = (ctypes.c_ubyte * size.value)()
            if not self.GetTokenInformation(token, self._TokenUser, buf, size.value, ctypes.byref(size)):
                raise OSError(ctypes.get_last_error(), "GetTokenInformation failed")
            sid = ctypes.c_void_p.from_buffer(buf).value
            if not sid:
                raise OSError(1, "token has no user SID")
            self._user_sid = self._sid_string(sid)
            return self._user_sid
        finally:
            self.CloseHandle(token)

    def _aces(self, acl_ptr: int) -> tuple[tuple[int, int, str, int], ...]:
        ctypes = self.ctypes
        count = self.ACL.from_address(acl_ptr).AceCount
        out: list[tuple[int, int, str, int]] = []
        for index in range(count):
            ace = ctypes.c_void_p()
            if not self.GetAce(ctypes.c_void_p(acl_ptr), index, ctypes.byref(ace)):
                raise OSError(ctypes.get_last_error(), "GetAce failed")
            if not ace.value:
                raise OSError(1, "GetAce returned no ACE")
            head = self.ACE_HEADER.from_address(ace.value)
            if head.AceType in _WIN_IGNORED_ACE_TYPES:
                continue
            flags = 0
            if head.AceType in (0x05, 0x0B):
                flags = ctypes.c_uint32.from_address(ace.value + 8).value
            offset = _win_ace_sid_offset(head.AceType, flags)
            if offset is None:
                raise OSError(1, f"unsupported ACE type 0x{head.AceType:02x}")
            if offset + 8 > head.AceSize:
                raise OSError(1, "ACE is too small to hold a SID")
            mask = ctypes.c_uint32.from_address(ace.value + 4).value
            out.append((head.AceType, head.AceFlags, self._sid_string(ace.value + offset), mask))
        return tuple(out)

    def read(self, path: str) -> tuple[str, tuple[tuple[int, int, str, int], ...]]:
        """(owner SID string, ACEs) for `path`; raises OSError when the owner
        or DACL cannot be read or the DACL is missing (absent = everyone)."""
        ctypes = self.ctypes
        owner, group, dacl, sacl, sd = (ctypes.c_void_p() for _ in range(5))
        err = self.GetNamedSecurityInfoW(
            path, self._SE_FILE_OBJECT, self._OWNER_INFO | self._DACL_INFO, ctypes.byref(owner),
            ctypes.byref(group), ctypes.byref(dacl), ctypes.byref(sacl), ctypes.byref(sd))
        if err != 0:
            raise OSError(err, f"GetNamedSecurityInfoW failed for {path!r}")
        try:
            if not sd.value or not owner.value:
                raise OSError(1, f"no owner security information for {path!r}")
            present, defaulted, pdacl = self.wt.BOOL(), self.wt.BOOL(), ctypes.c_void_p()
            if not self.GetSecurityDescriptorDacl(sd, ctypes.byref(present), ctypes.byref(pdacl),
                                                  ctypes.byref(defaulted)):
                raise OSError(ctypes.get_last_error(), "GetSecurityDescriptorDacl failed")
            if not present.value or not pdacl.value:
                raise OSError(1, f"no DACL on {path!r} (unrestricted)")
            return self._sid_string(owner.value), self._aces(pdacl.value)
        finally:
            if sd.value:
                self.LocalFree(ctypes.c_void_p(sd.value))


_WIN32_SECURITY: Any = None


def _win32_security() -> _Win32Security | None:
    """The Win32 bindings, loaded once; None when this platform has none (or
    they fail to load). Callers fail closed when it is None."""
    global _WIN32_SECURITY
    if not _is_windows():
        return None
    if _WIN32_SECURITY is None:
        try:
            _WIN32_SECURITY = _Win32Security()
        except Exception:
            _WIN32_SECURITY = False
    return _WIN32_SECURITY or None


def _windows_security_info(path: str) -> tuple[str, tuple[tuple[int, int, str, int], ...]]:
    api = _win32_security()
    if api is None:
        raise OSError(1, "Windows security information is unavailable")
    return api.read(path)


def _windows_current_user_sid() -> str:
    api = _win32_security()
    if api is None:
        raise OSError(1, "Windows security information is unavailable")
    return api.current_user_sid()


def ownership_issue() -> str | None:
    """A message when this platform cannot check who owns files, else None."""
    if _is_windows():
        return None if _win32_security() is not None else _OWNERSHIP_UNAVAILABLE
    if not hasattr(os, "getuid"):
        return _OWNERSHIP_UNAVAILABLE
    return None


def _safe_owner_windows(path: Path) -> bool:
    try:
        owner_sid, aces = _windows_security_info(str(path))
        user_sid = _windows_current_user_sid()
    except Exception:  # no descriptor, no token, unparseable ACL: fail closed
        return False
    return _win_security_ok(owner_sid, user_sid, aces)


def _safe_owner(path: Path) -> bool:
    """Owned by root or this user, not writable by others (or by a group that is
    not wheel/admin). On Windows: the owner is this user, SYSTEM,
    Administrators or TrustedInstaller and no broad principal can write to the
    file or folder. Any check that cannot be completed is not trusted."""
    if ownership_issue():
        return False
    if _is_windows():
        return _safe_owner_windows(path)
    try:
        st = path.stat()
    except OSError:
        return False
    if st.st_uid not in (0, os.getuid()) or st.st_mode & 0o002:
        return False
    return not (st.st_mode & 0o020) or st.st_gid in _TRUSTED_GIDS


def trusted_executable(path: str | Path) -> str | None:
    """`path` itself (absolute, unresolved) when it is an executable file that
    nobody but root, admins or this user can replace: the file, its folder,
    and the file and folder a symlink points to. On Windows only .exe, .cmd and
    .bat files count (PATHEXT style). Else None."""
    p = Path(path)
    if not p.is_absolute():
        return None
    windows = _is_windows()
    if windows and p.suffix.lower() not in _WIN_EXEC_EXTS:
        return None
    try:
        real = p.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not real.is_file():
        return None
    if not windows and not os.access(real, os.X_OK):
        return None
    if all(_safe_owner(x) for x in {p.parent, real, real.parent}):
        return str(p)
    return None


def _path_dirs(env: dict[str, str]) -> list[str]:
    """PATH folders that may be searched: absolute only, never empty, relative or the current folder."""
    try:
        cwd = os.path.realpath(os.getcwd())
    except OSError:
        cwd = None
    out = []
    for entry in env.get("PATH", "").split(os.pathsep):
        if _is_windows():
            entry = entry.strip().strip('"')
        if not entry or not os.path.isabs(entry) or os.path.realpath(entry) == cwd:
            continue
        out.append(entry)
    return out


def _codex_names() -> tuple[str, ...]:
    """File names tried in a folder, in order: just `codex` on POSIX, and
    codex.exe, codex.cmd, codex.bat on Windows (PATHEXT style)."""
    return tuple("codex" + ext for ext in _WIN_EXEC_EXTS) if _is_windows() else ("codex",)


def find_codex(config: Any = None, env: dict[str, str] | None = None, home: Path | None = None) -> str | None:
    """Absolute path to the user's Codex CLI, or None. Looks only; never installs.

    An explicit `codex_bin` / FREEFALL_CODEX_BIN must be an absolute path to
    a trusted executable, and nothing else is tried. Otherwise the usual install
    folders come first, then absolute PATH folders (empty, relative and
    current-folder entries are skipped). Every candidate must pass
    `trusted_executable`. Callers keep the returned path and use it for every
    Codex command they run."""
    if ownership_issue():
        return None
    env = os.environ if env is None else env
    explicit = (getattr(config, "codex_bin", "") or env.get("FREEFALL_CODEX_BIN") or "").strip()
    if explicit:
        p = os.path.expanduser(explicit)
        return trusted_executable(p) if os.path.isabs(p) else None
    seen: set[str] = set()
    names = _codex_names()
    for folder in [*_candidate_dirs(home or Path.home()), *_path_dirs(env)]:
        if folder in seen or not _safe_owner(Path(folder)):
            continue
        seen.add(folder)
        for name in names:
            found = trusted_executable(os.path.join(folder, name))
            if found:
                return found
    return None


# Environment the Codex CLI gets: what it needs to run and reach the network,
# never the brain's API keys (OPENAI_API_KEY and friends) or anything else.
_POSIX_ENV_KEEP = {"HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "TERM", "CODEX_HOME", "SSL_CERT_FILE",
                   "SSL_CERT_DIR", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY", "https_proxy", "http_proxy",
                   "no_proxy", "all_proxy", "__CF_USER_TEXT_ENCODING"}
# Windows variables cmd.exe, node and Codex need to start and find their own
# files. PATH is rebuilt by child_env, never copied from the brain's process.
_WINDOWS_ENV_KEEP = {"SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                     "HOMEDRIVE", "HOMEPATH", "TEMP", "TMP", "SYSTEMDRIVE", "OS", "NUMBER_OF_PROCESSORS",
                     "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "PROCESSOR_LEVEL", "PROCESSOR_REVISION",
                     "USERNAME", "USERDOMAIN", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
                     "COMMONPROGRAMFILES", "CODEX_HOME", "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY",
                     "HTTP_PROXY", "NO_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "no_proxy", "all_proxy"}


def _env_keep() -> set[str]:
    return _WINDOWS_ENV_KEEP if _is_windows() else _POSIX_ENV_KEEP


_ENV_KEEP = _env_keep()


def _windows_runtime_dirs() -> list[str]:
    """Folders the npm-installed Codex launcher needs on PATH (node.exe)."""
    program_files = os.environ.get("ProgramFiles") or r"C:\Program Files"
    program_files_x86 = os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"
    return [os.path.join(program_files, "nodejs"), os.path.join(program_files_x86, "nodejs")]


def child_env(codex: str, env: dict[str, str] | None = None, home: Path | None = None) -> dict[str, str]:
    """A trimmed environment for Codex. PATH holds only trusted folders: where
    `codex` was found, where it really lives (an npm install runs
    `#!/usr/bin/env node`), the usual install folders and the system ones."""
    env = os.environ if env is None else env
    keep = _env_keep()
    if _is_windows():
        out = {k: v for k, v in env.items() if k.upper() in keep or k.upper().startswith("LC_")}
    else:
        out = {k: v for k, v in env.items() if k in keep or k.startswith("LC_")}
    folders = [os.path.dirname(codex), os.path.dirname(os.path.realpath(codex)),
               *_candidate_dirs(home or Path.home())]
    if _is_windows():
        folders += _windows_runtime_dirs()
    folders += _system_path()
    path: list[str] = []
    for f in folders:
        if f not in path and os.path.isdir(f) and _safe_owner(Path(f)):
            path.append(f)
    out["PATH"] = os.pathsep.join(path)
    return out


def _comspec(env: dict[str, str] | None = None) -> str:
    """cmd.exe for wrapping .cmd/.bat files: %COMSPEC%, else System32\\cmd.exe."""
    env = os.environ if env is None else env
    comspec = env.get("COMSPEC") or env.get("ComSpec")
    if comspec:
        return comspec
    root = env.get("SYSTEMROOT") or env.get("SystemRoot") or env.get("WINDIR") or r"C:\Windows"
    return os.path.join(root, "System32", "cmd.exe")


def _is_batch(path: str | os.PathLike[str]) -> bool:
    return os.path.splitext(str(path))[1].lower() in (".cmd", ".bat")


def process_argv(argv: Sequence[str], env: dict[str, str] | None = None) -> list[str]:
    """The argv to spawn for `argv`. On Windows CreateProcess cannot start a
    .cmd/.bat itself, so it runs through `cmd.exe /d /s /c`: the result keeps
    argv[0] as the batch file and adds cmd.exe, /d, /s and /c in front.
    Callers still use the original argv[0] for child_env. Anything else,
    including every POSIX argv, comes back unchanged."""
    args = list(argv)
    if _is_windows() and args and _is_batch(args[0]):
        return [_comspec(env), "/d", "/s", "/c", *args]
    return args


def _cmd_quote(arg: str) -> str:
    """One token quoted for cmd.exe: double quotes keep spaces and & | < > ^ ( )
    literal; a literal double quote is written as two of them."""
    return '"' + str(arg).replace('"', '""') + '"'


def _cmd_command_line(argv: Sequence[str], env: dict[str, str] | None = None) -> str:
    """The raw CreateProcess command line that runs a batch `argv` through
    `cmd.exe /d /s /c`. The /c command is wrapped in an extra pair of quotes
    (cmd /s strips it) and every token is quoted for cmd.exe, so spaces,
    quotes and shell metacharacters in paths or arguments stay data."""
    wrapped = process_argv(argv, env)
    if len(wrapped) < 5 or wrapped[1:4] != ["/d", "/s", "/c"]:
        return subprocess.list2cmdline(wrapped)
    inner = " ".join(_cmd_quote(a) for a in wrapped[4:])
    return f"{_cmd_quote(wrapped[0])} /d /s /c \"{inner}\""


_SUBPROCESS_LIMIT = 32 * 1024 * 1024


async def _spawn_command_line(cmdline: str, *, cwd: str | None,
                              env: dict[str, str] | None) -> asyncio.subprocess.Process:
    """Start an already-quoted Windows command line. asyncio's public exec API
    joins argv with subprocess.list2cmdline, which escapes quotes for the C
    runtime rather than for cmd.exe; passing the finished line through the
    same Windows transport keeps cmd.exe's own quoting rules."""
    loop = asyncio.get_running_loop()
    protocol = asyncio.subprocess.SubprocessStreamProtocol(limit=_SUBPROCESS_LIMIT, loop=loop)
    make = getattr(loop, "_make_subprocess_transport", None)
    if make is None:
        return await asyncio.create_subprocess_shell(
            cmdline, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=_SUBPROCESS_LIMIT)
    transport = await make(protocol, cmdline, False, asyncio.subprocess.PIPE, asyncio.subprocess.PIPE,
                           asyncio.subprocess.PIPE, 0, cwd=cwd, env=env)
    return asyncio.subprocess.Process(transport, protocol, loop)


async def _spawn_process(argv: list[str], *, cwd: str | None = None,
                         env: dict[str, str] | None = None) -> asyncio.subprocess.Process:
    if _is_windows() and argv and _is_batch(argv[0]):
        return await _spawn_command_line(_cmd_command_line(argv, env), cwd=cwd, env=env)
    return await asyncio.create_subprocess_exec(
        *process_argv(argv), cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=_SUBPROCESS_LIMIT)


def _run(argv: list[str], timeout: float = 15) -> subprocess.CompletedProcess | None:
    """Run a Codex CLI command: trimmed environment, home folder as the working
    folder (no project config from wherever the brain was started)."""
    try:
        env = child_env(argv[0])
        if _is_windows() and argv and _is_batch(argv[0]):
            return subprocess.run(_cmd_command_line(argv, env), capture_output=True, text=True, timeout=timeout,
                                  stdin=subprocess.DEVNULL, env=env, cwd=str(Path.home()))
        return subprocess.run(process_argv(argv), capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, env=env, cwd=str(Path.home()))
    except (OSError, subprocess.SubprocessError):
        return None


def login_status(codex: str, run: Callable[..., Any] = _run) -> str:
    """"chatgpt", "api-key", "signed-out" or "unknown". Runs `codex login status`
    and classifies its words; the output itself is never returned or printed."""
    r = run([codex, "login", "status"])
    if r is None:
        return "unknown"
    text = f"{r.stdout or ''}\n{r.stderr or ''}".lower()
    if r.returncode != 0 or "not logged in" in text:
        return "signed-out"
    if "chatgpt" in text:
        return "chatgpt"
    if "api key" in text:
        return "api-key"
    return "unknown"


def available_features(codex: str, run: Callable[..., Any] = _run) -> set[str]:
    r = run([codex, "features", "list"])
    if r is None or r.returncode != 0:
        return set()
    return {line.split()[0] for line in r.stdout.splitlines() if line.strip()}


MCP_LIST_FAILED = "could not list Codex MCP servers, so Freefall cannot turn them off"


def mcp_server_names(codex: str, run: Callable[..., Any] = _run, flags: Sequence[str] = ()) -> list[str] | None:
    """Names of every MCP server in the user's Codex config (only the names are
    kept), or None when the list cannot be read completely. `flags` are the
    app-server's `--disable` flags: with plugins off, plugin servers are gone,
    and an override for a server Codex does not have makes it refuse to start."""
    r = run([codex, *flags, "mcp", "list", "--json"])
    if r is None or r.returncode != 0:
        return None
    try:
        data = json.loads(r.stdout)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, list):
        return None
    names = []
    for s in data:
        if not isinstance(s, dict) or not isinstance(s.get("name"), str) or not s["name"]:
            return None  # an entry we cannot name is a server we cannot turn off
        names.append(s["name"])
    return names


def launch_argv(codex: str, run: Callable[..., Any] = _run) -> list[str]:
    """The locked-down `codex app-server` command line. Raises ProviderError when
    this Codex cannot be locked down (fail closed)."""
    features = available_features(codex, run)
    missing = [f for f in REQUIRED_DISABLED if f not in features]
    if missing:
        raise ProviderError(f"this Codex CLI cannot turn off {', '.join(missing)}, so Freefall will not run it. "
                            "Update Codex (`codex --version`) and try again.")
    flags = [x for f in DISABLE_FEATURES if f in features for x in ("--disable", f)]
    names = mcp_server_names(codex, run, flags)
    if names is None:
        raise ProviderError(MCP_LIST_FAILED)
    argv = [codex, "app-server", *flags, "-c", 'web_search="disabled"']
    for name in names:  # every server, also those already off: the override is what we can prove
        if not _BARE_KEY.match(name):
            raise ProviderError(f"cannot turn off the Codex MCP server {name!r} for Freefall; rename or disable "
                                "it in ~/.codex/config.toml")
        argv += ["-c", f"mcp_servers.{name}.enabled=false"]
    return argv


def disabled_mcp_servers(argv: Sequence[str]) -> set[str]:
    """The MCP server names `launch_argv` turned off."""
    return {a[len("mcp_servers."):-len(".enabled=false")] for a in argv
            if a.startswith("mcp_servers.") and a.endswith(".enabled=false")}


async def verify_no_mcp(client: "CodexClient", disabled: set[str]) -> None:
    """Ask the running app-server which MCP servers it has. Every one must be a
    server Freefall turned off, with no tools. Anything else, or no answer,
    stops the provider before any thread starts (fail closed)."""
    cursor = None
    for _ in range(50):
        params: dict[str, Any] = {"detail": "toolsAndAuthOnly"}
        if cursor:
            params["cursor"] = cursor
        try:
            page = await client.request("mcpServerStatus/list", params, timeout=30)
        except ProviderError as exc:
            raise ProviderError(f"could not confirm that Codex MCP servers are off ({exc}), so Freefall will not "
                                "use this Codex") from exc
        data = page.get("data") if isinstance(page, dict) else None
        if not isinstance(data, list):
            raise ProviderError("could not confirm that Codex MCP servers are off (unexpected answer)")
        for server in data:
            name = server.get("name") if isinstance(server, dict) else None
            if name not in disabled or server.get("tools"):
                raise ProviderError(f"the Codex MCP server {name!r} is still on, so Freefall will not use this Codex. "
                                    "Disable it in ~/.codex/config.toml")
        cursor = page.get("nextCursor")
        if not cursor:
            return
    raise ProviderError("could not confirm that Codex MCP servers are off (too many pages)")


# ---------------------------------------------------------------------- transport
class Transport:
    """One JSON-RPC peer: newline-delimited JSON objects."""

    async def send(self, msg: dict) -> None:
        raise NotImplementedError

    async def recv(self) -> dict | None:
        """Next message, or None when the peer is gone."""
        raise NotImplementedError

    async def close(self) -> None:
        raise NotImplementedError

    def stderr_tail(self) -> str:
        return ""


_LIVE_PIDS: set[int] = set()


@atexit.register
def _kill_leftovers() -> None:
    for pid in list(_LIVE_PIDS):
        try:
            os.kill(pid, 15)
        except OSError:
            pass


class ProcessTransport(Transport):
    """Runs the Codex CLI as a child process and speaks JSON-RPC on its stdio."""

    def __init__(self, argv: list[str], cwd: str | None = None, env: dict[str, str] | None = None):
        self.argv, self.cwd = argv, cwd
        self.env = child_env(argv[0]) if env is None else env
        self.proc: asyncio.subprocess.Process | None = None
        self._err: deque[str] = deque(maxlen=20)
        self._err_task: asyncio.Task | None = None

    async def start(self) -> None:
        try:
            self.proc = await _spawn_process(self.argv, cwd=self.cwd, env=self.env)
        except OSError as exc:
            raise ProviderError(f"could not start the Codex CLI ({exc.strerror or exc})") from exc
        _LIVE_PIDS.add(self.proc.pid)
        self._err_task = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        while line := await self.proc.stderr.readline():
            self._err.append(line.decode("utf-8", "replace").rstrip())

    def stderr_tail(self) -> str:
        return " | ".join(list(self._err)[-3:])[-400:]

    async def send(self, msg: dict) -> None:
        if not self.proc or not self.proc.stdin or self.proc.stdin.is_closing():
            raise ProviderError("the Codex CLI is not running")
        self.proc.stdin.write((json.dumps(msg, separators=(",", ":")) + "\n").encode())
        try:
            await self.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise ProviderError("the Codex CLI closed its input") from exc

    async def recv(self) -> dict | None:
        assert self.proc and self.proc.stdout
        while True:
            try:
                line = await self.proc.stdout.readline()
            except (ValueError, asyncio.LimitOverrunError):
                continue  # an oversized line: skip it rather than stall
            if not line:
                return None
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                return msg

    async def close(self) -> None:
        p = self.proc
        if p is None:
            return
        if p.returncode is None:
            try:
                if p.stdin and not p.stdin.is_closing():
                    p.stdin.close()
                await asyncio.wait_for(p.wait(), 2)
            except (asyncio.TimeoutError, ProcessLookupError, OSError):
                try:
                    p.kill()
                    await p.wait()
                except ProcessLookupError:
                    pass
        _LIVE_PIDS.discard(p.pid)
        if self._err_task:
            self._err_task.cancel()


# ------------------------------------------------------------------ JSON-RPC client
class CodexClient:
    """JSON-RPC client for `codex app-server`. Routes server requests and
    notifications to the thread they belong to."""

    def __init__(self, transport: Transport):
        self.t = transport
        self._next = 0
        self._pending: dict[Any, asyncio.Future] = {}
        self._threads: dict[str, asyncio.Queue] = {}
        self._reader: asyncio.Task | None = None
        self.closed = False
        self.account: dict | None = None
        self.loop = asyncio.get_running_loop()

    async def start(self) -> None:
        self._reader = asyncio.create_task(self._read_loop())
        await self.request("initialize", {
            "clientInfo": {"name": "freefall", "title": "Freefall", "version": __version__},
            "capabilities": {"experimentalApi": True},  # needed for dynamicTools
        }, timeout=30)
        await self.t.send({"method": "initialized"})
        acct = await self.request("account/read", {}, timeout=30)
        self.account = acct.get("account") if isinstance(acct, dict) else None

    async def _read_loop(self) -> None:
        try:
            while (msg := await self.t.recv()) is not None:
                if "method" in msg:
                    tid = (msg.get("params") or {}).get("threadId") if isinstance(msg.get("params"), dict) else None
                    q = self._threads.get(tid) if tid else None
                    if q is not None:
                        q.put_nowait(msg)
                    elif "id" in msg:  # a server request for no thread we run: refuse it
                        await self._refuse(msg)
                elif "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut and not fut.done():
                        fut.set_result(msg)
        except ProviderError:
            pass
        finally:
            self.closed = True
            gone = ProviderError("the Codex CLI stopped" + (f": {self.t.stderr_tail()}" if self.t.stderr_tail() else ""))
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(gone)
            self._pending.clear()
            for q in self._threads.values():
                q.put_nowait(None)

    async def _refuse(self, msg: dict) -> None:
        await self.reply(msg, error={"code": -32601, "message": "not supported by Freefall"})

    async def request(self, method: str, params: dict, timeout: float = 60) -> Any:
        if self.closed:
            raise ProviderError("the Codex CLI is not running")
        self._next += 1
        rid = self._next
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        await self.t.send({"method": method, "id": rid, "params": params})
        try:
            msg = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError as exc:
            self._pending.pop(rid, None)
            raise ProviderError(f"the Codex CLI did not answer {method} in {timeout:.0f} s") from exc
        if "error" in msg:
            err = msg["error"] if isinstance(msg["error"], dict) else {}
            raise ProviderError(f"Codex {method} failed: {str(err.get('message') or 'error')[:200]}")
        return msg.get("result")

    async def reply(self, request: dict, result: Any = None, error: dict | None = None) -> None:
        body: dict[str, Any] = {"id": request["id"]}
        body.update({"error": error} if error is not None else {"result": result})
        try:
            await self.t.send(body)
        except ProviderError:
            pass

    def subscribe(self, thread_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._threads[thread_id] = q
        if self.closed:
            q.put_nowait(None)
        return q

    def unsubscribe(self, thread_id: str) -> None:
        self._threads.pop(thread_id, None)

    async def close(self) -> None:
        self.closed = True
        await self.t.close()
        if self._reader:
            self._reader.cancel()


# One app-server per command line, on the event loop that started it.
_CLIENTS: dict[tuple[str, ...], CodexClient] = {}
_LOCKS: dict[tuple[str, ...], tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}


async def shared_client(argv: list[str], cwd: str | None,
                        transport_factory: Callable[[list[str], str | None], Transport] | None = None) -> CodexClient:
    loop = asyncio.get_running_loop()
    key = tuple(argv)
    if key not in _LOCKS or _LOCKS[key][0] is not loop:
        _LOCKS[key] = (loop, asyncio.Lock())
    async with _LOCKS[key][1]:
        client = _CLIENTS.get(key)
        if client is not None and not client.closed and client.loop is loop:
            return client
        if transport_factory is not None:
            transport = transport_factory(argv, cwd)
        else:
            transport = ProcessTransport(argv, cwd)
        if hasattr(transport, "start"):
            await transport.start()
        client = CodexClient(transport)
        try:
            await client.start()
            await verify_no_mcp(client, disabled_mcp_servers(argv))
        except BaseException:
            await client.close()
            raise
        _CLIENTS[key] = client
        return client


async def close_all() -> None:
    """Stop every app-server this process started (tests, shutdown)."""
    for key, client in list(_CLIENTS.items()):
        _CLIENTS.pop(key, None)
        await client.close()
    _LOCKS.clear()


# ------------------------------------------------------------------------ provider
def split_lines(raw: Any) -> list[str]:
    """Tool arguments -> clean command lines (strings only, no blank lines, capped)."""
    items = raw.get("lines") if isinstance(raw, dict) else raw
    if isinstance(items, str):
        items = [items]
    if not isinstance(items, list):
        return []
    out: list[str] = []
    for item in items[:MAX_LINES_PER_CALL]:
        if not isinstance(item, str):
            continue
        for line in item.replace("\r", "\n").split("\n"):
            line = line.strip()
            if line:
                out.append(line[:MAX_LINE_CHARS])
    return out[:MAX_LINES_PER_CALL]


def build_input(messages: Sequence[Message], images: Sequence[Frame]) -> tuple[str, list[dict]]:
    """(instructions, turn input). Images go inline as data URLs, never to disk."""
    system = "\n\n".join(m.content for m in messages if m.role == "system" and m.content)
    convo = [m for m in messages if m.role != "system" and m.content]
    if len(convo) == 1:
        text = convo[0].content
    else:
        text = "\n\n".join(f"[{m.role}]\n{m.content}" for m in convo)
    items: list[dict] = [{"type": "image", "url": f.data_url()} for f in images]
    items.append({"type": "text", "text": text or "Look at the screen and choose the next commands.",
                  "text_elements": []})
    return TOOL_PREAMBLE + system, items


class ChatGPTProvider:
    """Plans with the user's ChatGPT plan through their own Codex CLI."""

    supports_images = True
    supports_audio_in = False
    coordinate_space = "pixels"

    def __init__(self, model: str = "", *, codex_bin: str | None = None, workdir: str | None = None,
                 effort: str = "low", argv: list[str] | None = None,
                 transport_factory: Callable[[list[str], str | None], Transport] | None = None,
                 turn_timeout_s: float = 90.0):
        self.model = "" if model in ("", "default") else model
        self.name = f"chatgpt:{self.model or 'default'}"
        self.codex_bin = codex_bin
        self.workdir = workdir
        self.effort = effort
        self._argv = argv
        self._factory = transport_factory
        self.turn_timeout_s = turn_timeout_s
        self.timing = StreamTiming()

    def _launch(self) -> list[str]:
        if self._argv is None:
            if not self.codex_bin:
                raise ProviderError(ownership_issue() or INSTALL_HINT)
            self._argv = launch_argv(self.codex_bin)
        return self._argv

    async def _client(self) -> CodexClient:
        argv = await asyncio.to_thread(self._launch) if self._argv is None else self._argv
        if self.workdir:
            Path(self.workdir).mkdir(mode=0o700, parents=True, exist_ok=True)
        client = await shared_client(argv, self.workdir, self._factory)
        if not client.account:
            raise ProviderError(f"the Codex CLI is not signed in. {SIGN_IN_HINT}")
        return client

    def _thread_params(self, instructions: str) -> dict:
        p: dict[str, Any] = {
            "baseInstructions": instructions,
            "sandbox": "read-only",
            "approvalPolicy": "never",
            "ephemeral": True,
            "dynamicTools": [TOOL_SPEC],
            "config": {"web_search": "disabled"},
            "serviceName": "freefall",
        }
        if self.workdir:
            p["cwd"] = self.workdir
        if self.model:
            p["model"] = self.model
        return p

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        client = await self._client()
        instructions, items = build_input(messages, images)
        started = await client.request("thread/start", self._thread_params(instructions))
        thread_id = str(((started or {}).get("thread") or {}).get("id") or "")
        if not thread_id:
            raise ProviderError("Codex thread/start returned no thread id")
        queue = client.subscribe(thread_id)
        turn_id = ""
        finished = False
        sent_lines = 0
        text: list[str] = []
        try:
            turn_params: dict[str, Any] = {"threadId": thread_id, "input": items}
            if self.effort:
                turn_params["effort"] = self.effort
            turn = await client.request("turn/start", turn_params)
            turn_id = str(((turn or {}).get("turn") or {}).get("id") or "")
            self.timing.mark_headers()
            # A deadline per read, not asyncio.timeout(): that would span the
            # yields below and could cancel the brain's own task.
            deadline = asyncio.get_running_loop().time() + self.turn_timeout_s
            while True:
                left = deadline - asyncio.get_running_loop().time()
                if left <= 0:
                    raise TimeoutError
                msg = await asyncio.wait_for(queue.get(), left)
                if msg is None:
                    raise ProviderError("the Codex CLI stopped mid-turn"
                                        + (f": {client.t.stderr_tail()}" if client.t.stderr_tail() else ""))
                method = msg.get("method")
                params = msg.get("params") or {}
                if "id" in msg:  # a request from Codex
                    if method == "item/tool/call" and params.get("tool") == TOOL_NAME and not params.get("namespace"):
                        lines = split_lines(params.get("arguments"))
                        await client.reply(msg, {"success": True, "contentItems": [{
                            "type": "inputText",
                            "text": f"Freefall received {len(lines)} line(s). Each one goes through its safety "
                                    "gate; you will see the result in the next screenshot. End your turn now.",
                        }]})
                        for line in lines:
                            self.timing.mark_token()
                            sent_lines += 1
                            yield line + "\n"
                        continue
                    await self._deny(client, msg)
                    raise ProviderError(f"Codex asked for {method or 'a tool'}, which Freefall does not allow; "
                                        "the step was stopped")
                if method == "item/started":
                    kind = (params.get("item") or {}).get("type")
                    tool = (params.get("item") or {}).get("tool")
                    if kind not in ALLOWED_ITEMS or (kind == "dynamicToolCall" and tool != TOOL_NAME):
                        raise ProviderError(f"Codex started a {kind} step, which Freefall does not allow; "
                                            "the step was stopped")
                elif method == "item/agentMessage/delta":
                    text.append(str(params.get("delta") or ""))
                elif method == "thread/tokenUsage/updated":
                    last = ((params.get("tokenUsage") or {}).get("last") or {})
                    self.timing.input_tokens = last.get("inputTokens", self.timing.input_tokens)
                    self.timing.output_tokens = last.get("outputTokens", self.timing.output_tokens)
                elif method == "error" and not params.get("willRetry"):
                    err = params.get("error") or {}
                    raise ProviderError(f"Codex error: {str(err.get('message') or 'unknown')[:200]}")
                elif method == "turn/completed":
                    finished = True
                    t = params.get("turn") or {}
                    if t.get("status") == "failed":
                        err = t.get("error") or {}
                        raise ProviderError(f"Codex turn failed: {str(err.get('message') or 'unknown')[:200]}")
                    break
            if not sent_lines and "".join(text).strip():
                # The model wrote its lines as chat text: the parser and the
                # safety gate decide what they are, as for any text provider.
                self.timing.mark_token()
                yield "".join(text).strip() + "\n"
        except TimeoutError as exc:
            raise ProviderError(f"the Codex turn took longer than {self.turn_timeout_s:.0f} s") from exc
        finally:
            client.unsubscribe(thread_id)
            if turn_id and not finished and not client.closed:
                # Stopped (Esc twice, a new utterance, an error): stop Codex too.
                # Fire and forget, so cancellation is never held up.
                try:
                    task = asyncio.ensure_future(client.request(
                        "turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout=5))
                    task.add_done_callback(lambda t: t.cancelled() or t.exception())
                except RuntimeError:
                    pass  # the event loop is already shutting down
            self.timing.mark_done()

    @staticmethod
    async def _deny(client: CodexClient, msg: dict) -> None:
        method = msg.get("method")
        if method in _V2_APPROVALS:
            await client.reply(msg, {"decision": "cancel"})
        elif method in _V1_APPROVALS:
            await client.reply(msg, {"decision": "abort"})
        else:
            await client.reply(msg, error={"code": -32601, "message": "not supported by Freefall"})


def create(model: str, config: Any) -> ChatGPTProvider:
    data_dir = Path(getattr(config, "data_dir", "") or Path.home() / ".freefall").expanduser()
    return ChatGPTProvider(
        model,
        codex_bin=find_codex(config),
        workdir=str(data_dir / "chatgpt-workdir"),
        effort=getattr(config, "codex_effort", "low"),
    )
