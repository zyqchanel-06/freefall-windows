# Freefall for Windows：给 agent 用的后端（`freefall win`）

Windows 上的 Freefall brain 原来只有两条路：整屏截图（mss）和 SendInput 注入（动真实鼠标键盘、只作用于前台窗口），没有窗口概念，也没有元素。对 LLM agent 来说，这等于「蒙着眼睛猜坐标」。

`freefall win` 是一个专门的 **Windows agent 后端**：按窗口观察（不是整屏）、用 UI Automation 拿带 id 的元素树、按元素执行动作（不移动指针）、必要时才退化到真实的鼠标键盘。所有命令输出一行 JSON，方便 agent 直接解析。

## 快速上手

```powershell
# 列出当前窗口
.venv\Scripts\python.exe -m freefall.cli win windows

# 一次看全一个窗口：截图 + 元素树
.venv\Scripts\python.exe -m freefall.cli win observe --window notepad --out shot.jpg

# 按元素设置文本（UIA ValuePattern，不移动指针、不抢焦点）
.venv\Scripts\python.exe -m freefall.cli win act --window notepad --rid 42.9310088 --action set_value --text "hello"

# 按元素点击（有 invoke 就用 invoke，否则前台点击元素中心）
.venv\Scripts\python.exe -m freefall.cli win act --window notepad --rid 42.5780098 --action click

# 等结果出现
.venv\Scripts\python.exe -m freefall.cli win wait --window notepad --name "applied hello" --timeout 5
```

## 命令

所有命令：`--window/-w` 指定目标（标题子串 / 可执行文件名 / `hwnd:N` / `pid:N`），省略时默认取**前台窗口**；输出一个 JSON 对象；成功退出码 0，失败 `{"ok": false, "error": "..."}` 退出码 1。

| 命令 | 作用 |
|---|---|
| `windows [--all]` | 顶层窗口列表（z 序，含 `hwnd/pid/exe/title/class/rect/client/visible/minimized/foreground/enabled`） |
| `info` | 单个窗口的上述信息 |
| `shot [--screen] [--out P] [--max-edge N] [--source auto\|print\|screen]` | 截图（窗口或整屏）。`auto`：PrintWindow 打不出内容（GPU 窗口全黑）时自动退回屏幕抓取 |
| `tree [--max N] [--depth D] [--all] [--no-actions]` | UI Automation 元素树 |
| `observe [--out P] [--max N] [--depth D]` | 一次调用返回 `window + shot + elements` |
| `act --rid R \| --i N --action A [--text T]` | 对元素执行 UIA 动作：`invoke / toggle / select / expand / collapse / set_value / scroll_into_view / focus`，或 `--action click`（有 invoke 用 invoke，否则前台点到元素中心） |
| `click --x X --y Y [--button left/right/middle] [--count N] [--how auto\|foreground\|background]` | 按**窗口像素**点击 |
| `type --text T [--text-file F] [--rid R] [--how ...]` | 输入文本（`--rid` 指定输入框元素） |
| `key --keys "ctrl+a" [--rid R] [--how ...]` | 按键组合（`ctrl/control`、`alt/option`、`win/cmd`、`enter/return` 等别名都认） |
| `focus` | 把窗口带到前台（最小化会先还原） |
| `wait [--rid R] [--name S] [--role R] [--gone] [--timeout 10]` | 轮询直到某个元素出现（`--gone`：消失） |
| `serve` | 常驻 JSON-over-stdio 服务：每行一条请求/应答，复用 UI Automation 客户端和上一棵元素树 |

## 常驻服务：`freefall win serve`

```powershell
.venv\Scripts\python.exe -m freefall.cli win serve
```

stdin 每行一条请求，stdout 每行一条应答；键就是命令行的参数名（`--max-edge` → `max_edge`，布尔参数写 `true`），`id` 原样回显，坏请求只回一条 `{"ok": false, ...}` 不会退出。

```json
{"id": 1, "cmd": "observe", "window": "计算器", "max": 300}
{"id": 2, "cmd": "act", "window": "计算器", "rid": "42.4131580.4.64", "action": "invoke"}
{"id": 3, "cmd": "wait", "window": "计算器", "name": "显示为 15", "timeout": 3}
```

常驻进程只初始化一次 UI Automation，并记住每个窗口上一棵元素树：`act --rid/--i` 优先用缓存里的活元素（失效时自动重读树重试一次）。实测同样做 5 步计算器按钮：一次性调用每条约 500 ms，`serve` 里 `act` 36–74 ms、`wait` 约 100 ms、`windows` 25 ms。

## UWP（商店）应用的归属

计算器、设置这类应用画在 `ApplicationFrameHost.exe` 的 `ApplicationFrameWindow` 里。`windows` 现在把这种窗口归给它自己的进程（`pid`/`exe` 是 `CalculatorApp.exe`，`--window CalculatorApp` 能找到），并给出 `ax_root`（内层 `CoreWindow` 句柄），`tree`/`observe` 从那里开始读；应用挂起、没有 CoreWindow 时保持归 `ApplicationFrameHost.exe`（和 Rust 客户端 `wnd.rs` 的规则一致）。

## JSON 里的元素

```json
{"i": 3, "rid": "42.9310088", "role": "document", "name": "文本编辑器", "value": "hello",
 "enabled": true, "rect": [6, 75, 923, 772], "actions": ["set_value", "focus"], "depth": 2}
```

- `rid`：UI Automation **RuntimeId**。元素存在期间稳定，跨命令可用；`act/type/key --rid` 就是用它。
- `i`：本次返回列表里的序号（从 1 起），只对刚读到的这棵树有效，方便人看；树变了要重新读。
- `role`：`button / edit / document / text / tabitem / menuitem / listitem / window / pane / …`（UIA ControlType）。
- `rect`：**窗口像素**（`[x, y, w, h]`，相对窗口外框左上角，和窗口截图的像素一致；缩放截图见 `shot.scale`）。
- `actions`：该元素当前支持的动作（`invoke/toggle/select/expand/set_value/scroll_into_view/focus`）。
- `value`：只对 `edit/document/combobox/spinner` 读取（密码框不读，标记 `password: true`）。
- `aid`：AutomationId（应用自己起的名字，比如 `Input`、`Apply`），有才出现。

## 三种「怎么动」

`click --how` / `type --how` / `key --how`：

| 方式 | 做什么 | 什么时候用 |
|---|---|---|
| `auto`（默认） | 激活窗口 → SendInput（真实指针、真实键盘） | 最通用、最可靠 |
| `foreground` | 同 `auto` | 和 `auto` 等价 |
| `background` | PostMessage 到窗口，不移动指针、不抢焦点 | 需要静默操作时；经典 Win32 控件（编辑框、按钮）有效，现代应用（Chrome、WinUI、Electron）可能忽略，此时换 `foreground` |

优先用 `act`（UIA 模式）：不移动指针、不抢焦点、不受遮挡影响。UIA 没辙（自绘控件、画布、游戏）才退到 `click`/`type`/`key`。

## agent 的典型循环

1. `win windows` 找到目标（或直接 `--window <exe>`）。
2. `win observe --window X --out shot.jpg` → 读 JSON（元素表）+ 看图（截图）。
3. 决定动作：
   - 有元素且有对应 `actions` → `win act --rid ... --action invoke/set_value/...`；
   - 没有元素或需要精确点击 → `win click --x --y`（窗口像素）。
4. `win wait --name "期望出现的东西"`（或 `--gone`）等结果。
5. 再 `observe` 确认，然后继续或结束。

## Python 里直接用

```python
from freefall.win.windows import find_window
from freefall.win.uia import automation
from freefall.win.screen import capture

w = find_window("notepad")
els = automation().elements(w)                 # list[Element]，每个都有 .rid/.role/.name/.rect/.actions
edit = next(e for e in els if e.role == "document")
automation().act(edit, "set_value", "hello")   # UIA ValuePattern
shot = capture(w)                              # Shot(jpeg=..., width=..., height=..., scale=..., origin=...)
```

## 实现在哪

| 文件 | 内容 |
|---|---|
| `src/freefall/win/windows.py` | 窗口枚举、`find_window`、焦点激活、`from_hwnd`、虚拟屏尺寸（ctypes，无新依赖） |
| `src/freefall/win/screen.py` | 窗口/整屏截图：`PrintWindow(PW_RENDERFULLCONTENT)` + 空白检测回退 mss |
| `src/freefall/win/uia.py` | UI Automation（comtypes）：控制视图遍历、运行时 id、模式动作 |
| `src/freefall/win/input.py` | 前台 SendInput / 后台 PostMessage（点击、WM_CHAR、按键） |
| `src/freefall/win/cli.py` | `freefall win ...` 的命令行与 JSON 输出 |

依赖：`comtypes`（在 `freefall[windows]` 里）。UIA 不需要管理员权限；目标窗口以管理员身份运行时，普通权限的进程读不到它的 UIA，这是 Windows 的 UIPI 限制。

## 已知边界

- UIA 树由应用提供：自绘界面（画布、游戏、部分 Electron 页面）元素很少或没有 → 用截图 + `click`。
- 后台 `PostMessage` 对现代应用常常无效（它们用直接输入队列）；`type --how background` 往顶层窗口发 WM_CHAR 也只对真正的编辑控件有效，记得带 `--rid` 指到输入框。
- `PrintWindow` 对硬件加速窗口可能返回全黑：`--source auto` 会自动改成抓屏幕矩形；若窗口被遮挡，抓到的就是遮挡物，先 `focus` 或 `--source print` 试试。
- 每个 `freefall win` 调用是独立进程（重新初始化 COM、重读 UIA 树，通常几十毫秒）；元素 id 用 `rid` 跨调用保持有效，不要用 `--i`。