"""Freefall for Windows: GUI settings and DPAPI-protected API keys.

The brain's own configuration (provider defaults, safety, capture) stays where
Freefall already keeps it: ~/.config/freefall/config.toml and the environment.
This module owns only what the Windows desktop app adds:

- settings.json in %APPDATA%\\Freefall: which model and voice input the panel
  starts a task with.
- keys.dpapi.json in the same folder: API keys the user pasted into the app,
  encrypted with DPAPI (CryptProtectData, current-user scope) so the file alone
  is useless on another account or machine. The plaintext exists only in memory
  and is handed to the task as environment variables.

No key is ever written to settings.json, logs or command lines.
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import sys
from ctypes import wintypes
from pathlib import Path

APP_NAME = "Freefall"

#: Vendors the app offers a key field for, with the env var the brain reads.
KEY_VENDORS: list[tuple[str, str]] = [
    ("openai-compatible", "OPENAI_COMPATIBLE_API_KEY"),  # any OpenAI-style endpoint: your own URL + key
    ("openrouter", "OPENROUTER_API_KEY"),
    ("openai", "OPENAI_API_KEY"),
    ("anthropic", "ANTHROPIC_API_KEY"),
    ("gemini", "GEMINI_API_KEY"),
    ("deepseek", "DEEPSEEK_API_KEY"),
    ("dashscope", "DASHSCOPE_API_KEY"),
    ("moonshot", "MOONSHOT_API_KEY"),
    ("zhipu", "ZHIPU_API_KEY"),
    ("siliconflow", "SILICONFLOW_API_KEY"),
    ("typesafe", "TYPESAFE_API_KEY"),
]

#: Vendors whose model ids are only examples: everything else (any server that
#: speaks /v1/chat/completions: your own DeepSeek, Qwen, vLLM, Ollama, a proxy...)
#: works through openai-compatible with a URL, a model id and (maybe) a key.
VENDOR_CHOICES = [
    "openai-compatible", "openrouter", "openai", "anthropic", "gemini",
    "deepseek", "dashscope", "moonshot", "zhipu", "siliconflow",
    "ollama", "lmstudio", "vllm", "fake",
]

DEFAULTS: dict = {
    "provider": "openrouter:google/gemini-3.1-flash-lite",
    "decider": "openai:gpt-6-luna",
    "stt": "windows:zh-CN",  # offline Windows speech, no key needed
    "voice": False,  # push-to-talk: hold Ctrl+Alt+Space to speak
    "base_url": "",  # empty: the vendor's default address (or localhost for openai-compatible)
    "mode": "dry",  # dry | background | drive | guide
    "private": False,  # capture and act only in the target window
    "target_hwnd": 0,
    "target_title": "",
    "live_provider": "gemini-live:gemini-4-live",  # Gemini Live / OpenAI Realtime spec
    "overlay": True,  # companion cursor and Guide ink on screen
}


def app_dir() -> Path:
    """%APPDATA%\\Freefall, created on first use."""
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    path = Path(base) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def settings_path() -> Path:
    return app_dir() / "settings.json"


def keys_path() -> Path:
    return app_dir() / "keys.dpapi.json"


# ------------------------------------------------------------------ settings
def load_settings() -> dict:
    data = dict(DEFAULTS)
    try:
        raw = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return data
    if isinstance(raw, dict):
        for key, default in DEFAULTS.items():
            if key not in raw:
                continue
            value = raw[key]
            if type(default) is bool:
                if type(value) is bool:
                    data[key] = value
            elif isinstance(default, int):
                if isinstance(value, int) and not isinstance(value, bool):
                    data[key] = value
            elif isinstance(value, type(default)):
                data[key] = value
    return data


def save_settings(data: dict) -> None:
    clean = {k: data.get(k, DEFAULTS[k]) for k in DEFAULTS}
    path = settings_path()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(clean, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# --------------------------------------------------------------- DPAPI keys
class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob_in(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


_KERNEL32 = None
if sys.platform == "win32":
    _KERNEL32 = ctypes.WinDLL("kernel32")
    _KERNEL32.LocalFree.argtypes = [ctypes.c_void_p]
    _KERNEL32.LocalFree.restype = ctypes.c_void_p


def _blob_out(blob: _DataBlob) -> bytes:
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        _KERNEL32.LocalFree(ctypes.cast(blob.pbData, ctypes.c_void_p))


def _crypt(data: bytes, protect: bool) -> bytes:
    """CryptProtectData / CryptUnprotectData on this user's account."""
    if sys.platform != "win32":
        raise RuntimeError("DPAPI is only available on Windows")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_wchar_p if protect else ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    fn.restype = wintypes.BOOL
    src, _keep = _blob_in(data)
    dst = _DataBlob()
    descr = "Freefall API key" if protect else None
    ok = fn(ctypes.byref(src), descr, None, None, None, 0x1, ctypes.byref(dst))
    if not ok:
        raise OSError(ctypes.get_last_error(), "DPAPI call failed")
    return _blob_out(dst)


def load_keys() -> dict[str, str]:
    """Vendor -> plaintext key, decrypted in memory only."""
    try:
        raw = json.loads(keys_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, str] = {}
    if not isinstance(raw, dict):
        return out
    for vendor, blob in raw.items():
        if not isinstance(vendor, str) or not isinstance(blob, str):
            continue
        try:
            out[vendor] = _crypt(base64.b64decode(blob), protect=False).decode("utf-8")
        except Exception:
            continue
    return out


def save_keys(keys: dict[str, str]) -> None:
    """Encrypt and store every non-empty key; absent vendors are removed."""
    stored: dict[str, str] = {}
    for vendor, value in keys.items():
        if not value:
            continue
        stored[vendor] = base64.b64encode(_crypt(value.encode("utf-8"), protect=True)).decode("ascii")
    path = keys_path()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(stored, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def key_env_name(vendor: str) -> str | None:
    for name, env in KEY_VENDORS:
        if name == vendor:
            return env
    return None
