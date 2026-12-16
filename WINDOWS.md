# Freefall for Windows

这是 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) 的 **Windows 桌面版**：一个说一句话就能指、能点、能打字的屏幕代理。底下跑的是同一套 Freefall brain，上面是一个原生 Windows 面板（托盘图标 + 全局热键 + 输入框 + 日志）。

Windows 版在原版 brain 的基础上补齐了桌面端功能：

| 功能 | 状态 |
|---|---|
| **四种模式**：Dry-run / 后台 Background / 驱动 Drive / Guide | ✅ 面板可选 |
| **后台模式**（UI Automation + PostMessage，指针不动） | ✅ |
| **Private 模式**（只抓、只操作一个应用窗口） | ✅ 面板「选择应用…」 |
| **Guide 模式 + 屏幕伴随光标 overlay**（point / circle / arrow / highlight） | ✅ |
| **Live 实时语音**（Gemini Live / OpenAI Realtime / Qwen） | ✅ 面板「启动实时语音」 |
| **后台元素表**（`press #N` / `type #N` / `focus #N`）+ 输入反馈 | ✅ PR #1 合并 |
| **按住 Ctrl+Alt+空格 说话**（松开即发送） | ✅ 勾选语音后生效 |
| **ChatGPT 计划（Codex CLI）** | ✅ Windows 文件所有权校验（见下文） |
| **MSI 安装包 + 代码签名脚本** | ✅ 见 windows/INSTALLER.md |
| **Windows agent 后端** `freefall win`（JSON 输出） | ✅ 见 WINDOWS-AGENT.md |
| **自定义接口地址 / Key / 国产模型** | ✅ 面板设置 |
| **离线中文语音识别**（System.Speech，免 key） | ✅ |

## 安装

**直接使用（推荐）**：到 [Releases](https://github.com/zyqchanel-06/freefall-windows/releases) 下载：

- `Freefall-Windows-x64.msi` —— 按用户安装（不需要管理员），自带开始菜单和桌面快捷方式、可在「应用和功能」里卸载。当前构建使用自签名证书，Windows 可能显示「未知发布者」；详情见 [windows/INSTALLER.md](windows/INSTALLER.md)。
- `Freefall-Windows-x64.zip` —— 解压后运行 `Freefall\Freefall.exe`。

**从源码安装**：需要 Windows 10/11 x64 和 Python 3.11+。

```powershell
pwsh -ExecutionPolicy Bypass -File windows\install.ps1 -Voice
```

脚本会建 `.venv`、安装 `freefall[windows,voice,dev]`（托盘、麦克风依赖）、在桌面和开始菜单建快捷方式。然后：

```powershell
.venv\Scripts\python.exe -m freefall.cli doctor
.venv\Scripts\pythonw.exe windows\run_freefall.pyw
```

## 面板怎么用

1. 输入请求（如「打开记事本，输入 hello」），选模式，点 **Go** 或回车。
2. **Dry-run**：只规划、只显示将要执行的鼠标键盘事件，什么都不注入（默认，最安全）。
3. **后台 · 指针不动**：先点「选择应用…」选目标窗口。规划模型会拿到该窗口的 **UI Automation 元素表**，可用 `press #N` / `type #N "文本"` / `focus #N` 直接操作控件（执行前重新读取元素并校验窗口/元素未变化，Private 窗口变化会拒绝动作并等待新帧）；坐标点击优先交给 UI Automation 元素（Invoke / Toggle / SelectionItem / ExpandCollapse），其余输入以 PostMessage 发给窗口；真实指针不动，也不主动抢前台。PostMessage 被拒绝会明确报错，动作后目标窗口没有可见变化时日志会提示改用「驱动」。
4. **驱动 · 真鼠标键盘**：与 macOS 的 Drive 对应，真实 SendInput。运行前有确认框；运行中 **1 秒内按两次 Esc** 或点 **停止** 可中断。Private 时每个动作前先把目标窗口提到前台。
5. **Guide · 指给你看**：模型只输出 `point` / `circle` / `arrow` / `highlight` / `clear` 等可视线索，绝不操作；屏幕上的透明伴随光标会飞过去并显示标签。支持同一面板会话内的追问（最多保留 6 轮问答）。
6. **Private**：勾选后点「选择应用…」选一个窗口；抓屏改用 PrintWindow 只取该窗口，输入也限制在该窗口里（后台不会给别的窗口发消息，驱动会先聚焦它）。PrintWindow 拿不到画面的 GPU 窗口会直接报错，不会回退到整屏。
7. **按住 Ctrl+Alt+空格 说话**：勾选「按住 Ctrl+Alt+空格 说话」后，按住录音、松开自动转写并发送（默认 `windows:zh-CN` 离线识别，免 key）。没勾选时这个热键仍是呼出/隐藏面板。Live 运行中热键不触发说话。
8. **启动实时语音**：用设置里的 Live 模型持续听、看屏幕（1 fps 左右）并调用 `act / find / check / say / task` 工具；语音会从扬声器播放（建议戴耳机避免回声）。再点一次（或停止）结束。Live 期间 **Esc×2 急停**保持有效；同一时间只允许一个 Live 动作或一个委托任务（并行请求会返回 busy）。
9. 点窗口 × 收进托盘；托盘菜单：显示面板 / 停止任务 / 退出。
10. 没有 API key 时可以点 **Demo**（`fake:demo` 离线脚本模型，只在 Dry-run / Guide 可用）。

### 模式对照

| 模式 | 抓屏 | 如何操作 | 模型 key |
|---|---|---|---|
| Dry-run | 整屏或 Private 窗口 | 不注入，只打印计划 | 即时命令不需要 |
| 后台 Background | 整屏（选定目标窗口；Private 时只抓该窗口） | UIA 模式 + PostMessage | 需要 |
| 驱动 Drive | 整屏；Private 只抓目标窗口 | SendInput（Private 先聚焦） | 需要 |
| Guide | 整屏或 Private 窗口 | 只画 overlay，绝不注入 | 需要 |

> 后台模式对 Win32 经典控件（编辑框、按钮、标准对话框）效果好；Chrome / Electron / 游戏等自绘或 DirectInput 程序可能忽略 PostMessage 输入，这时请换「驱动」模式。

## 模型与密钥（可自定义）

点右上角 ⚙ 设置：

- **规划模型** = 服务商 + 模型 id，例如 `openrouter:google/gemini-3.1-flash-lite`、`openai:gpt-6-luna`、`deepseek:deepseek-chat`；**Base URL** 留空用默认，也可填自己的中转/本地地址；**判定模型**（decider）默认 `local` 离线启发式即可；**stt** 语音转写；**live provider** 实时语音；**overlay** 开关（屏幕标注）。
- 内置 OpenAI 兼容服务商：`openrouter`、`openai`、`anthropic`、`gemini`、`deepseek`、`dashscope`（qwen）、`moonshot`（kimi）、`zhipu`（glm）、`siliconflow`，以及本地 `ollama` / `lmstudio` / `vllm`；任何其他 OpenAI 风格接口用 `openai-compatible` + Base URL + 模型 id。
- API key 粘贴后保存在 `%APPDATA%\Freefall\keys.dpapi.json`，Windows **DPAPI**（当前用户）加密，只有当前 Windows 用户能解密。明文只在本进程环境变量里短暂存在，不写日志、不进命令行。
- 也可以不走界面，直接设环境变量（`OPENAI_API_KEY`、`OPENROUTER_API_KEY`、`DEEPSEEK_API_KEY`、`DASHSCOPE_API_KEY`、`MOONSHOT_API_KEY`、`ZHIPU_API_KEY`、`SILICONFLOW_API_KEY`、`OPENAI_COMPATIBLE_API_KEY` 等）。
- 地址校验：只接受 HTTPS，或指向本机的 HTTP；URL 里不能带账号密码。
- 屏幕规划需要视觉模型；`deepseek-chat` 等纯文本模型看不了图。推荐 `dashscope:qwen-vl-max`、`zhipu:glm-4v-plus`、`moonshot:kimi-latest`、`siliconflow:Qwen/Qwen2.5-VL-72B-Instruct` 等。

### Live 实时语音模型

- `gemini-live:gemini-4-live`（默认，需要 Gemini key）
- `openai-realtime:gpt-realtime-2.1`（需要 OpenAI key，可加感知）
- `qwen:qwen3.8-omni-flash-realtime`（通义，实验性，上游未对真实 API 验证）

Windows 桌面版还给 Live 提供了 **UI Automation 候选表**（替代 macOS 的 AX 服务）：模型说「点搜索框」时，先拿目标窗口的 UIA 元素树做匹配；没有配置 grounder 也能解析目标名。

### ChatGPT 计划（Codex CLI）

设置里服务商填 `chatgpt` 并留空模型（或 `chatgpt:<model>`）即可用自己已登录的 Codex CLI（`codex login`）。Freefall 会校验 Codex 可执行文件及其所在目录的 **Windows 原生所有权/ACL**（所有者必须是当前用户 / SYSTEM / Administrators / TrustedInstaller，且没有 Everyone / Users / Authenticated Users 等宽泛主体的写权限），找不到可信 CLI 就不运行。它不会读取或转发 Codex 凭据，也不会联网安装 Codex。

## 安全

- 每个命令都过 SafetyGate：硬拒绝规则、危险组合确认、风险模型评分；后台/驱动模式下不可逆操作（发送、删除、付款、凭据）一律先问。
- 驱动 / 后台模式运行中，输入监听钩子（WH_KEYBOARD_LL / WH_MOUSE_LL）生效，**1 秒内两次 Esc** 触发急停并释放按住的键/鼠标键。
- Private 模式不会回退到整屏抓取，也不会向目标窗口以外的窗口发送后台消息。
- Guide 模式只画标注，任何操作类命令都会被状态机拒绝。
- 屏幕帧、模型请求只发给你选择的模型服务商；本地模型 / `windows:zh-CN` 语音识别不需要联网。日志位于 `%APPDATA%\Freefall\runs\`（含截图摘要，按需清理）。

## 给 agent 用的 Windows 后端

`freefall win <command>` 输出单行 JSON：窗口枚举/截图/UI Automation 元素树/按元素动作/按坐标操作/等待/常驻 JSON 服务。详见 [WINDOWS-AGENT.md](WINDOWS-AGENT.md)。

```powershell
.venv\Scripts\python.exe -m freefall.cli win windows
.venv\Scripts\python.exe -m freefall.cli win observe --window notepad --out shot.jpg
.venv\Scripts\python.exe -m freefall.cli win act --window notepad --rid 42.9310088 --action set_value --text "hello"
```

## 命令行

```powershell
.venv\Scripts\python.exe -m freefall.cli doctor
.venv\Scripts\python.exe -m freefall.cli run --provider fake:demo --decider local --text "show me a dry run"
.venv\Scripts\python.exe -m freefall.cli run --live --yes-live --provider openai:<model> --text "..."
.venv\Scripts\python.exe -m freefall.cli serve
.venv\Scripts\python.exe -m freefall.cli mcp --http 127.0.0.1:8766
```

## 重新打包（exe / zip / MSI / 签名）

```powershell
pwsh -ExecutionPolicy Bypass -File windows\build.ps1 -Clean
pwsh -ExecutionPolicy Bypass -File windows\sign.ps1 -Files windows\dist\Freefall\Freefall.exe
pwsh -ExecutionPolicy Bypass -File windows\build_msi.ps1
pwsh -ExecutionPolicy Bypass -File windows\sign.ps1
```

- `build.ps1` 用 PyInstaller 打包 `windows\dist\Freefall\Freefall.exe`（onedir）。
- `build_msi.ps1` 生成 `windows\dist\Freefall-Windows-x64.msi`（按用户安装，含快捷方式；必要时自动下载 WiX 到 `windows\.tools`）。
- `sign.ps1` 用代码签名证书签 exe 和 MSI；没有证书时创建/复用当前用户的自签证书 `CN=Freefall Local Build`。自签名只在本机受信，其他机器会显示未知发布者；真实证书用 `-PfxPath` / `-PfxPassword` 传入。详见 [windows/INSTALLER.md](windows/INSTALLER.md)。
- `sign.ps1` 签完后若 zip 已存在会自动重压它（调用 `windows/package.ps1`），保证免安装包里是已签名的 `Freefall.exe`；`-NoZipPackage` 跳过。要 MSI 里也是已签 exe，先签 exe 再构建 MSI。

## 测试

```powershell
.venv\Scripts\python.exe -m pytest -q tests\test_windows_desktop.py tests\test_win_desktop_session.py tests\test_win_agent.py tests\test_win_speech.py tests\test_windows_control.py tests\test_overlay.py tests\test_windows_hotkey.py tests\test_windows_ptt.py
# 真桌面/真麦克风测试（可选）：
$env:FREEFALL_WIN_LIVE='1'; .venv\Scripts\python.exe -m pytest -q tests\test_win_desktop_live.py; Remove-Item Env:FREEFALL_WIN_LIVE
```

部分上游测试是 macOS 专属假设（POSIX 权限位、`/tmp`、Swift FixtureApp、`cmd` 快捷键），在 Windows 上仍会失败，不影响 Windows 版使用。

## 已知限制

- 后台模式依赖目标程序的窗口消息/UIA 支持；部分现代应用只认真实输入，需换「驱动」。PostMessage 投递的 Ctrl+C 之类组合键不会更新异步键态，多数应用不会按组合键处理。
- Private 的 PrintWindow 抓不到的画面（个别 GPU 合成窗口）会报错，不静默抓整屏。
- Guide 的 overlay 需要 Windows DWM 透明色支持（Windows 10/11 均可）；覆盖整个虚拟桌面，显示器热插拔或分辨率变化时会自动重建。
- Live 实时语音需要麦克风；没有音频设备时仍可用文本交互。无 API key 时 Live 无法连接真实模型（测试用 `fake:fixture`）。
- ChatGPT 计划要求本机已安装并登录 Codex CLI；Windows 上支持 .exe / .cmd / .bat 启动器。
- MSI 为自签名构建：本机可验证签名，分发到其他机器需要用户信任证书或换真实代码签名证书。
- `openai-compatible` 的 Base URL 与 key 只在规划模型上验证；STT 的 OpenAI 兼容地址目前走该服务商默认值。

## 目录

```
windows/
  freefall_win/
    app.py          面板窗口（tkinter）+ 托盘 + 热键 + 设置对话框
    runner.py       工作线程内跑 DesktopSession（任务 / Live），取消 = 干净停止
    settings.py     settings.json + DPAPI 密钥存储
    hotkey.py       WH_KEYBOARD_LL 监听 Ctrl+Alt+Space（按下/松开）
    ptt.py          按住说话录音 + STT 调用
    overlay.py      透明、鼠标穿透、置顶的伴随光标/标注 overlay
    diagnostics.py  崩溃堆栈写入 %APPDATA%\Freefall\panel.log
  run_freefall.pyw  从源码启动
  install.ps1       建 venv、装依赖、建快捷方式
  build.ps1         PyInstaller 打包 Freefall.exe
  build_msi.ps1     生成 MSI（WiX，自动下载到 .tools）
  sign.ps1          签名 exe 与 MSI（自签或 PFX）
  installer/        MSI 构建辅助
  Freefall.cmd      双击启动器
  assets/           图标（freefall.ico / freefall-tray.png）
src/freefall/win/
  desktop.py        DesktopSession：四种模式、Private 抓取、overlay 指令、Live 接入、UIA 候选表
  background.py     后台输入（UIA / PostMessage，指针不动）
  windows.py        窗口枚举/查找/前台激活/虚拟屏
  screen.py         窗口/全屏截图（PrintWindow + mss 回退，Private 不回退）
  uia.py            UI Automation 元素树与动作
  input.py          前台 SendInput / 后台 PostMessage
  cli.py / serve.py  freefall win 命令行与 JSON 行服务
```

## 致谢与许可

基于 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall)（MIT License）。本项目同样以 MIT License 发布，见 [LICENSE](LICENSE)。

Windows 版仓库：<https://github.com/zyqchanel-06/freefall-windows>
