<h1 align="center">
  <img src="assets/freefall-logo-light.png" alt="Freefall" width="300">
</h1>

<p align="center"><b>Freefall for Windows — 说一句，它就点给你看。</b></p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT"></a>
  <img src="https://img.shields.io/badge/Windows-10%2F11%20x64-0078D6" alt="Windows 10/11">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB" alt="Python 3.11+">
</p>

Freefall 是一个**语音 + 屏幕的电脑操作代理**：你说想做什么，它看屏幕、规划步骤、安全地点击/输入，并在屏幕上用伴随光标告诉你它要去哪。这是基于 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall)（MIT）的 **Windows 桌面版**：同一套 brain，加上 Windows 原生面板、四种运行模式、Private 模式、Guide 标注、Live 实时语音、按住说话、离线中文语音识别、Codex/ChatGPT 计划和 MSI 安装包。

- 仓库：<https://github.com/zyqchanel-06/freefall-windows>
- 下载：<https://github.com/zyqchanel-06/freefall-windows/releases>
- 详细 Windows 指南：[WINDOWS.md](WINDOWS.md)
- Windows agent 后端：[WINDOWS-AGENT.md](WINDOWS-AGENT.md)
- 安装包与签名：[windows/INSTALLER.md](windows/INSTALLER.md)
- 代码签名策略与隐私：[Code signing policy](#code-signing-policy)、[PRIVACY.md](PRIVACY.md)

## 功能

| | |
|---|---|
| **四种模式** | Dry-run 只计划；后台用 UI Automation/PostMessage，指针不动；驱动是真 SendInput；Guide 只画标注绝不操作 |
| **UIA 元素表** | 选定目标窗口后，后台/Dry-run/Guide 的规划模型能拿到编号元素表，用 `press #N` / `type #N "文本"` / `focus #N` 操作控件 |
| **Private** | 选一个窗口，只抓、只操作它（PrintWindow，不回退整屏） |
| **Guide + overlay** | 透明置顶、鼠标穿透的伴随光标：point / circle / arrow / highlight / clear |
| **Live 实时语音** | Gemini Live、OpenAI Realtime（Qwen Omni 实验），持续听 + 看屏幕 + 调用工具 |
| **按住 Ctrl+Alt+空格 说话** | 松开即识别发送；默认 `windows:zh-CN` 离线识别，免 key |
| **模型自由** | OpenAI、Anthropic、Gemini、OpenRouter、DeepSeek、通义、Kimi、智谱、SiliconFlow、Ollama/LM Studio/vLLM，或任意 OpenAI 兼容接口；可填自定义 Base URL 和 Key |
| **ChatGPT 计划** | 使用本机已登录的 Codex CLI，带 Windows 原生文件所有权/ACL 校验 |
| **Windows agent 后端** | `freefall win`：窗口截图、UI Automation 元素树、按元素动作、单行 JSON 输出、常驻服务 |
| **安全** | 每条命令过 SafetyGate；不可逆操作需确认；Esc×2 急停；Private/Guide 硬约束 |
| **密钥保护** | DPAPI（当前 Windows 用户）加密，`%APPDATA%\Freefall\keys.dpapi.json` |
| **打包** | PyInstaller onedir zip + WiX MSI + 签名脚本（自签或你自己的证书） |

## 最近合并的 Windows 改进（PR #1）

- **后台模式接入 UI Automation 元素表**：规划模型拿到目标窗口的编号元素表后可以直接用 `press #N` / `type #N "文本"` / `focus #N` 操作控件；执行前重新读取元素并验证窗口与元素未变化，Private 窗口移动/改尺寸会拒绝动作并等待新帧。
- **后台输入反馈**：PostMessage 被拒绝会明确报错；动作后目标窗口没有可见变化会在日志里提示「必要时切到驱动模式」。
- **Private / Live 更稳**：Private 抓帧期间窗口变化不会产生错位帧；Live 的 Esc×2 急停保持有效，同一时间只允许一个 Live 动作或委托任务，音频流启动失败会被正确关闭。
- **overlay 自适应**：显示器热插拔或分辨率变化时自动重建，无需重启面板。
- **打包与 CI**：`windows\build.ps1` 自动产出 `Freefall-Windows-x64.zip`（含 `Freefall\` 目录和 `_internal`）；新增 GitHub Actions Windows 工作流（`.github/workflows/windows.yml`）在 PR 上跑 Windows 测试。

## 快速开始

**直接下载（推荐）**：到 [Releases](https://github.com/zyqchanel-06/freefall-windows/releases) 下载：

1. `Freefall-Windows-x64.msi`（按用户安装，不需要管理员，带开始菜单/桌面快捷方式，可在「应用和功能」卸载）或 `Freefall-Windows-x64.zip`（解压后运行 `Freefall\Freefall.exe`）。
2. 首次打开点右上角 ⚙，填规划模型、Base URL（如需要）和 API Key；没有 key 可以点 **Demo** 先看离线演练。
3. 先选 **Dry-run** 输入请求点 Go：它只规划、在日志里显示将要做的操作。确认无误再切到 **驱动** 或 **后台**。
4. 想只操作某个应用：勾选 **Private** →「选择应用…」→ 选窗口。
5. 想听它说话/边听边做：点 **启动实时语音**（需要 Live 模型 key 和麦克风）。

**从源码**（Windows 10/11 x64 + Python 3.11+）：

```powershell
pwsh -ExecutionPolicy Bypass -File windows\install.ps1 -Voice
.venv\Scripts\python.exe -m freefall.cli doctor
.venv\Scripts\pythonw.exe windows\run_freefall.pyw
```

## 四种模式

| 模式 | 抓屏 | 如何操作 | 适用 |
|---|---|---|---|
| **Dry-run** | 整屏，或 Private 选中的窗口 | 不注入，只显示计划 | 第一次用、试新模型 |
| **后台** | 整屏（需要先选目标窗口；Private 时只抓该窗口） | UI Automation 元素表（`press #N` / `type #N` / `focus #N`）+ 坐标 UIA 模式 + PostMessage 输入，**不移动指针** | 不打断你当前操作；Win32 经典控件效果好 |
| **驱动** | 整屏；Private 时只抓目标窗口并每次先聚焦它 | 真实 SendInput | 兼容性最好；会出现确认框，Esc×2 急停 |
| **Guide** | 整屏，或 Private 窗口 | 只输出 point / circle / arrow / highlight，屏幕 overlay 显示 | 教你怎么做，绝不代你操作 |

后台模式有些现代应用（Chrome、Electron、游戏等）会忽略 PostMessage 输入，这时请切到「驱动」。Private 模式使用 PrintWindow，个别 GPU 合成窗口抓不到会报错而不是偷抓整屏。

## 语音

- **按住说话**：勾选后按住 **Ctrl+Alt+空格** 录音，松开自动转写并发送。默认 `windows:zh-CN`（System.Speech 离线识别）。不勾选时该热键用于呼出/隐藏面板。
- **Live 实时语音**：设置里填 `live_provider`，如 `gemini-live:gemini-4-live` 或 `openai-realtime:gpt-realtime-2.1`。面板里的 **启动实时语音** 会持续使用麦克风并约 1 fps 看屏幕；模型语音从扬声器播放（建议戴耳机）。Windows 上用 UI Automation 元素表解析「点搜索框」这类目标，不依赖 macOS 的 AX 服务。
- **中文即时命令**：向下/上滚动、再来一次、下一/上一标签页、点击/双击/右键、打开 XXX 等无需模型 key。

## 模型与 Key

点 ⚙ 设置里可配置：

- **规划模型**：服务商 + 模型 id，例如 `openrouter:google/gemini-3.1-flash-lite`、`openai:gpt-6-luna`、`deepseek:deepseek-chat`。
- **接口地址 Base URL**：留空使用服务商默认；中转/本地/自定义接口填这里（任意 OpenAI 风格用 `openai-compatible`）。
- **判定模型 decider**：默认 `local` 离线启发式即可。
- **语音转写 stt**：`windows:zh-CN` 或 `openai:…` 等。
- **实时语音 live provider**：见上。
- **API Keys**：每个服务商一栏，保存后 DPAPI 加密；也可用环境变量（`OPENAI_API_KEY`、`OPENROUTER_API_KEY`、`GEMINI_API_KEY`、`DEEPSEEK_API_KEY`、`DASHSCOPE_API_KEY`、`MOONSHOT_API_KEY`、`ZHIPU_API_KEY`、`SILICONFLOW_API_KEY`、`OPENAI_COMPATIBLE_API_KEY`）。
- 只接受 HTTPS 或本机 HTTP；URL 不能带账号密码。屏幕规划需要视觉模型（纯文本的 `deepseek-chat` 看不了图）。

## ChatGPT 计划（Codex CLI）

服务商填 `chatgpt`（模型可留空）即可用自己已登录的 Codex CLI，无需 API key。Freefall 会：
- 只在本机查找/使用你安装的 `codex`，不联网安装；
- 在 Windows 上校验可执行文件及其目录的所有者与 ACL（当前用户 / SYSTEM / Administrators / TrustedInstaller，且没有 Everyone/Users/Authenticated Users 等宽泛写权限）；
- 不读取或转发 Codex 凭据；给 Codex 的环境去掉 API key。

## 给 agent 用的 Windows 后端

```powershell
.venv\Scripts\python.exe -m freefall.cli win windows
.venv\Scripts\python.exe -m freefall.cli win observe --window notepad --out shot.jpg
.venv\Scripts\python.exe -m freefall.cli win tree --window notepad --max 40
.venv\Scripts\python.exe -m freefall.cli win act --window notepad --rid 42.9310088 --action set_value --text "hello"
```

所有命令输出单行 JSON（窗口枚举、截图、UIA 元素树、按元素/坐标点击、输入、按键、聚焦、等待，以及 `win serve` 常驻 JSON 行服务）。详见 [WINDOWS-AGENT.md](WINDOWS-AGENT.md)。

## 构建与打包

```powershell
# 免安装目录 + zip
pwsh -ExecutionPolicy Bypass -File windows\build.ps1 -Clean
# 先签 exe，让 zip 和后面的 MSI 里都是已签名 exe（自签证书或 -PfxPath / -PfxPassword）
pwsh -ExecutionPolicy Bypass -File windows\sign.ps1 -Files windows\dist\Freefall\Freefall.exe
# MSI（自动将 WiX 下载到 windows\.tools）
pwsh -ExecutionPolicy Bypass -File windows\build_msi.ps1
# 签 MSI（同时重签 exe，并把已签名 exe 重新压进 zip；-NoZipPackage 跳过）
pwsh -ExecutionPolicy Bypass -File windows\sign.ps1
```

产物在 `windows\dist\`：`Freefall\Freefall.exe`、`Freefall-Windows-x64.zip`、`Freefall-Windows-x64.msi`。自签名安装包在别的机器会显示「未知发布者」；要公开分发请换成真实代码签名证书。细节见 [windows/INSTALLER.md](windows/INSTALLER.md)。

## 测试

```powershell
.venv\Scripts\python.exe -m pytest -q tests\test_windows_desktop.py tests\test_win_desktop_session.py tests\test_win_agent.py tests\test_win_speech.py tests\test_overlay.py tests\test_windows_hotkey.py tests\test_windows_ptt.py tests\test_windows_control.py
# 需要真实桌面/麦克风（可选）：
$env:FREEFALL_WIN_LIVE='1'; .venv\Scripts\python.exe -m pytest -q tests\test_win_desktop_live.py; Remove-Item Env:FREEFALL_WIN_LIVE
```

上游的一部分测试依赖 macOS 专属假设（POSIX 权限位、`/tmp`、Swift FixtureApp、`cmd` 键），在 Windows 上会失败，不影响 Windows 版使用。GitHub Actions 的 Windows 工作流（`.github/workflows/windows.yml`）会在 PR 上跑 Windows 相关测试。

## 已知限制

- 后台输入对部分现代/自绘应用无效（见上）；PostMessage 的组合键（如 Ctrl+C）在多数应用不改变全局键态，需要组合键时请用驱动模式。
- PrintWindow 抓不到的窗口（个别 GPU 合成）在 Private 下会明确报错。
- Live 实时语音需要麦克风和对应模型 key；Qwen Omni 为实验性。
- ChatGPT 计划需要本机已安装并登录 Codex CLI。
- MSI 为自签名构建；跨机器分发需可信证书。
- STT 的 OpenAI 兼容自定义 Base URL 尚未单独支持（走服务商默认地址）。

## 目录

```
src/freefall/win/        Windows agent 后端与桌面会话（desktop.py、background.py、uia.py、screen.py、input.py、cli.py、serve.py）
windows/freefall_win/    Windows 面板（app.py、runner.py、settings.py、hotkey.py、ptt.py、overlay.py）
windows/*.ps1            安装、打包、MSI、签名脚本
tests/                   Windows 相关测试（win_agent、desktop_session、live、overlay、hotkey、ptt、…）
WINDOWS.md               完整 Windows 使用与配置说明
WINDOWS-AGENT.md         freefall win 后端文档
```

## 致谢与许可

基于 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall)，MIT License。本项目同样以 MIT License 发布（见 [LICENSE](LICENSE)）。

## Code signing policy

Free code signing provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).

- Committers and reviewers: [zyqchanel-06](https://github.com/zyqchanel-06)
- Approvers: [zyqchanel-06](https://github.com/zyqchanel-06)
- Privacy policy: [PRIVACY.md](PRIVACY.md) — this program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it.

SignPath Foundation onboarding is in progress; releases published before onboarding completes (including v0.1.0/v0.1.1) are signed with a local self-signed certificate.
