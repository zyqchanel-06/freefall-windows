"""Freefall for Windows: the desktop panel (tkinter + tray icon).

A small always-on-top panel that drives the Freefall brain in-process:

- type a request, pick Dry-run / 后台 / 驱动 / Guide, press Go;
- Private: choose one app window and only capture and act inside it;
- 按住 Ctrl+Alt+空格 speaks (push-to-talk) when the voice box is ticked;
- 启动实时语音 runs a Gemini Live / OpenAI Realtime session;
- Guide (and the optional companion cursor) draws on a click-through overlay;
- Stop cancels the task cleanly (releasing held keys and stopping capture);
- closing the window keeps Freefall in the system tray.

Keys pasted in Settings are DPAPI-encrypted (settings.py) and apply to this
app's tasks only.
"""
from __future__ import annotations

import asyncio
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

from .hotkey import GlobalHotkey
from .overlay import Overlay
from .ptt import PushToTalkRecorder
from .runner import Request, Runner
from .settings import (
    KEY_VENDORS,
    key_env_name,
    load_keys,
    load_settings,
    save_keys,
    save_settings,
)

BG = "#14161c"
PANEL = "#1b1f2a"
FIELD = "#232838"
FG = "#e8ebf3"
MUTED = "#8b93a7"
ACCENT = "#4c8dff"
DANGER = "#e5484d"
OK = "#3fb950"
GUIDE = "#8b6cff"

FONT = ("Segoe UI", 10)
FONT_B = ("Segoe UI", 10, "bold")
FONT_H = ("Segoe UI", 17, "bold")
FONT_MONO = ("Consolas", 9)

MODES = ("dry", "background", "drive", "guide")
MODE_LABEL = {"dry": "Dry-run", "background": "后台", "drive": "驱动", "guide": "Guide"}


def asset_path(name: str) -> Path | None:
    """assets/ next to the package, or inside a PyInstaller bundle."""
    here = Path(__file__).resolve().parent.parent / "assets" / name
    if here.exists():
        return here
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        for candidate in (Path(bundle) / "assets" / name, Path(bundle) / name):
            if candidate.exists():
                return candidate
    return None


class _OverlayGate:
    """Thread-safe sink: the panel setting decides whether marks reach the overlay."""

    def __init__(self, app: "FreefallApp") -> None:
        self.app = app

    def enqueue(self, cmd: dict) -> None:
        overlay = self.app.overlay
        if overlay is not None and getattr(overlay, "available", False) and self.app.settings.get("overlay", True):
            overlay.enqueue(cmd)


class FreefallApp:
    """The panel window, the tray icon and the task runner."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.settings = load_settings()
        self._apply_saved_keys()
        self.lines: "queue.Queue[str]" = queue.Queue()
        self.done: "queue.Queue[int]" = queue.Queue()
        self._voice_results: "queue.Queue[tuple[str | None, str | None]]" = queue.Queue()
        self._confirm_requests: "queue.Queue[tuple[object, object, threading.Event, dict]]" = queue.Queue()
        self._confirm_lock = threading.Lock()
        self._confirm_pending: set[threading.Event] = set()
        self._confirm_closing = False
        self._suppress_save = False
        self.hotkey = GlobalHotkey().start()
        self.overlay = Overlay(root)
        self._overlay_gate = _OverlayGate(self)
        self.runner = Runner(self.lines.put, self.done.put, confirm=self._confirm, overlay=self._overlay_gate)
        self.tray = None
        self.mode = tk.StringVar(value=self._mode_value(self.settings.get("mode")))
        self.voice = tk.BooleanVar(value=bool(self.settings.get("voice")))
        self.private = tk.BooleanVar(value=bool(self.settings.get("private")))
        self.target_hwnd = int(self.settings.get("target_hwnd") or 0)
        self.target_title = str(self.settings.get("target_title") or "")
        self.target_label = tk.StringVar(value=self._target_text())
        self.status = tk.StringVar(value="空闲")
        self.live_btn_text = tk.StringVar(value="启动实时语音")
        self._ptt = PushToTalkRecorder()
        self._ptt_recording = False
        self._ptt_stt = None
        self._ptt_spec = ""
        self._ptt_cfg = None
        self._live_ui = False
        self._build()
        self.mode.trace_add("write", self._on_mode_changed)
        self.private.trace_add("write", lambda *_a: self._save_run_settings())
        self._start_tray()
        self.root.after(80, self._pump)
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        if not self.overlay.available:
            self._log_line(f"屏幕标注 overlay 不可用：{self.overlay.error}")
        if self.hotkey.error:
            self._log_line(f"全局热键不可用：{self.hotkey.error}")

    # ------------------------------------------------------------------ keys
    def _apply_saved_keys(self) -> None:
        for vendor, key in load_keys().items():
            env = key_env_name(vendor)
            if env and key:
                os.environ[env] = key

    def _has_key(self, spec: str) -> bool:
        from freefall.cli import _key_vendor
        from freefall.config import Config

        cfg = Config()
        spec = spec or cfg.provider  # empty = the configuration default
        if not spec:
            return True
        vendor = _key_vendor(spec)
        if vendor is None:
            return True
        if cfg.api_key(vendor):
            return True
        env = key_env_name(vendor)
        return bool(env and os.environ.get(env))

    def _missing_hint(self, spec: str) -> str:
        from freefall.cli import _key_vendor

        vendor = _key_vendor(spec) or spec
        env = key_env_name(vendor) or f"{vendor.upper()}_API_KEY"
        return f"缺少 {env}。点右上角 ⚙ 粘贴密钥，或先点 Demo 试试。"

    # ------------------------------------------------------------------- UI
    def _mode_value(self, value) -> str:
        name = str(value or "dry").strip().lower()
        if name in ("dry", "dry-run"):
            return "dry"
        if name in ("background", "bg"):
            return "background"
        if name in ("drive", "live"):
            return "drive"
        if name == "guide":
            return "guide"
        return "dry"

    def _target_text(self) -> str:
        if not self.target_hwnd:
            return "未选择"
        title = self.target_title.strip() or "窗口"
        if len(title) > 28:
            title = title[:27] + "…"
        return f"{title} (hwnd {self.target_hwnd})"

    def _build(self) -> None:
        root = self.root
        root.title("Freefall")
        root.configure(bg=BG)
        root.geometry(self._start_geometry())
        root.minsize(450, 600)
        icon = asset_path("freefall.ico")
        if icon:
            try:
                root.iconbitmap(str(icon))
            except tk.TclError:
                pass

        wrap = tk.Frame(root, bg=BG, padx=14, pady=12)
        wrap.pack(fill="both", expand=True)

        head = tk.Frame(wrap, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text="Freefall", fg=FG, bg=BG, font=FONT_H).pack(side="left")
        tk.Label(head, text="  Talk, it clicks.", fg=MUTED, bg=BG, font=FONT).pack(side="left", pady=(6, 0))
        gear = tk.Button(
            head, text="⚙", command=self.open_settings, fg=FG, bg=PANEL, activebackground=FIELD,
            activeforeground=FG, relief="flat", font=("Segoe UI", 12), bd=0, padx=8, pady=2, cursor="hand2",
        )
        gear.pack(side="right")
        hide = tk.Button(
            head, text="—", command=self.hide, fg=FG, bg=PANEL, activebackground=FIELD,
            activeforeground=FG, relief="flat", font=("Segoe UI", 12), bd=0, padx=8, pady=2, cursor="hand2",
        )
        hide.pack(side="right", padx=(0, 4))

        modes = tk.Frame(wrap, bg=BG)
        modes.pack(fill="x", pady=(12, 6))
        defs = (
            ("dry", "Dry-run · 只看不动", ACCENT),
            ("background", "后台 · 指针不动", OK),
            ("drive", "驱动 · 真鼠标键盘", DANGER),
            ("guide", "Guide · 指给你看", GUIDE),
        )
        for i, (value, label, color) in enumerate(defs):
            rb = tk.Radiobutton(
                modes, text=label, value=value, variable=self.mode, indicatoron=False,
                fg=FG, bg=PANEL, selectcolor=color, activebackground=FIELD, activeforeground=FG,
                relief="flat", bd=0, font=FONT, padx=8, pady=6, cursor="hand2",
            )
            rb.grid(row=i // 2, column=i % 2, sticky="ew", padx=(0, 4 if i % 2 == 0 else 0), pady=(0, 4))
        modes.columnconfigure(0, weight=1)
        modes.columnconfigure(1, weight=1)

        priv = tk.Frame(wrap, bg=BG)
        priv.pack(fill="x", pady=(0, 8))
        tk.Checkbutton(
            priv, text="Private · 只操作一个应用", variable=self.private, fg=MUTED, bg=BG,
            activebackground=BG, activeforeground=FG, selectcolor=FIELD, font=FONT, cursor="hand2",
        ).pack(side="left")
        tk.Button(
            priv, text="选择应用…", command=self.pick_window, fg=FG, bg=PANEL, activebackground=FIELD,
            activeforeground=FG, relief="flat", font=FONT, padx=8, pady=2, cursor="hand2", bd=0,
        ).pack(side="left", padx=(8, 6))
        tk.Label(priv, textvariable=self.target_label, fg=MUTED, bg=BG, font=FONT).pack(
            side="left", fill="x", expand=True, anchor="w")

        ask_row = tk.Frame(wrap, bg=BG)
        ask_row.pack(fill="x")
        self.ask = tk.Entry(
            ask_row, fg=FG, bg=FIELD, insertbackground=FG, relief="flat", font=FONT,
            highlightthickness=1, highlightbackground=FIELD, highlightcolor=ACCENT,
        )
        self.ask.pack(side="left", fill="x", expand=True, ipady=7, padx=(0, 6))
        self.ask.insert(0, "")
        self.ask.bind("<Return>", lambda _e: self.go())
        self.go_btn = tk.Button(
            ask_row, text="Go", command=self.go, fg="#0b1220", bg=ACCENT, activebackground="#6ea3ff",
            relief="flat", font=FONT_B, padx=18, pady=7, cursor="hand2", bd=0,
        )
        self.go_btn.pack(side="left")

        opts = tk.Frame(wrap, bg=BG)
        opts.pack(fill="x", pady=(8, 4))
        tk.Checkbutton(
            opts, text="按住 Ctrl+Alt+空格 说话", variable=self.voice, fg=MUTED, bg=BG,
            activebackground=BG, activeforeground=FG, selectcolor=FIELD, font=FONT, cursor="hand2",
            command=self._save_voice,
        ).pack(side="left")
        tk.Button(
            opts, text="Demo", command=self.run_demo, fg=MUTED, bg=BG, activebackground=FIELD,
            activeforeground=FG, relief="flat", font=FONT, cursor="hand2", bd=0,
        ).pack(side="left", padx=8)
        tk.Label(opts, textvariable=self.status, fg=MUTED, bg=BG, font=FONT).pack(side="right")

        live_row = tk.Frame(wrap, bg=BG)
        live_row.pack(fill="x", pady=(0, 6))
        self.live_btn = tk.Button(
            live_row, textvariable=self.live_btn_text, command=self.toggle_live, fg=FG, bg=PANEL,
            activebackground=FIELD, activeforeground=FG, relief="flat", font=FONT, padx=10, pady=4,
            cursor="hand2", bd=0,
        )
        self.live_btn.pack(side="left")
        tk.Label(live_row, text="Gemini Live / OpenAI Realtime，模型在设置里", fg=MUTED, bg=BG,
                 font=FONT).pack(side="left", padx=8)

        log_wrap = tk.Frame(wrap, bg=PANEL, padx=2, pady=2)
        log_wrap.pack(fill="both", expand=True, pady=(4, 8))
        self.log = tk.Text(
            log_wrap, fg=FG, bg=PANEL, insertbackground=FG, font=FONT_MONO, relief="flat",
            wrap="word", bd=0, padx=8, pady=8, state="disabled",
        )
        self.log.pack(side="left", fill="both", expand=True)
        scroll = tk.Scrollbar(log_wrap, command=self.log.yview, width=10)
        scroll.pack(side="right", fill="y")
        self.log.configure(yscrollcommand=scroll.set)
        self._log_line("Freefall for Windows 已就绪。输入请求后按 Go；按住 Ctrl+Alt+空格 说话（需勾选）。")
        self._log_line("模式：Dry-run 只计划；后台用 UI Automation，指针不动；驱动是真鼠标键盘；Guide 只标注。")
        self._log_line("Private 只抓取并操作所选应用；屏幕标注可随时在设置里关闭。")

        bottom = tk.Frame(wrap, bg=BG)
        bottom.pack(fill="x")
        self.stop_btn = tk.Button(
            bottom, text="停止", command=self.stop, fg=FG, bg=PANEL, activebackground=FIELD,
            activeforeground=FG, relief="flat", font=FONT, padx=12, pady=5, cursor="hand2", bd=0,
        )
        self.stop_btn.pack(side="left")
        tk.Button(
            bottom, text="清空日志", command=self.clear_log, fg=MUTED, bg=BG, activebackground=FIELD,
            activeforeground=FG, relief="flat", font=FONT, cursor="hand2", bd=0,
        ).pack(side="left", padx=8)
        self.stop_btn.configure(state="disabled")

        self.ask.focus_set()

    def _start_geometry(self) -> str:
        w, h = 500, 720
        try:
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            return f"{w}x{h}+{max(0, sw - w - 40)}+{max(0, sh - h - 90)}"
        except Exception:
            return f"{w}x{h}"

    def _save_voice(self) -> None:
        self.settings["voice"] = bool(self.voice.get())
        save_settings(self.settings)

    def _on_mode_changed(self, *_args) -> None:
        if not self._suppress_save:
            self._save_run_settings()

    def _save_run_settings(self) -> None:
        self.settings["mode"] = self.mode.get()
        self.settings["private"] = bool(self.private.get())
        self.settings["target_hwnd"] = int(self.target_hwnd or 0)
        self.settings["target_title"] = self.target_title
        save_settings(self.settings)

    # ---------------------------------------------------------------- logging
    def _log_line(self, line: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def clear_log(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    # ------------------------------------------------------------------ tray
    def _start_tray(self) -> None:
        try:
            import pystray
            from PIL import Image
        except Exception:
            return
        image_path = asset_path("freefall-tray.png")
        if image_path is None:
            return
        image = Image.open(image_path)
        menu = pystray.Menu(
            pystray.MenuItem("显示面板", lambda *_a: self.root.after(0, self.show), default=True),
            pystray.MenuItem("停止任务", lambda *_a: self.root.after(0, self.stop)),
            pystray.MenuItem("退出", lambda *_a: self.root.after(0, self.quit)),
        )
        self.tray = pystray.Icon("freefall", image, "Freefall", menu)
        try:
            self.tray.run_detached()
        except Exception:
            self.tray = None

    # -------------------------------------------------------------- actions
    def show(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.ask.focus_set()

    def hide(self) -> None:
        if self.tray is None:
            self.root.iconify()  # no tray icon to restore from: keep a taskbar entry
        else:
            self.root.withdraw()

    def quit(self) -> None:
        self._cancel_confirmations(closing=True)
        if self._ptt_recording:
            self._ptt_recording = False
            try:
                self._ptt.stop()
            except Exception:
                pass
        try:
            self.runner.stop()
            self.runner.wait(3.0)
        finally:
            stt, self._ptt_stt = self._ptt_stt, None
            if stt is not None and hasattr(stt, "close"):
                try:
                    stt.close()
                except Exception:
                    pass
            try:
                self.hotkey.stop()
            finally:
                try:
                    self.overlay.destroy()
                except Exception:
                    pass
                if self.tray is not None:
                    try:
                        self.tray.stop()
                    except Exception:
                        pass
                self.root.destroy()

    def stop(self) -> None:
        if self.runner.running:
            self.runner.stop()
            self._cancel_confirmations()
            self.status.set("正在停止…")

    def run_demo(self) -> None:
        if self.runner.running:
            messagebox.showinfo("Freefall", "已有任务在运行，先点停止。", parent=self.root)
            return
        self._suppress_save = True
        try:
            self.mode.set("dry")
        finally:
            self._suppress_save = False
        self._start(Request(text="show me a dry run", provider="fake:demo", decider="local", mode="dry"))

    def go(self) -> None:
        if self.runner.running:
            if self.runner.is_live:
                messagebox.showinfo("Freefall", "实时语音运行中：先停止，或直接对着麦克风说话。", parent=self.root)
            else:
                messagebox.showinfo("Freefall", "已有任务在运行，先点停止。", parent=self.root)
            return
        text = self.ask.get().strip()
        if not text:
            if self.voice.get():
                self._log_line("按住 Ctrl+Alt+空格 说话，松开后会自动发送。")
            else:
                self._log_line("请输入请求，或勾选语音后按住 Ctrl+Alt+空格 说话。")
            return
        mode = self.mode.get()
        private = bool(self.private.get())
        target = int(self.target_hwnd or 0)
        if private and not target:
            messagebox.showwarning("Private", "Private 模式请先点「选择应用…」选一个窗口。", parent=self.root)
            return
        if mode == "background" and not target:
            messagebox.showwarning("后台模式", "后台模式请先点「选择应用…」选一个目标窗口。", parent=self.root)
            return
        provider = self.settings.get("provider", "")
        decider = self.settings.get("decider", "")
        if not self._has_key(provider):
            from freefall import instant as freefall_instant

            if freefall_instant.match(text) is None:
                messagebox.showwarning("Freefall", self._missing_hint(provider), parent=self.root)
                return
        if mode in ("background", "drive"):
            vendor = (provider or "").partition(":")[0].strip().lower()
            if vendor == "fake":
                messagebox.showwarning("Freefall", "Demo 脚本模型只能在 Dry-run / Guide 使用；请换成真实模型。", parent=self.root)
                return
            where = f"目标窗口：{self.target_title}" if target else "目标：开始时当前前台应用（后台模式）"
            if not messagebox.askyesno(
                "确认操作",
                f"模式：{MODE_LABEL.get(mode, mode)}" + ("，Private" if private else "") + "\n"
                + where + "\n\n这会真实操作你的电脑：按两次 Esc 或点停止可中断。\n继续？",
                parent=self.root,
            ):
                return
        self._save_run_settings()
        self._start(Request(
            text=text, provider=provider, decider=decider, mode=mode, private=private,
            target_hwnd=target, stt=self.settings.get("stt", ""),
            base_url=self.settings.get("base_url", ""),
        ))

    def toggle_live(self) -> None:
        if self.runner.running:
            if self.runner.is_live:
                self.runner.stop()
                self.status.set("正在停止实时语音…")
            else:
                messagebox.showinfo("Freefall", "任务运行中，先点停止再启动实时语音。", parent=self.root)
            return
        mode = self.mode.get()
        if mode not in ("background", "drive"):
            messagebox.showwarning("实时语音", "实时语音需要会执行动作的模式：请切到「后台」或「驱动」。", parent=self.root)
            return
        private = bool(self.private.get())
        target = int(self.target_hwnd or 0)
        if private and not target:
            messagebox.showwarning("实时语音", "Private 模式请先选择目标窗口。", parent=self.root)
            return
        if mode == "background" and not target:
            messagebox.showwarning("实时语音", "后台模式的实时语音请先点「选择应用…」选目标窗口。", parent=self.root)
            return
        live_spec = self.settings.get("live_provider") or "gemini-live:gemini-4-live"
        if not self._has_key(live_spec):
            messagebox.showwarning(
                "实时语音", f"缺少实时语音模型的 key：{live_spec}\n点右上角 ⚙ 填写，或更换 live 模型。",
                parent=self.root,
            )
            return
        provider = self.settings.get("provider", "")
        if not messagebox.askyesno(
            "实时语音",
            f"将启动持续语音会话（{live_spec}）。\n会持续使用麦克风并可能按当前模式操作电脑；"
            "模型语音从扬声器播放（建议戴耳机避免回声）。\n\n继续？",
            parent=self.root,
        ):
            return
        self._save_run_settings()
        req = Request(
            text=None, provider=provider, decider=self.settings.get("decider", ""), mode=mode,
            private=private, target_hwnd=target, stt=self.settings.get("stt", ""),
            base_url=self.settings.get("base_url", ""), live_provider=live_spec,
        )
        if not self.runner.start_live(req):
            return
        self._live_ui = True
        self.live_btn_text.set("停止实时语音")
        self.go_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.status.set("实时语音中…")
        self._log_line(f"—— 启动实时语音（{live_spec}，{MODE_LABEL.get(mode, mode)}）——")

    def _start(self, req: Request) -> None:
        if not self.runner.start(req):
            return
        self.ask.delete(0, "end")
        self.status.set("运行中…")
        self.go_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        target = f"，目标：{self.target_title[:30]}" if req.target_hwnd else ""
        self._log_line(
            f"—— 开始（{MODE_LABEL.get(req.mode, req.mode)}"
            + ("，Private" if req.private else "") + target
            + f"，{req.provider or '默认模型'}）——"
        )

    # -------------------------------------------------------------- hotkey/PTT
    def _pump_hotkey(self) -> None:
        try:
            while True:
                ev = self.hotkey.events.get_nowait()
                if self.runner.is_live:
                    continue
                if self.voice.get():
                    if ev == "down":
                        self._ptt_down()
                    elif ev == "up":
                        self._ptt_up()
                elif ev == "down":
                    if self.root.state() == "withdrawn":
                        self.show()
                    else:
                        self.hide()
        except queue.Empty:
            pass

    def _ptt_down(self) -> None:
        if self._ptt_recording:
            return
        if self.runner.running and not self.runner.is_live:
            self.status.set("任务运行中")
            return
        try:
            self._ptt.start()
        except Exception as exc:
            self._log_line(f"语音输入不可用：{exc}")
            self.status.set("麦克风不可用")
            return
        self._ptt_recording = True
        self.status.set("正在听…松开结束")
        if self.root.state() == "withdrawn":
            self.show()

    def _ptt_up(self) -> None:
        if not self._ptt_recording:
            return
        self._ptt_recording = False
        try:
            pcm, rate = self._ptt.stop()
        except Exception as exc:
            self._log_line(f"录音结束失败：{exc}")
            self.status.set("录音失败")
            return
        if not pcm:
            self.status.set("未录到声音")
            return
        spec = self.settings.get("stt") or "windows:zh-CN"
        if self._ptt_stt is None or self._ptt_spec != spec:
            try:
                from freefall.audio.stt import make_stt
                from freefall.config import load_config

                cfg = load_config(None, {"stt": spec})
                self._ptt_stt = make_stt(spec, cfg)
                self._ptt_spec = spec
                self._ptt_cfg = cfg
            except Exception as exc:
                self._log_line(f"语音识别不可用：{exc}")
                self.status.set("语音识别不可用")
                return
        self.status.set("识别中…")
        stt = self._ptt_stt
        threading.Thread(target=self._transcribe_worker, args=(stt, pcm, rate), daemon=True,
                         name="freefall-ptt").start()

    def _transcribe_worker(self, stt, pcm: bytes, rate: int) -> None:
        async def work() -> str:
            try:
                return await stt.transcribe(pcm, rate)
            finally:
                try:
                    from freefall.providers._http import aclose_all

                    await aclose_all()
                except Exception:
                    pass

        try:
            text = asyncio.run(work())
            self._voice_results.put((text, None))
        except Exception as exc:
            self._voice_results.put((None, f"{type(exc).__name__}: {exc}"))

    def pick_window(self) -> None:
        try:
            from freefall.win.windows import list_windows

            wins = list_windows()
        except Exception as exc:
            messagebox.showerror("Freefall", f"无法列出窗口：{exc}", parent=self.root)
            return
        win = tk.Toplevel(self.root)
        win.title("选择目标应用")
        win.configure(bg=BG)
        win.geometry("560x430")
        win.transient(self.root)
        win.grab_set()

        hint = tk.Label(win, text="选择 Freefall 只抓取并操作的应用窗口：", fg=MUTED, bg=BG, font=FONT)
        hint.pack(anchor="w", padx=12, pady=(10, 4))
        box = tk.Frame(win, bg=BG)
        box.pack(fill="both", expand=True, padx=12)
        lb = tk.Listbox(box, fg=FG, bg=PANEL, selectbackground=ACCENT, selectforeground=FG,
                        font=FONT_MONO, highlightthickness=0, bd=0, activestyle="none")
        sb = tk.Scrollbar(box, command=lb.yview, width=10)
        lb.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        lb.pack(side="left", fill="both", expand=True)
        current = {"wins": wins}

        def refresh() -> None:
            from freefall.win.windows import list_windows

            try:
                current["wins"] = list_windows()
            except Exception:
                pass
            lb.delete(0, "end")
            for w in current["wins"]:
                title = (w.title or "(无标题)")[:70]
                lb.insert("end", f"{w.exe or '?':<18} {title}  [hwnd {w.hwnd}]")

        def choose(_event=None) -> None:
            sel = lb.curselection()
            if not sel:
                return
            w = current["wins"][sel[0]]
            self.target_hwnd = int(w.hwnd)
            self.target_title = w.title or w.exe or ""
            self.target_label.set(self._target_text())
            self._save_run_settings()
            win.destroy()

        bar = tk.Frame(win, bg=BG)
        bar.pack(fill="x", padx=12, pady=10)
        tk.Button(bar, text="刷新", command=refresh, fg=FG, bg=PANEL, activebackground=FIELD,
                  activeforeground=FG, relief="flat", font=FONT, padx=12, pady=4, cursor="hand2",
                  bd=0).pack(side="left")
        tk.Button(bar, text="取消", command=win.destroy, fg=MUTED, bg=BG, activebackground=FIELD,
                  activeforeground=FG, relief="flat", font=FONT, padx=12, pady=4, cursor="hand2",
                  bd=0).pack(side="right")
        tk.Button(bar, text="选择", command=choose, fg="#0b1220", bg=ACCENT, activebackground="#6ea3ff",
                  relief="flat", font=FONT_B, padx=14, pady=4, cursor="hand2", bd=0).pack(side="right", padx=8)
        lb.bind("<Double-Button-1>", choose)
        refresh()

    # ------------------------------------------------------------ pump loop
    def _pump(self) -> None:
        try:
            try:
                while True:
                    self._log_line(self.lines.get_nowait())
            except queue.Empty:
                pass
            try:
                while True:
                    code = self.done.get_nowait()
                    was_live = self._live_ui
                    self._live_ui = False
                    if was_live:
                        self.status.set("实时语音结束" if code == 0 else f"实时语音结束（{code}）")
                        self._log_line("实时语音已结束。")
                    else:
                        self.status.set("完成" if code == 0 else f"结束（{code}）")
                    self.go_btn.configure(state="normal")
                    self.stop_btn.configure(state="disabled")
                    self.live_btn_text.set("启动实时语音")
            except queue.Empty:
                pass
            self._pump_hotkey()
            try:
                while True:
                    text, err = self._voice_results.get_nowait()
                    if err:
                        self.status.set("识别失败")
                        self._log_line(f"语音识别失败：{err}")
                    elif text:
                        self.status.set("识别完成")
                        if self.ask.get().strip():
                            self._log_line(f"语音识别：{text}（输入框已有内容，未自动发送）")
                        else:
                            self.ask.delete(0, "end")
                            self.ask.insert(0, text)
                            self.go()
            except queue.Empty:
                pass
            self._pump_confirm()
            if self.overlay is not None and getattr(self.overlay, "available", False):
                try:
                    self.overlay.drain()
                except Exception:
                    pass
        except Exception as exc:
            try:
                self._log_line(f"面板循环错误：{type(exc).__name__}: {exc}")
            except Exception:
                pass
        finally:
            try:
                self.root.after(80, self._pump)
            except Exception:
                pass

    # ------------------------------------------------------------ confirm
    def _cancel_confirmations(self, *, closing=False) -> None:
        with self._confirm_lock:
            self._confirm_closing |= closing
            for event in self._confirm_pending:
                event.set()
            self._confirm_pending.clear()

    def _confirm(self, cmd, verdict) -> bool:
        """Called from a worker thread: hand the request to the UI thread and wait."""
        event = threading.Event()
        box: dict[str, bool] = {}
        with self._confirm_lock:
            if self._confirm_closing or self.runner.stop_requested:
                return False
            self._confirm_pending.add(event)
            self._confirm_requests.put((cmd, verdict, event, box))
        event.wait(60)
        with self._confirm_lock:
            pending = event in self._confirm_pending
            self._confirm_pending.discard(event)
            return pending and bool(box.get("ok", False))

    def _pump_confirm(self) -> None:
        """UI thread: show one pending safety dialog (queued by _confirm)."""
        try:
            cmd, verdict, event, box = self._confirm_requests.get_nowait()
        except queue.Empty:
            return
        with self._confirm_lock:
            if event not in self._confirm_pending:
                return
        try:
            from freefall.commands import describe_command

            what = describe_command(cmd)
        except Exception:
            what = str(cmd)
        try:
            if self.root.state() == "withdrawn":
                self.show()
            box["ok"] = messagebox.askyesno(
                "Freefall 需要确认", f"{what}\n\n原因：{verdict.reason}\n\n执行吗？", parent=self.root
            )
        except Exception:
            box["ok"] = False
        finally:
            event.set()

    # ------------------------------------------------------------- settings
    def open_settings(self) -> None:
        from freefall.config import check_base_url, split_spec
        from .settings import VENDOR_CHOICES

        win = tk.Toplevel(self.root)
        win.title("Freefall 设置")
        win.configure(bg=BG)
        win.geometry("470x690")
        win.transient(self.root)
        win.grab_set()
        outer = tk.Frame(win, bg=BG)
        outer.pack(fill="both", expand=True)
        canvas = tk.Canvas(outer, bg=BG, highlightthickness=0)
        bar_scroll = tk.Scrollbar(outer, command=canvas.yview, width=10)
        canvas.configure(yscrollcommand=bar_scroll.set)
        bar_scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        frame = tk.Frame(canvas, bg=BG, padx=16, pady=12)
        window_id = canvas.create_window((0, 0), window=frame, anchor="nw")
        frame.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window_id, width=e.width))
        canvas.bind("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

        def label(text: str) -> None:
            tk.Label(frame, text=text, fg=MUTED, bg=BG, font=FONT, anchor="w").pack(fill="x", pady=(8, 2))

        def entry(value: str, show: str = "") -> tk.Entry:
            e = tk.Entry(frame, fg=FG, bg=FIELD, insertbackground=FG, relief="flat", font=FONT, show=show)
            e.insert(0, value)
            e.pack(fill="x", ipady=5)
            return e

        vendor0, model0 = split_spec(self.settings.get("provider", ""))
        label("规划模型 · 服务商（自定义接口选 openai-compatible）")
        row = tk.Frame(frame, bg=BG)
        row.pack(fill="x")
        vendor = tk.Entry(row, fg=FG, bg=FIELD, insertbackground=FG, relief="flat", font=FONT)
        vendor.insert(0, vendor0)
        vendor.pack(side="left", fill="x", expand=True, ipady=5)
        choices = tk.Menubutton(row, text="▾", fg=FG, bg=FIELD, activebackground=FIELD, relief="flat",
                                font=FONT, padx=8, cursor="hand2")
        menu = tk.Menu(choices, tearoff=0)
        for name in VENDOR_CHOICES:
            menu.add_command(label=name, command=lambda n=name: (vendor.delete(0, "end"), vendor.insert(0, n)))
        choices.configure(menu=menu)
        choices.pack(side="left", padx=(4, 0))
        label("规划模型 · 模型 id")
        model = entry(model0)
        label("接口地址 Base URL（留空用服务商默认；自定义/中转/本地必填）")
        base_url = entry(self.settings.get("base_url", ""))
        label("判定模型（local / openai:… / structured:…；没 key 自动用 local）")
        decider = entry(self.settings.get("decider", ""))
        label("语音转写 stt（windows:zh-CN 离线，或 openai:…）")
        stt = entry(self.settings.get("stt", ""))
        label("实时语音 live provider（gemini-live:gemini-4-live / openai-realtime:gpt-realtime-2.1）")
        live_provider = entry(self.settings.get("live_provider", ""))
        overlay_var = tk.BooleanVar(value=bool(self.settings.get("overlay", True)))
        tk.Checkbutton(
            frame, text="显示屏幕伴随光标和 Guide 标注", variable=overlay_var, fg=FG, bg=BG,
            activebackground=BG, activeforeground=FG, selectcolor=FIELD, font=FONT, anchor="w",
        ).pack(fill="x", pady=(10, 0))
        tk.Label(frame, text="API Keys（留空保持不变；DPAPI 加密存本机）",
                 fg=MUTED, bg=BG, font=FONT, anchor="w").pack(fill="x", pady=(14, 2))
        saved = load_keys()
        entries: dict[str, tk.Entry] = {}
        for vendor_name, env_name in KEY_VENDORS:
            present = "已保存" if vendor_name in saved else ("环境变量已设置" if os.environ.get(env_name) else "未设置")
            tk.Label(frame, text=f"{vendor_name} · {env_name} · {present}", fg=MUTED, bg=BG,
                     font=FONT, anchor="w").pack(fill="x", pady=(6, 1))
            entries[vendor_name] = entry("", show="•")

        def save() -> None:
            url = base_url.get().strip()
            name = vendor.get().strip()
            try:
                if url and name:
                    check_base_url(name, url)
            except ValueError as exc:
                messagebox.showerror("Freefall 设置", str(exc), parent=win)
                return
            model_id = model.get().strip()
            self.settings["provider"] = f"{name}:{model_id}" if name and model_id else (name or model_id)
            self.settings["base_url"] = url
            self.settings["decider"] = decider.get().strip() or self.settings.get("decider", "")
            self.settings["stt"] = stt.get().strip() or self.settings.get("stt", "")
            self.settings["live_provider"] = live_provider.get().strip() or self.settings.get("live_provider", "")
            self.settings["overlay"] = bool(overlay_var.get())
            save_settings(self.settings)
            if not overlay_var.get() and self.overlay is not None and getattr(self.overlay, "available", False):
                try:
                    self.overlay.enqueue({"kind": "clear"})
                except Exception:
                    pass
            keys = load_keys()
            changed = False
            for vendor_name, e in entries.items():
                value = e.get().strip()
                if value:
                    keys[vendor_name] = value
                    changed = True
            if changed:
                save_keys(keys)
                self._apply_saved_keys()
            win.destroy()
            self._log_line("设置已保存。")

        bar = tk.Frame(frame, bg=BG)
        bar.pack(fill="x", pady=(16, 0))
        tk.Button(bar, text="保存", command=save, fg="#0b1220", bg=ACCENT, activebackground="#6ea3ff",
                  relief="flat", font=FONT_B, padx=18, pady=6, cursor="hand2", bd=0).pack(side="right")

        def clear_keys() -> None:
            save_keys({})
            for vendor_name in entries:
                os.environ.pop(key_env_name(vendor_name) or "", None)
            self._log_line("已清除保存的 API keys（环境变量里的不受影响）。")
            win.destroy()

        tk.Button(bar, text="清除已保存 Key", command=clear_keys, fg=MUTED, bg=BG, activebackground=FIELD,
                  activeforeground=FG, relief="flat", font=FONT, cursor="hand2", bd=0).pack(side="left")


def main() -> int:
    from .diagnostics import install, log

    install()
    if sys.platform != "win32":
        print("Freefall for Windows runs on Windows only.", file=sys.stderr)
        return 2
    try:
        from freefall._win32 import ensure_dpi_aware

        ensure_dpi_aware()
        root = tk.Tk()
        app = FreefallApp(root)
        if "--demo" in sys.argv[1:]:
            root.after(400, app.run_demo)
        root.mainloop()
    except BaseException:
        import traceback

        log(traceback.format_exc())
        raise
    return 0
