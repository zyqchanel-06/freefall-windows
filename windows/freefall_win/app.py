"""Freefall for Windows: the desktop panel (tkinter + tray icon).

A small always-on-top panel that drives the Freefall brain in-process:

- type a request (or tick Voice to talk), pick Dry-run or Live, press Go;
- watch the brain's own log scroll in the window;
- Stop cancels the task cleanly (the brain releases held keys and buttons);
- Ctrl+Alt+Space shows or hides the panel from any app;
- closing the window keeps Freefall in the system tray.

Keys pasted in Settings are DPAPI-encrypted (settings.py) and apply to this
app's tasks only.
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

from .hotkey import GlobalHotkey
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

FONT = ("Segoe UI", 10)
FONT_B = ("Segoe UI", 10, "bold")
FONT_H = ("Segoe UI", 17, "bold")
FONT_MONO = ("Consolas", 9)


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


class FreefallApp:
    """The panel window, the tray icon and the task runner."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.settings = load_settings()
        self._apply_saved_keys()
        self.lines: "queue.Queue[str]" = queue.Queue()
        self.done: "queue.Queue[int]" = queue.Queue()
        self.hotkey = GlobalHotkey().start()
        self.runner = Runner(self.lines.put, self.done.put, confirm=self._confirm)
        self.tray = None
        self.mode = tk.StringVar(value="dry")
        self.voice = tk.BooleanVar(value=bool(self.settings.get("voice")))
        self.status = tk.StringVar(value="空闲 · 按 Ctrl+Alt+空格 呼出")
        self._build()
        self._start_tray()
        self.root.after(60, self._pump)
        self.root.protocol("WM_DELETE_WINDOW", self.hide)

    # ------------------------------------------------------------------ keys
    def _apply_saved_keys(self) -> None:
        for vendor, key in load_keys().items():
            env = key_env_name(vendor)
            if env and key:
                os.environ[env] = key

    def _has_key(self, spec: str) -> bool:
        from freefall.cli import _key_vendor
        from freefall.config import Config

        vendor = _key_vendor(spec)
        if vendor is None:
            return True
        if Config().api_key(vendor):
            return True
        env = key_env_name(vendor)
        return bool(env and os.environ.get(env))

    def _missing_hint(self, spec: str) -> str:
        from freefall.cli import _key_vendor

        vendor = _key_vendor(spec) or spec
        env = key_env_name(vendor) or f"{vendor.upper()}_API_KEY"
        return f"缺少 {env}。点右上角 ⚙ 粘贴密钥，或先点 Demo 试试。"

    # ------------------------------------------------------------------- UI
    def _build(self) -> None:
        root = self.root
        root.title("Freefall")
        root.configure(bg=BG)
        root.geometry(self._start_geometry())
        root.minsize(430, 520)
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
        modes.pack(fill="x", pady=(12, 8))
        for value, label, color in (("dry", "Dry-run · 只看不动", ACCENT), ("live", "Live · 真的动鼠标键盘", DANGER)):
            rb = tk.Radiobutton(
                modes, text=label, value=value, variable=self.mode, indicatoron=False,
                fg=FG, bg=PANEL, selectcolor=color, activebackground=FIELD, activeforeground=FG,
                relief="flat", bd=0, font=FONT, padx=10, pady=6, cursor="hand2",
            )
            rb.pack(side="left", expand=True, fill="x", padx=(0, 6))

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
            opts, text="语音输入", variable=self.voice, fg=MUTED, bg=BG, activebackground=BG,
            activeforeground=FG, selectcolor=FIELD, font=FONT, cursor="hand2", command=self._save_voice,
        ).pack(side="left")
        tk.Button(
            opts, text="Demo", command=self.run_demo, fg=MUTED, bg=BG, activebackground=FIELD,
            activeforeground=FG, relief="flat", font=FONT, cursor="hand2", bd=0,
        ).pack(side="left", padx=8)
        tk.Label(opts, textvariable=self.status, fg=MUTED, bg=BG, font=FONT).pack(side="right")

        log_wrap = tk.Frame(wrap, bg=PANEL, padx=2, pady=2)
        log_wrap.pack(fill="both", expand=True, pady=(6, 8))
        self.log = tk.Text(
            log_wrap, fg=FG, bg=PANEL, insertbackground=FG, font=FONT_MONO, relief="flat",
            wrap="word", bd=0, padx=8, pady=8, state="disabled",
        )
        self.log.pack(side="left", fill="both", expand=True)
        scroll = tk.Scrollbar(log_wrap, command=self.log.yview, width=10)
        scroll.pack(side="right", fill="y")
        self.log.configure(yscrollcommand=scroll.set)
        self._log_line("Freefall for Windows 已就绪。输入请求后按 Go，或按 Ctrl+Alt+空格 呼出/隐藏面板。")
        self._log_line("Dry-run 只显示计划；Live 会真的操作鼠标键盘，按两次 Esc 随时停下。")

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
        w, h = 470, 620
        try:
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            return f"{w}x{h}+{max(0, sw - w - 40)}+{max(0, sh - h - 90)}"
        except Exception:
            return f"{w}x{h}"

    def _save_voice(self) -> None:
        self.settings["voice"] = bool(self.voice.get())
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
        self.root.withdraw()

    def quit(self) -> None:
        try:
            self.runner.stop()
            self.runner.wait(3.0)
        finally:
            try:
                self.hotkey.stop()
            finally:
                if self.tray is not None:
                    try:
                        self.tray.stop()
                    except Exception:
                        pass
                self.root.destroy()

    def stop(self) -> None:
        if self.runner.running:
            self.runner.stop()
            self.status.set("正在停止…")

    def run_demo(self) -> None:
        if self.runner.running:
            messagebox.showinfo("Freefall", "已有任务在运行，先点停止。", parent=self.root)
            return
        self.mode.set("dry")
        self._start(Request(text="show me a dry run", live=False, provider="fake:demo", decider="local"))

    def go(self) -> None:
        if self.runner.running:
            messagebox.showinfo("Freefall", "已有任务在运行，先点停止。", parent=self.root)
            return
        text = self.ask.get().strip()
        voice = bool(self.voice.get())
        if not text and not voice:
            self._log_line("请输入请求，或勾选「语音输入」。")
            return
        live = self.mode.get() == "live"
        provider = self.settings.get("provider", "")
        decider = self.settings.get("decider", "")
        if not self._has_key(provider):
            # Instant commands (scroll down / 向下滚动 / next tab) and a spoken
            # request that turns out to be one need no model, so only a typed
            # task that must reach the planner is blocked here.
            from freefall import instant as freefall_instant

            if not voice and freefall_instant.match(text) is None:
                messagebox.showwarning("Freefall", self._missing_hint(provider), parent=self.root)
                return
        if live and not messagebox.askyesno(
            "Live 模式",
            "Live 会真的移动鼠标、输入文字。\n按两次 Esc 可以立刻停下。\n\n继续？",
            parent=self.root,
        ):
            return
        self._start(Request(
            text=text or None, live=live, voice=voice, provider=provider,
            decider=decider, stt=self.settings.get("stt", ""),
            base_url=self.settings.get("base_url", ""),
        ))

    def _start(self, req: Request) -> None:
        if not self.runner.start(req):
            return
        self.ask.delete(0, "end")
        self.status.set("运行中…")
        self.go_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        mode = "LIVE" if req.live else "dry-run"
        self._log_line(f"—— 开始（{mode}，{req.provider or '默认模型'}）——")

    # ------------------------------------------------------------ pump loop
    def _pump(self) -> None:
        try:
            while True:
                self._log_line(self.lines.get_nowait())
        except queue.Empty:
            pass
        try:
            while True:
                code = self.done.get_nowait()
                self.status.set("完成" if code == 0 else f"结束（{code}）")
                self.go_btn.configure(state="normal")
                self.stop_btn.configure(state="disabled")
        except queue.Empty:
            pass
        try:
            while True:
                self.hotkey.events.get_nowait()
                if self.root.state() == "withdrawn":
                    self.show()
                else:
                    self.hide()
        except queue.Empty:
            pass
        self.root.after(80, self._pump)

    # ------------------------------------------------------------ confirm
    def _confirm(self, cmd, verdict) -> bool:
        """Called from the task thread: ask on the UI thread and wait."""
        try:
            from freefall.commands import describe_command

            what = describe_command(cmd)
        except Exception:
            what = str(cmd)
        event = threading.Event()
        box: dict[str, bool] = {}

        def ask() -> None:
            box["ok"] = messagebox.askyesno(
                "Freefall 需要确认", f"{what}\n\n原因：{verdict.reason}\n\n执行吗？", parent=self.root
            )
            event.set()

        self.root.after(0, ask)
        if not event.wait(60):
            return False
        return bool(box.get("ok", False))

    # ------------------------------------------------------------- settings
    def open_settings(self) -> None:
        from freefall.config import check_base_url, split_spec
        from .settings import VENDOR_CHOICES

        win = tk.Toplevel(self.root)
        win.title("Freefall 设置")
        win.configure(bg=BG)
        win.geometry("470x660")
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
        label("语音转写（stt）")
        stt = entry(self.settings.get("stt", ""))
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
            save_settings(self.settings)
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