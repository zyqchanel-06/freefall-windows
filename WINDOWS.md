# Freefall for Windows

这个仓库在 macOS 上是 Swift 菜单栏应用；这里是它的 **Windows 版**：一个 Python 桌面面板（托盘图标 + 全局热键 + 输入框 + 日志），底下跑的还是同一个 Freefall brain。

Windows 上 brain 的抓屏用 `mss`，输入注入用 `SendInput`，用户输入监控和 Esc×2 急停用 `WH_KEYBOARD_LL` / `WH_MOUSE_LL` 钩子（都是官方仓库自带的 Windows 后端，本版把它们接进了桌面面板并修了 Windows 上的几处问题）。

## 安装

需要 Windows 10/11 x64 和 Python 3.11+（[python.org](https://www.python.org/downloads/) 或 `uv`）。

```powershell
cd freefall
pwsh -ExecutionPolicy Bypass -File windows\install.ps1
```

脚本会：建 `.venv` → 安装 `freefall[windows,dev]`（含 `pystray` 托盘库）→ 在桌面和开始菜单建 `Freefall` 快捷方式。

可选项：

| 参数 | 作用 |
|---|---|
| `-NoShortcut` | 不建快捷方式 |
| `-Voice` | 额外安装麦克风依赖 `sounddevice`（`freefall[voice]`） |
| `-Python <路径>` | 指定 Python 解释器 |

装完先跑一次自检：

```powershell
.venv\Scripts\python.exe -m freefall.cli doctor
```

## 启动

- 桌面 / 开始菜单的 **Freefall** 快捷方式；
- 或 `windows\Freefall.cmd`；
- 或自己跑：`.venv\Scripts\pythonw.exe windows\run_freefall.pyw`。

已经打包好的免 Python 版本（PyInstaller onedir，约 63 MB）：

```
windows\dist\Freefall\Freefall.exe
```

重新打包：`pwsh -ExecutionPolicy Bypass -File windows\build.ps1`（干净重打加 `-Clean`）。

## 怎么用

1. 在面板里输入请求（如“打开记事本，输入 hello”），点 **Go**，或按回车。
2. **Dry-run**（默认）：规划并显示将要执行的鼠标/键盘事件，什么都不注入。
3. **Live**：真的移动鼠标、输入文字。第一次会弹确认框；运行中按 **两次 Esc**（1 秒内）随时急停，面板上的 **停止** 也会取消任务并释放按住的键。
4. 没有 API key 时点 **Demo**：`fake:demo` 是离线脚本模型，不联网也能看完整流程。
5. **Ctrl+Alt+Space** 在任何程序里呼出/隐藏面板（Windows 输入法占用 Ctrl+Space，所以默认改成 Ctrl+Alt+Space）。
6. 点窗口的 × 只是收进托盘；托盘菜单里有 显示面板 / 停止任务 / 退出。
7. 勾选 **语音输入** 则用麦克风（VAD 分句 + STT）。本机默认已配成 **Windows 自带的离线识别器**（`stt = windows:zh-CN`，System.Speech，免 key）；也可以换成 `openai:gpt-4o-mini-transcribe` 等。中文即时命令（向下滚动、下一个标签页、双击、打开记事本、再来一次…）不需要模型 key；自由指令需要配一个规划模型（API key 或本地 ollama）。

### 模型与密钥

点右上角 ⚙ 设置：

- `provider`：规划模型，如 `openrouter:google/gemini-3.1-flash-lite`、`openai:<model>`、`ollama:<model>`；
- `decider`：判定模型，`local`（离线启发式）或 `openai:gpt-6-luna` 等；
- `stt`：语音转写；
- API keys：粘贴后保存在 `%APPDATA%\Freefall\keys.dpapi.json`，用 Windows **DPAPI**（CurrentUser 范围）加密，只有当前 Windows 用户能解密。明文只在启动任务时放进本进程环境变量，不写日志、不进命令行。

设置存在 `%APPDATA%\Freefall\settings.json`；运行日志（JSONL + 截图帧摘要）在 `%APPDATA%\Freefall\runs\`；面板崩溃堆栈在 `%APPDATA%\Freefall\panel.log`。

### 其他模型：自己填接口地址和 Key

设置窗口里「规划模型」拆成 **服务商** + **模型 id** 两个框，下面有 **接口地址 Base URL** 和每个服务商一栏的 API Key：

- **自定义 / 任意 OpenAI 兼容接口**：服务商填 `openai-compatible`，模型 id 填接口里的模型名（如 `deepseek-chat`），Base URL 填 `https://api.deepseek.com/v1`（或你的中转/本地 `http://127.0.0.1:11434/v1`），Key 填在 `openai-compatible · OPENAI_COMPATIBLE_API_KEY` 那一栏。
- **内置服务商**（不用填地址，留空就用默认地址）：`openrouter`、`openai`、`anthropic`、`gemini`、`deepseek`、`dashscope`（通义千问，别名 `qwen`）、`moonshot`（Kimi，别名 `kimi`）、`zhipu`（智谱 GLM，别名 `glm`）、`siliconflow`、`ollama`、`lmstudio`、`vllm`。地址也可以自己改（覆盖默认）。
- Key 走 DPAPI 加密存在 `%APPDATA%\Freefall\keys.dpapi.json`，明文只在启动任务时放进进程环境变量；也可以不用界面，直接设环境变量 `DEEPSEEK_API_KEY`、`DASHSCOPE_API_KEY`、`MOONSHOT_API_KEY`、`ZHIPU_API_KEY`、`SILICONFLOW_API_KEY`、`OPENAI_COMPATIBLE_API_KEY`。
- 地址校验：只接受 `https://`，或指向本机（`localhost`/`127.0.0.1`）的 `http://`；URL 里不能带账号密码。
- 提醒：`deepseek-chat` 这类纯文本模型不能看图，做屏幕规划时会失败；要屏幕 agent 请选带视觉的模型（如 `dashscope:qwen-vl-max`、`zhipu:glm-4v-plus`、`moonshot:kimi-latest`、`siliconflow:Qwen/Qwen2.5-VL-72B-Instruct`），或者用 `openai-compatible` 接你自己的网关。

## 给 agent 用的 Windows 后端

`freefall win <command>` 是专门给 agent 的后端：按窗口截图、UI Automation 元素树（带稳定 id）、按元素执行动作（不移动指针）、必要时退到真实输入，全部输出 JSON。详见 [WINDOWS-AGENT.md](WINDOWS-AGENT.md)。

```powershell
.venv\Scripts\python.exe -m freefall.cli win observe --window notepad --out shot.jpg
.venv\Scripts\python.exe -m freefall.cli win act --window notepad --rid 42.9310088 --action set_value --text "hello"
```

## 和 macOS 版的差别

已经有的：桌面面板、托盘、全局热键、Dry-run / Live 两种模式、Esc×2 急停、语音输入（麦克风）、完整 brain（模型覆盖、安全门、即时命令、MCP 服务 `freefall mcp`、`freefall serve` 本地 WebSocket 服务、`replay` / `bench` 等）。

还没做的（macOS 版有）：

| 功能 | Windows 现状 |
|---|---|
| Background（UI Automation 后台操作，指针不动） | Rust 客户端 `clients/windows` 里已有 UIA 读写，但 capture/input 未完成，`real_backends()` 仍返回未实现；面板里没有这个模式 |
| Guide 模式、屏幕上的伴随光标 overlay | 无 |
| Private 模式（只抓一个 app） | 无（整屏抓取） |
| Live 模式（Gemini Live / OpenAI Realtime） | brain 有实现，Windows 面板未接 |
| ChatGPT plan（Codex CLI） | Windows 上被拒绝：缺原生文件所有权校验 |
| 按⌃Space 按住说话 | 现在是勾选后持续监听，不是按住说话 |
| 签名安装包 (MSI) | 无；只有脚本 + PyInstaller 目录 |

## 命令行（和官方一致）

```powershell
.venv\Scripts\python.exe -m freefall.cli doctor
.venv\Scripts\python.exe -m freefall.cli run --provider fake:demo --decider local --text "show me a dry run"
.venv\Scripts\python.exe -m freefall.cli run --live --yes-live --provider openai:<model> --text "..."
.venv\Scripts\python.exe -m freefall.cli serve
.venv\Scripts\python.exe -m freefall.cli mcp --http 127.0.0.1:8766
```

## 测试

Windows 上跑相关测试：

```powershell
.venv\Scripts\python.exe -m pytest -q tests\test_windows_control.py tests\test_windows_desktop.py
```

`tests\test_windows_desktop.py` 覆盖面板设置读写、DPAPI 密钥加密往返、日志行切分；`tests\test_windows_control.py` 覆盖 Windows 控制通道（serve ⇄ MCP bridge）。

其余 Python 测试里有一批是 macOS 专属假设（POSIX 权限位、`/tmp`、Swift FixtureApp、`cmd` 快捷键映射等），在 Windows 上仍会失败，不影响 Windows 版使用。

## 目录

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
  dist/Freefall/    打包产物（Freefall.exe + _internal）
```