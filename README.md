<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/freefall-logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/freefall-logo-light.png">
    <img src="assets/freefall-logo-light.png" alt="Freefall" width="320">
  </picture>
</h1>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Windows-10%2F11%20x64-0078D6?logo=windows&logoColor=white" alt="Windows 10/11 x64">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+">
</p>

<p align="center"><b>Freefall for Windows —— 你说，它来点。<br>Freefall for Windows — Talk, it clicks.</b></p>

<p align="center"><b>简体中文</b> · <a href="#english">English</a></p>

<a id="zh"></a>

这是 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall)（MIT）的 **Windows 版**。原版是 macOS 14+ 的 Swift 菜单栏应用；这里保留同一套 Python brain（规划模型、安全门、即时命令、MCP、本地 WebSocket 服务），在上面加了 Windows 桌面面板和一个专门给 agent 用的 Windows 后端：

- **桌面面板**：tkinter 窗口 + 托盘图标，`Ctrl+Alt+Space` 全局热键，输入框提问，**Dry-run / Live** 两种模式，停止按钮和日志窗口；
- **语音输入**：勾选后麦克风持续监听；转写可配 Windows 自带的离线识别器 `windows:zh-CN`（System.Speech，免 key）或 `openai:gpt-4o-mini-transcribe` 等；
- **任意模型**：内置 OpenRouter、OpenAI、Anthropic、Gemini、DeepSeek、通义千问（dashscope）、Kimi（moonshot）、智谱（zhipu）、SiliconFlow、Ollama、LM Studio、vLLM，或 `openai-compatible` 接任意 OpenAI 兼容接口；
- **`freefall win`**：按窗口截图、UI Automation 元素树（稳定 `rid`）、按元素执行动作，全部输出 JSON。

完整说明见 [WINDOWS.md](WINDOWS.md)（安装、面板、模型设置、目录）和 [WINDOWS-AGENT.md](WINDOWS-AGENT.md)（agent 后端）；上游原版 README 见 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall)。

## 安装（Windows 10/11 x64）

需要 Windows 10/11 x64 和 Python 3.11+（[python.org](https://www.python.org/downloads/) 或 `uv`）。

```powershell
git clone https://github.com/zyqchanel-06/freefall-windows
cd freefall-windows
pwsh -ExecutionPolicy Bypass -File windows\install.ps1
```

脚本会建 `.venv`、安装 `freefall[windows,dev]`（含 `pystray` 托盘库）、在桌面和开始菜单建 **Freefall** 快捷方式。

可选参数：

| 参数 | 作用 |
|---|---|
| `-NoShortcut` | 不建快捷方式 |
| `-Voice` | 额外装麦克风依赖 `sounddevice`（`freefall[voice]`） |
| `-Python <路径>` | 指定 Python 解释器 |

装完先跑一次自检：

```powershell
.venv\Scripts\python.exe -m freefall.cli doctor
```

启动方式：桌面 / 开始菜单的 **Freefall** 快捷方式、`windows\Freefall.cmd`，或者 `.venv\Scripts\pythonw.exe windows\run_freefall.pyw`。

要免 Python 的独立目录，可以自己打包（PyInstaller onedir）：

```powershell
pwsh -ExecutionPolicy Bypass -File windows\build.ps1        # 产物：windows\dist\Freefall\Freefall.exe
```

## 怎么用

1. 在面板里输入请求（如“打开记事本，输入 hello”），点 **Go** 或按回车。
2. **Dry-run**（默认）：规划并显示将要执行的鼠标/键盘事件，什么都不注入。
3. **Live**：真的移动鼠标、输入文字。第一次会弹确认框；运行中 1 秒内按 **两次 Esc** 随时急停，面板上的 **停止** 也会取消任务并释放按住的键。
4. 没有 API key 时点 **Demo**：`fake:demo` 是离线脚本模型，不联网也能看完整流程。
5. **Ctrl+Alt+Space** 在任何程序里呼出/隐藏面板（Windows 输入法占用 Ctrl+Space，所以默认改成 Ctrl+Alt+Space）。
6. 点窗口的 × 只是收进托盘；托盘菜单里有 显示面板 / 停止任务 / 退出。
7. 中文即时命令（向下滚动、下一个标签页、双击、打开记事本、再来一次……）不需要模型 key；自由指令需要配一个规划模型（API key 或本地 Ollama）。

### 模型与密钥

点右上角 ⚙ 打开设置：

- **provider**：规划模型，如 `openrouter:google/gemini-3.1-flash-lite`、`openai:<model>`、`deepseek:<model>`、`ollama:<model>`；
- **decider**：判定模型，`local`（离线启发式）或 `openai:gpt-6-luna` 等；
- **stt**：语音转写，`windows:zh-CN`（离线）或 `openai:gpt-4o-mini-transcribe` 等；
- **Base URL**：自定义接口地址。服务商填 `openai-compatible`、模型 id 填接口里的模型名（如 `deepseek-chat`）、Base URL 填 `https://api.deepseek.com/v1` 即可接任意兼容接口；内置服务商也可以改地址（只接受 `https://`，或指向本机的 `http://`）。

API key 保存在 `%APPDATA%\Freefall\keys.dpapi.json`，用 Windows **DPAPI**（CurrentUser 范围）加密，只有当前 Windows 用户能解密。明文只在启动任务时放进本进程环境变量，不写日志、不进命令行。

**注意**：`deepseek-chat` 这类纯文本模型不能看图，做屏幕规划会失败；要屏幕 agent 请选带视觉的模型（如 `dashscope:qwen-vl-max`、`zhipu:glm-4v-plus`、`moonshot:kimi-latest`、`siliconflow:Qwen/Qwen2.5-VL-72B-Instruct`），或者用 `openai-compatible` 接你自己的网关。

设置存在 `%APPDATA%\Freefall\settings.json`；运行日志（JSONL + 截图帧摘要）在 `%APPDATA%\Freefall\runs\`；面板崩溃堆栈在 `%APPDATA%\Freefall\panel.log`。

## 给 agent 用的 Windows 后端（`freefall win`）

`freefall win <command>` 是专门给 LLM agent 的 Windows 后端：按窗口观察（不是整屏）、用 UI Automation 读带稳定 `rid` 的元素树、按元素执行动作（不移动指针），必要时才退到真实输入；所有命令输出一行 JSON。

```powershell
.venv\Scripts\python.exe -m freefall.cli win windows
.venv\Scripts\python.exe -m freefall.cli win observe --window notepad --out shot.jpg
.venv\Scripts\python.exe -m freefall.cli win act --window notepad --rid 42.9310088 --action set_value --text "hello"
.venv\Scripts\python.exe -m freefall.cli win wait --window notepad --name "applied hello" --timeout 5
```

命令一览：`windows` / `info` / `shot` / `tree` / `observe` / `act` / `click` / `type` / `key` / `focus` / `wait` / `serve`（常驻 JSON-over-stdio 服务）。动作、参数与已知边界见 [WINDOWS-AGENT.md](WINDOWS-AGENT.md)。

## 命令行

```powershell
.venv\Scripts\python.exe -m freefall.cli doctor
.venv\Scripts\python.exe -m freefall.cli run --provider fake:demo --decider local --text "show me a dry run"
.venv\Scripts\python.exe -m freefall.cli run --live --yes-live --provider openai:<model> --text "..."
.venv\Scripts\python.exe -m freefall.cli serve
.venv\Scripts\python.exe -m freefall.cli mcp --http 127.0.0.1:8766
```

包以可编辑模式装进 `.venv`，装完也可以直接调 `.venv\Scripts\freefall.exe`（或激活 venv 后用 `freefall`）。

## 和 macOS 版的差别

Windows 版已有的：桌面面板、托盘、全局热键、Dry-run / Live、Esc×2 急停、语音输入（麦克风）、完整 brain（模型覆盖、安全门、即时命令、MCP 服务 `freefall mcp`、`freefall serve` 本地 WebSocket 服务、`replay` / `bench` 等）。

macOS 版有、Windows 版还没有的：

| 功能 | Windows 现状 |
|---|---|
| Background（UI Automation 后台操作，指针不动） | Rust 客户端 `clients/windows` 里已有 UIA 读写，但 capture / input 未完成；面板里没有这个模式 |
| Guide 模式、屏幕上的伴随光标 overlay | 无 |
| Private 模式（只抓一个 app） | 无（整屏抓取） |
| Live 模式（Gemini Live / OpenAI Realtime） | brain 有实现，Windows 面板未接 |
| ChatGPT plan（Codex CLI） | Windows 上被拒绝：缺原生文件所有权校验 |
| 按住 ⌃Space 说话 | 现在是勾选后持续监听，不是按住说话 |
| 签名安装包 (MSI) | 无；只有脚本 + PyInstaller 目录 |

## 安全与隐私

- **整屏抓取**：Windows 面板目前抓的是整个屏幕（没有 macOS 版的 Private 模式），运行时会把你屏幕上的画面、请求文字和 app 的元素文本发给你在设置里选的模型服务商。
- **先 Dry-run 再 Live**：Dry-run 不注入任何输入；Live 第一次会弹确认框，1 秒内连按两次 Esc 随时停，停止按钮会取消任务并释放按住的键。
- **密钥**：只在 `%APPDATA%\Freefall\keys.dpapi.json` 里以 DPAPI 加密存储，明文只进启动任务的进程环境变量，不写日志、不进命令行。
- **密码框不读**：UI Automation 读元素时会跳过密码字段（`password: true`）。
- **无遥测**：计时日志存在本机 `%APPDATA%\Freefall\runs\`；画面只发给你选择的模型服务商，用本地模型就完全不出本机。
- **MCP 保持本地**：`mcp --http` 绑定 `127.0.0.1` 并要求 bearer token。

## 测试

Windows 相关的测试（装好 dev 依赖后）：

```powershell
.venv\Scripts\python.exe -m pytest -q tests\test_win_agent.py tests\test_win_speech.py tests\test_windows_control.py tests\test_windows_desktop.py tests\test_windows_display.py tests\test_windows_hook.py tests\test_windows_input.py tests\test_windows_policy.py
```

其余 Python 测试里有一批是 macOS 专属假设（POSIX 权限位、`/tmp`、Swift FixtureApp、`cmd` 快捷键映射等），在 Windows 上仍会失败，不影响 Windows 版使用。

## 目录结构

```
windows/
  freefall_win/
    app.py          面板窗口（tkinter）+ 托盘 + 热键 + 设置对话框
    runner.py       在工作线程里进程内跑 freefall.cli._run_async（取消 = 干净停止）
    settings.py     settings.json + DPAPI 密钥存储
    hotkey.py       WH_KEYBOARD_LL 监听 Ctrl+Alt+Space
    diagnostics.py  崩溃堆栈写入 %APPDATA%\Freefall\panel.log
  run_freefall.pyw  从源码启动
  install.ps1       建 venv、装依赖、建快捷方式
  build.ps1         PyInstaller 打包 Freefall.exe
  Freefall.cmd      双击启动器
  assets/           图标（freefall.ico / freefall-tray.png）
src/freefall/       Freefall brain（跨平台）
  win/              Windows agent 后端：windows.py / screen.py / uia.py / input.py / cli.py
app/                macOS Swift 应用（上游，Windows 不用）
clients/            Windows / Linux Rust 客户端（实验性）
```

## 许可证

MIT。见 [LICENSE](LICENSE)。

本项目基于 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall)（MIT）。上游可选的指针通道（pointer lane）对接 [Dexter-1 0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B)（Steelman Labs，Apache 2.0），不随本项目分发。

---

<a id="english"></a>

<p align="center"><a href="#zh">简体中文</a> · <b>English</b></p>

This is the **Windows edition** of [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) (MIT). The original is a Swift menu-bar app for macOS 14+; this repo keeps the same Python brain (planner model, safety gate, instant commands, MCP, local WebSocket server) and adds a Windows desktop panel plus a Windows backend built for agents:

- **Desktop panel**: a tkinter window with a tray icon, a `Ctrl+Alt+Space` global hotkey, a request box, **Dry-run / Live** modes, a Stop button and a log view.
- **Voice input**: tick the box and the microphone keeps listening; transcription can use Windows' built-in offline recognizer `windows:zh-CN` (System.Speech, no key) or `openai:gpt-4o-mini-transcribe`, etc.
- **Any model**: built-in OpenRouter, OpenAI, Anthropic, Gemini, DeepSeek, DashScope (Qwen), Moonshot (Kimi), Zhipu (GLM), SiliconFlow, Ollama, LM Studio and vLLM, or `openai-compatible` for any OpenAI-compatible endpoint.
- **`freefall win`**: per-window screenshots, a UI Automation element tree with stable `rid`s, element-level actions, all as JSON.

Full details are in [WINDOWS.md](WINDOWS.md) (install, panel, models, layout) and [WINDOWS-AGENT.md](WINDOWS-AGENT.md) (agent backend) — both are currently written in Chinese. The upstream README is at [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall).

## Install (Windows 10/11 x64)

Requires Windows 10/11 x64 and Python 3.11+ (from [python.org](https://www.python.org/downloads/) or `uv`).

```powershell
git clone https://github.com/zyqchanel-06/freefall-windows
cd freefall-windows
pwsh -ExecutionPolicy Bypass -File windows\install.ps1
```

The script creates `.venv`, installs `freefall[windows,dev]` (including `pystray` for the tray icon), and adds **Freefall** shortcuts to the Desktop and the Start Menu.

Optional arguments:

| Argument | What it does |
|---|---|
| `-NoShortcut` | Skip the shortcuts |
| `-Voice` | Also install the microphone extra `sounddevice` (`freefall[voice]`) |
| `-Python <path>` | Use a specific Python interpreter |

Check the setup once after installing:

```powershell
.venv\Scripts\python.exe -m freefall.cli doctor
```

Start it from the **Freefall** shortcut (Desktop / Start Menu), `windows\Freefall.cmd`, or `.venv\Scripts\pythonw.exe windows\run_freefall.pyw`.

For a standalone folder without Python, build one with PyInstaller (onedir):

```powershell
pwsh -ExecutionPolicy Bypass -File windows\build.ps1        # output: windows\dist\Freefall\Freefall.exe
```

## How to use

1. Type a request in the panel (e.g. "open Notepad and type hello") and press **Go** or Enter.
2. **Dry-run** (default): plans and shows the mouse/keyboard events it would send; injects nothing.
3. **Live**: really moves the mouse and types. The first time it asks for confirmation; press **Esc twice** within one second anytime to stop, and the panel's **Stop** cancels the task and releases held keys.
4. No API key? Click **Demo**: `fake:demo` is an offline scripted model, so the whole flow works without a network.
5. **Ctrl+Alt+Space** shows/hides the panel from any app (Windows input methods occupy Ctrl+Space, hence the Ctrl+Alt+Space default).
6. The window's × only tucks it into the tray; the tray menu has Show panel / Stop task / Quit.
7. Instant commands in Chinese (scroll down, next tab, double click, open Notepad, again...) need no model key; free-form requests need a planner model (an API key or local Ollama).

### Models and keys

Click ⚙ in the top-right corner to open Settings:

- **provider**: the planner model, e.g. `openrouter:google/gemini-3.1-flash-lite`, `openai:<model>`, `deepseek:<model>`, `ollama:<model>`;
- **decider**: the decision model, `local` (offline heuristics) or `openai:gpt-6-luna`, etc.;
- **stt**: speech-to-text, `windows:zh-CN` (offline) or `openai:gpt-4o-mini-transcribe`, etc.;
- **Base URL**: a custom endpoint. Pick `openai-compatible` as the provider, type the model id the endpoint serves (e.g. `deepseek-chat`), set the Base URL to `https://api.deepseek.com/v1`, and you are on any compatible endpoint; the built-in providers accept a custom URL too (only `https://`, or `http://` pointing at this machine).

API keys are stored in `%APPDATA%\Freefall\keys.dpapi.json`, encrypted with Windows **DPAPI** (CurrentUser scope) — only the current Windows user can decrypt them. Plaintext goes only into this process's environment variables when a task starts; never into logs or command lines.

**Note**: text-only models such as `deepseek-chat` cannot see images and fail at screen planning; for a screen agent pick a vision model (e.g. `dashscope:qwen-vl-max`, `zhipu:glm-4v-plus`, `moonshot:kimi-latest`, `siliconflow:Qwen/Qwen2.5-VL-72B-Instruct`) or point `openai-compatible` at your own gateway.

Settings live in `%APPDATA%\Freefall\settings.json`; run logs (JSONL + screenshot frame summaries) in `%APPDATA%\Freefall\runs\`; panel crash stacks in `%APPDATA%\Freefall\panel.log`.

## Windows agent backend (`freefall win`)

`freefall win <command>` is a Windows backend made for LLM agents: it observes per window (not the whole screen), reads a UI Automation element tree with stable `rid`s, acts on elements without moving the pointer, and falls back to real input only when needed. Every command prints one JSON line.

```powershell
.venv\Scripts\python.exe -m freefall.cli win windows
.venv\Scripts\python.exe -m freefall.cli win observe --window notepad --out shot.jpg
.venv\Scripts\python.exe -m freefall.cli win act --window notepad --rid 42.9310088 --action set_value --text "hello"
.venv\Scripts\python.exe -m freefall.cli win wait --window notepad --name "applied hello" --timeout 5
```

Commands: `windows` / `info` / `shot` / `tree` / `observe` / `act` / `click` / `type` / `key` / `focus` / `wait` / `serve` (a long-lived JSON-over-stdio service). Actions, arguments and known limits are in [WINDOWS-AGENT.md](WINDOWS-AGENT.md).

## Command line

```powershell
.venv\Scripts\python.exe -m freefall.cli doctor
.venv\Scripts\python.exe -m freefall.cli run --provider fake:demo --decider local --text "show me a dry run"
.venv\Scripts\python.exe -m freefall.cli run --live --yes-live --provider openai:<model> --text "..."
.venv\Scripts\python.exe -m freefall.cli serve
.venv\Scripts\python.exe -m freefall.cli mcp --http 127.0.0.1:8766
```

The package installs in editable mode into `.venv`; you can also call `.venv\Scripts\freefall.exe` directly (or run `freefall` after activating the venv).

## Differences from the macOS edition

What the Windows edition has: desktop panel, tray, global hotkey, Dry-run / Live, Esc×2 stop, voice input (microphone), and the full brain (model overrides, safety gate, instant commands, the `freefall mcp` MCP server, the `freefall serve` local WebSocket server, `replay` / `bench`, etc.).

What the macOS edition has and Windows does not yet:

| Feature | Windows now |
|---|---|
| Background (UI Automation actions in the background, pointer untouched) | The Rust client in `clients/windows` can read/write UIA, but capture / input are unfinished; the panel has no such mode |
| Guide mode, on-screen companion cursor overlay | No |
| Private mode (capture one app only) | No (whole-screen capture) |
| Live mode (Gemini Live / OpenAI Realtime) | Implemented in the brain, not wired to the Windows panel |
| ChatGPT plan (Codex CLI) | Refused on Windows: missing native file ownership check |
| Hold ⌃Space to talk | Currently you tick a box and it keeps listening; not push-to-talk |
| Signed installer (MSI) | No; scripts + a PyInstaller folder only |

## Safety and privacy

- **Whole-screen capture**: the Windows panel currently captures the whole screen (there is no macOS Private mode), so while it runs it sends your screen, your request text and the app's element text to the model provider you picked in Settings.
- **Dry-run first, then Live**: Dry-run injects nothing; Live asks before its first run, pressing Esc twice within one second stops everything, and Stop cancels the task and releases held keys.
- **Keys**: stored only in `%APPDATA%\Freefall\keys.dpapi.json`, encrypted with DPAPI; plaintext goes only into the environment of the process that starts the task, never logs or command lines.
- **Password fields are never read**: UI Automation skips password fields (`password: true`).
- **No telemetry**: timing logs stay on this machine under `%APPDATA%\Freefall\runs\`; screen frames go only to the provider you choose, and a local model keeps everything local.
- **MCP stays local**: `mcp --http` binds to `127.0.0.1` and requires a bearer token.

## Tests

The Windows-related tests (after installing the dev dependencies):

```powershell
.venv\Scripts\python.exe -m pytest -q tests\test_win_agent.py tests\test_win_speech.py tests\test_windows_control.py tests\test_windows_desktop.py tests\test_windows_display.py tests\test_windows_hook.py tests\test_windows_input.py tests\test_windows_policy.py
```

A number of the remaining Python tests make macOS-only assumptions (POSIX permission bits, `/tmp`, Swift FixtureApp, `cmd` shortcut mapping, etc.) and still fail on Windows; they do not affect using the Windows edition.

## Layout

```
windows/
  freefall_win/
    app.py          panel window (tkinter) + tray + hotkey + settings dialog
    runner.py       runs freefall.cli._run_async in-process on a worker thread (cancel = clean stop)
    settings.py     settings.json + DPAPI key storage
    hotkey.py       WH_KEYBOARD_LL listening for Ctrl+Alt+Space
    diagnostics.py  crash stacks to %APPDATA%\Freefall\panel.log
  run_freefall.pyw  start from source
  install.ps1       create the venv, install dependencies, add shortcuts
  build.ps1         PyInstaller build of Freefall.exe
  Freefall.cmd      double-click launcher
  assets/           icons (freefall.ico / freefall-tray.png)
src/freefall/       the Freefall brain (cross-platform)
  win/              Windows agent backend: windows.py / screen.py / uia.py / input.py / cli.py
app/                macOS Swift app (upstream; not used on Windows)
clients/            Windows / Linux Rust clients (experimental)
```

## License

MIT. See [LICENSE](LICENSE).

Based on [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) (MIT). The optional upstream pointer lane talks to [Dexter-1 0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B) by Steelman Labs (Apache 2.0); it is not bundled here.
