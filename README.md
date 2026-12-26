# ChatGPT Auto-Continue (macOS)

> Automatically sends `Continue` when **5-hour or weekly usage limits** recover (reset, credits added, or account switched) on the **macOS ChatGPT / Codex Desktop app**.  
> 适配 **macOS ChatGPT / Codex 桌面版** 的 **额度限额自动继续工具**，支持 **5 小时限额、周限额、定时自动化任务以及切号/加额度提前恢复**，恢复后自动发送 `Continue` 并闭环确认会话续跑。

**Language / 语言**: [English](#english-guide) | [简体中文](#中文说明)

---

<a id="english-guide"></a>
## English Guide

When the macOS ChatGPT / Codex Desktop app hits its 5-hour usage limit (`You've hit your usage limit.` / `You’re out of usage until ...`), this tool silently monitors the reset window in the background. Within seconds after the 5-hour quota actually recovers, it automatically switches back to the paused conversation, pastes and sends `Continue`, and verifies via the session transcript that the task has resumed.

### Tested Version & Compatibility (Important)

This release has been built and verified on real hardware against the following exact environment:

| Component | Verified Version / Identifier |
|---|---|
| **ChatGPT Desktop App** (`/Applications/ChatGPT.app`) | **`26.1218.51550`** (Build `48034`, also tested on `26.1218.42203`, Bundle ID: `com.openai.codex`) |
| **Bundled Codex CLI** (`CodexCLI.app`) | **`codex-cli 0.180.0-alpha.5.1`** (also tested on `0.180.0-alpha.5`) |
| **Desktop Framework** (`Codex Framework.framework`) | `159.0.8154.113` |
| **Operating System** | macOS 26.7.3 (Apple Silicon `arm64`, compatible with macOS 14+) |

> **Future Update Adaptation Checklist**: OpenAI frequently updates the ChatGPT / Codex Desktop app. If a future `ChatGPT.app` update breaks auto-continue, check these 5 integration points first:
> 1. **Bundle ID & Deep Link**: Whether `CFBundleIdentifier` is still `com.openai.codex` and thread deep links still use `codex://threads/<thread_id>`.
> 2. **Bundled CLI & Live Rate-Limit RPC**: `/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex app-server --stdio` → JSON-RPC method `account/rateLimits/read` (`ordinaryUsageAllowed`, `rateLimits.primary.usedPercent`, `windowDurationMins == 300`, `resetsAt`).
> 3. **Session Logs & SQLite Schema**: `~/.codex/state_5.sqlite` (`threads` table) and `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` (`task_complete` with `error.codex_error_info == "usage_limit_exceeded"` and `token_count` events).
> 4. **UI Accessibility Tree (`src/chatgpt_ui_helper.swift`)**: ProseMirror composer `AXTextArea` (`title/description: "Do anything"` or `"Work with Codex"`, `AXDOMClassList: ProseMirror`) and `Send` `AXButton` (`size-token-button-composer`, excluding `Start voice chat` / `Stop`).
> 5. **Thread Writer Locks**: `~/.codex/thread-writer-locks/<thread_id>.lock` (ChatGPT Desktop holds an exclusive lock on open threads, which is why UI delivery is preferred over external CLI resume).

### Key Features

- **Triple-Signal 5-Hour & Weekly Limit Detection**:
  - **Session Transcript Watcher (7-Day Lookback)**: Monitors `~/.codex/sessions/.../rollout-*.jsonl` and `~/.codex/state_5.sqlite` for `usage_limit_exceeded` across **both 5-hour and weekly limits**, including scheduled automation/heartbeat threads that hit a limit on their first request, while skipping any thread you already resumed manually.
  - **Live Official Rate-Limit RPC**: Queries `account/rateLimits/read` via ChatGPT's bundled `codex app-server --stdio` — automatically detecting 5-hour resets, weekly resets, added credits, and account switches.
  - **Multi-Thread Sequential Resume**: If multiple conversations paused on the same limit, resumes each affected thread sequentially with transcript verification.
- **Solves Desktop `thread-store conflict` Locks**:
  - External CLI tools (like `codex exec resume`) fail with `already has an active writer` while a thread is open in ChatGPT Desktop.
  - This tool opens the exact thread via `codex://threads/<thread_id>`, verifies `ChatGPT` is frontmost, **saves and restores your clipboard while pasting `Continue` via `Cmd+V`** (preventing IME/Pinyin interception), and clicks the enabled `Send` button.
  - Falls back cleanly to `codex exec resume` when ChatGPT Desktop is closed and the thread is unlocked.
- **Closed-Loop Verification & Safety Guards**:
  - Refuses to type if `ChatGPT` fails to become frontmost or if unrelated draft text exists in the composer.
  - Watches `rollout-*.jsonl` after sending to confirm a new turn (`user_message` / `task_started`) actually began, then records completion in `~/.chatgpt-auto-continue/state.json` to prevent duplicate sends.
- **Independent Auto-Start on Boot**:
  - Built as a lightweight Dock-less app `/Applications/ChatGPTAutoContinue.app` (`LSUIElement = true`) managed by macOS `LaunchAgent` — keeps working across ChatGPT restarts and Mac reboots.

### Requirements

- **macOS 14+**
- **ChatGPT Desktop App** (`/Applications/ChatGPT.app`, tested on **`26.1218.42203`**)
- **Python 3** (built-in `/usr/bin/python3`)
- **Xcode Command Line Tools** (`swiftc`, install via `xcode-select --install` if needed)

### Installation Guide

Choose either **Method 1** (let ChatGPT install it for you automatically) or **Method 2** (manual Terminal setup).

#### Method 1 (Recommended · Easiest): Send the Link to ChatGPT to Auto-Install

Copy and send the prompt below directly to your **ChatGPT / Codex Desktop app** (with Full access enabled):

```text
Please help me install this macOS ChatGPT 5-hour usage limit auto-continue tool from GitHub:
https://github.com/1772470169yang/chatgpt-auto-continue

Please follow these steps:
1. Download or git clone the repository to a clean local directory (e.g. ~/chatgpt-auto-continue) and make the scripts executable.
2. Run ./scripts/install_launchagent.sh to compile/sign /Applications/ChatGPTAutoContinue.app and install the macOS LaunchAgent (default resume message is "Continue").
3. Open macOS System Settings -> Privacy & Security -> Accessibility for me and tell me to enable ChatGPTAutoContinue.
4. Once I reply that it is enabled, run `launchctl kickstart -k "gui/$(id -u)/com.local.chatgpt-auto-continue"`, check ~/.chatgpt-auto-continue/watcher.log to confirm `axTrusted=True`, and run `./bin/chatgpt-auto-continue send-now --dry-run` to verify everything works.
```

Then simply toggle **`ChatGPTAutoContinue`** ON once in **System Settings → Privacy & Security → Accessibility** when prompted.

#### Method 2: Manual Installation in Terminal (Auto-Start on Boot)

1. **Download & Extract**
   Download **`chatgpt-auto-continue-v1.0.0.zip`** from this repository (or run `git clone https://github.com/1772470169yang/chatgpt-auto-continue.git`), then open Terminal in the project folder:
   ```bash
   cd chatgpt-auto-continue
   chmod +x bin/chatgpt-auto-continue scripts/*.sh src/chatgpt_auto_continue.py
   ```
2. **Build & Install the System LaunchAgent**
   ```bash
   # Sends "Continue" automatically when the 5-hour limit resets
   ./scripts/install_launchagent.sh

   # Or pass a custom resume message:
   # ./scripts/install_launchagent.sh "Please continue"
   ```
   This script compiles & ad-hoc signs `/Applications/ChatGPTAutoContinue.app` and installs `~/Library/LaunchAgents/com.local.chatgpt-auto-continue.plist`.
3. **Grant Accessibility Permission (One-Time Setup)**
   Open **System Settings → Privacy & Security → Accessibility**, click **`+`**, add `/Applications/ChatGPTAutoContinue.app`, and switch it **ON**. Then restart the LaunchAgent so it picks up the permission immediately:
   ```bash
   launchctl kickstart -k "gui/$(id -u)/com.local.chatgpt-auto-continue"
   tail -n 10 ~/.chatgpt-auto-continue/watcher.log
   ```
   Confirm the log shows `axTrusted=True`.

### Daily Commands

```bash
# Show watcher status, live 5h quota percentage, reset time, UI check, and limited threads
./bin/chatgpt-auto-continue status

# Safe UI dry-run check (does not type or click anything)
./bin/chatgpt-auto-continue send-now --dry-run

# Query live rate limits directly via official RPC
./bin/chatgpt-auto-continue rate-limits

# Follow live logs
tail -f ~/.chatgpt-auto-continue/watcher.log

# Run watcher manually in foreground (without LaunchAgent)
./bin/chatgpt-auto-continue watch --message "Continue"

# Watch only 5-hour limits (default watches both 5-hour and weekly limits)
./bin/chatgpt-auto-continue watch --message "Continue" --five-hour-only
```

### Testing, Troubleshooting & Uninstall

```bash
# Run unit tests
python3 tests/test_auto_continue.py

# Uninstall LaunchAgent and remove /Applications/ChatGPTAutoContinue.app
./scripts/uninstall_launchagent.sh --remove-app

# (Optional) Remove local state and logs
rm -rf ~/.chatgpt-auto-continue
```

- **`axTrusted=False` in logs**: Enable `/Applications/ChatGPTAutoContinue.app` in **System Settings → Privacy & Security → Accessibility**, then run `launchctl kickstart -k "gui/$(id -u)/com.local.chatgpt-auto-continue"`.
- **Mac asleep or locked at reset time**: Desktop UI automation requires an unlocked screen; if asleep, the watcher checks immediately upon wake and resumes once unlocked.
- **After a ChatGPT app update**: Run `./bin/chatgpt-auto-continue status` and `./bin/chatgpt-auto-continue send-now --dry-run` to pinpoint whether `rateLimitsRpc`, `uiInspect`, or `limitedThreads` changed, then refer to the compatibility checklist above.

---

<a id="中文说明"></a>
## 中文说明

当 ChatGPT 桌面版触发 5 小时使用限额（弹出 `You've hit your usage limit.` / `You’re out of usage until ...`）后，本工具会在后台静默等待额度重置，在 **5 小时额度真正恢复后的几秒内** 自动切回对应会话、填入并发送 `Continue`，并通过会话日志闭环确认任务重新启动。

### 适配版本说明（重要）

本工具当前基于以下实际环境开发并完成真机实测：

| 组件 | 已实测版本 / 标识 |
|---|---|
| **ChatGPT 桌面版** (`/Applications/ChatGPT.app`) | **`26.1218.51550`**（Build `48034`，同时兼容 `26.1218.42203`，Bundle ID: `com.openai.codex`） |
| **内置 Codex CLI** (`CodexCLI.app`) | **`codex-cli 0.180.0-alpha.5.1`**（兼容 `0.180.0-alpha.5`） |
| **桌面框架** (`Codex Framework.framework`) | `159.0.8154.113` |
| **操作系统** | macOS 26.7.3（Apple Silicon `arm64`，兼容 macOS 14+） |

> **后续版本更新适配提示**：OpenAI 经常更新 ChatGPT / Codex 桌面版客户端。如果未来升级 `ChatGPT.app` 后本工具失效，请优先对照以下 5 个依赖点做适配排查：
> 1. **应用标识与深度链接**：`CFBundleIdentifier` 是否仍为 `com.openai.codex`，会话跳转链接是否仍为 `codex://threads/<thread_id>`。
> 2. **内置 CLI 路径与实时额度 RPC**：`/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex app-server --stdio` 的 `account/rateLimits/read` 方法及返回字段（`ordinaryUsageAllowed`、`rateLimits.primary.usedPercent`、`windowDurationMins == 300`、`resetsAt`）。
> 3. **会话日志与数据库结构**：`~/.codex/state_5.sqlite`（`threads` 表）与 `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` 中的 `task_complete`（`error.codex_error_info == "usage_limit_exceeded"`）及 `token_count` 事件格式。
> 4. **前端 UI 无障碍节点（`src/chatgpt_ui_helper.swift`）**：输入框 `AXTextArea`（当前为 `ProseMirror`，`title/description: "Do anything"` 或 `"Work with Codex"`）以及发送按钮 `AXButton`（当前 `title/description: "Send"` / `size-token-button-composer`，空输入框时会切换为 `Start voice chat`）。
> 5. **线程写锁机制**：`~/.codex/thread-writer-locks/<thread_id>.lock`（桌面端打开会话时会持有排他锁，故优先走桌面 UI 发送）。

### 核心特性

- **三路精准检测 5 小时 & 周限额**：
  - **官方会话日志（7 天回溯）**：监听 `~/.codex/sessions/.../rollout-*.jsonl` 与 `~/.codex/state_5.sqlite`，同时覆盖 **5 小时限额与周限额**（含首轮即触发限额的定时自动化任务如每日检查群消息），且不会对已手动继续的会话重复发送。
  - **官方实时额度 RPC**：调用随 `ChatGPT.app` 内置的 `codex app-server --stdio` 的 `account/rateLimits/read` 接口，自动识别 5 小时重置、周额度重置、加购额度及切换账号带来的额度恢复。
  - **多会话顺序续跑**：若多个会话因同一限额暂停，额度恢复后会依次切回每个会话发送 `Continue` 并逐个闭环校验。
- **彻底解决桌面端线程锁冲突（`thread-store conflict`）**：
  - ChatGPT 桌面版打开会话时会锁定 `~/.codex/thread-writer-locks/<thread_id>.lock`，外部 CLI（如 `codex exec resume`）无法直接接管。
  - 本工具优先通过官方深度链接 `codex://threads/<thread_id>` 定位原会话并激活窗口，**保存并恢复剪贴板后通过 `Cmd+V` 粘贴 `Continue`（避免中文输入法拦截英文按键）**，再点击启用的发送按钮。
  - 若 ChatGPT 桌面端未运行且线程未加锁，自动回退到 `codex exec resume`。
- **闭环校验 + 严格防误触**：
  - 发送前强制校验 `ChatGPT` 确为当前前台窗口，防止误输入到其他应用；若输入框已有未发送草稿则默认中止，不覆盖用户输入。
  - 发送后持续核验 `rollout-*.jsonl` 是否真正产生新回合（`user_message` / `task_started`），确认后持久化到 `~/.chatgpt-auto-continue/state.json`，绝不重复发送。
- **独立系统级自启**：
  - 封装为无 Dock 图标的轻量应用 `/Applications/ChatGPTAutoContinue.app`（`LSUIElement = true`），配合 macOS `LaunchAgent`，**无论重启 ChatGPT 还是关机重启电脑都会自动在后台运行**。

### 环境要求

- **macOS 14+**
- **ChatGPT 桌面版**（`/Applications/ChatGPT.app`，已实测版本 **`26.1218.42203`**）
- **Python 3**（macOS 自带 `/usr/bin/python3`）
- **Xcode Command Line Tools**（用于编译原生 Swift 辅助工具 `swiftc`，如未安装可执行 `xcode-select --install`）

### 安装教程

提供两种安装方式，推荐直接使用 **教程一** 让 ChatGPT 桌面版自动帮你装好，也可以按 **教程二** 在终端手动安装。

#### 教程一（推荐 · 最省事）：发链接给 ChatGPT 让它帮你装

直接把下面这段话复制发给你的 **ChatGPT / Codex 桌面版**（开启 Full access 权限即可）：

```text
请帮我安装这个仓库里的 macOS ChatGPT 5 小时限额自动继续工具：
https://github.com/1772470169yang/chatgpt-auto-continue

步骤要求：
1. 下载或 git clone 到本机合适目录（例如 ~/chatgpt-auto-continue），赋予脚本执行权限；
2. 运行 ./scripts/install_launchagent.sh 构建签名 /Applications/ChatGPTAutoContinue.app 并安装开机自启 LaunchAgent（默认恢复后自动发送 "Continue"，如我需要中文可改为 "继续"）；
3. 帮我直接打开 macOS「系统设置 → 隐私与安全性 → 辅助功能」页面，告诉我如何勾选 ChatGPTAutoContinue；
4. 等我勾选好并回复你后，执行 launchctl kickstart -k "gui/$(id -u)/com.local.chatgpt-auto-continue" 重启服务，并检查 ~/.chatgpt-auto-continue/watcher.log 确认 axTrusted=True 以及运行 ./bin/chatgpt-auto-continue send-now --dry-run 验证正常。
```

按 ChatGPT 的提示在「**系统设置 → 隐私与安全性 → 辅助功能**」勾选一次 **`ChatGPTAutoContinue`** 即可完成全部配置。

#### 教程二：手动在终端安装（开机自动启动）

1. **下载并解压**
   点击本仓库中的 **`chatgpt-auto-continue-v1.0.0.zip`** 直接下载（或 `git clone https://github.com/1772470169yang/chatgpt-auto-continue.git`），解压后在「终端（Terminal）」进入项目目录：
   ```bash
   cd chatgpt-auto-continue
   chmod +x bin/chatgpt-auto-continue scripts/*.sh src/chatgpt_auto_continue.py
   ```
2. **一键构建并安装系统级自启服务**
   ```bash
   # 默认在 5 小时额度恢复后自动发送 "Continue"
   ./scripts/install_launchagent.sh

   # 如需改为发送中文 "继续"，可传入自定义消息：
   # ./scripts/install_launchagent.sh "继续"
   ```
   该脚本会自动编译并本地签名 `/Applications/ChatGPTAutoContinue.app`，并安装开机自启服务 `~/Library/LaunchAgents/com.local.chatgpt-auto-continue.plist`。
3. **授予一次「辅助功能」权限（必做）**
   打开 **系统设置 → 隐私与安全性 → 辅助功能**，点击左下角 **`+`**，选择 `/Applications/ChatGPTAutoContinue.app` 并打开开关。授权后重启一次服务使其立即生效：
   ```bash
   launchctl kickstart -k "gui/$(id -u)/com.local.chatgpt-auto-continue"
   tail -n 10 ~/.chatgpt-auto-continue/watcher.log
   ```
   看到日志显示 `axTrusted=True` 即配置完成。

### 日常使用命令

```bash
# 查看当前运行状态、5小时额度百分比、重置时间、UI识别状态与受限会话
./bin/chatgpt-auto-continue status

# 仅做 UI 干跑检测（不会输入文字，也不会点击发送）
./bin/chatgpt-auto-continue send-now --dry-run

# 查看官方实时额度 RPC 返回
./bin/chatgpt-auto-continue rate-limits

# 查看实时运行日志
tail -f ~/.chatgpt-auto-continue/watcher.log

# 手动在前台运行监控（不使用 LaunchAgent 时）
./bin/chatgpt-auto-continue watch --message "Continue"

# 如只需监听 5 小时限额（默认同时监听 5 小时与周限额）
./bin/chatgpt-auto-continue watch --message "Continue" --five-hour-only
```

### 测试、排查与卸载

```bash
# 运行自动化单元测试
python3 tests/test_auto_continue.py

# 卸载开机自启并同时删除 /Applications/ChatGPTAutoContinue.app
./scripts/uninstall_launchagent.sh --remove-app

# （可选）清理本地运行日志与状态文件
rm -rf ~/.chatgpt-auto-continue
```

- **日志提示 `axTrusted=False`**：在「系统设置 → 隐私与安全性 → 辅助功能」勾选 `/Applications/ChatGPTAutoContinue.app`，再执行 `launchctl kickstart -k "gui/$(id -u)/com.local.chatgpt-auto-continue"`。
- **到达重置时间时电脑锁屏/休眠**：桌面 UI 自动化需要亮屏且未锁屏；若电脑休眠，唤醒后会立即检测额度是否已恢复并尝试续跑。
- **ChatGPT 新版本不兼容排查**：运行 `./bin/chatgpt-auto-continue status` 和 `./bin/chatgpt-auto-continue send-now --dry-run`，确认是 `rateLimitsRpc`、`uiInspect` 还是 `limitedThreads` 发生变化，再对照上方「适配版本说明」更新对应模块。

---

## Project Structure / 目录结构

```text
chatgpt-auto-continue/
├── README.md                        # Bilingual docs & compatibility notes / 中英双语说明与版本适配文档
├── LICENSE                          # MIT License / MIT 开源协议
├── chatgpt-auto-continue-v1.0.0.zip # Ready-to-download source archive / 一键下载源码压缩包
├── bin/
│   └── chatgpt-auto-continue        # CLI entrypoint / CLI 快捷入口
├── src/
│   ├── chatgpt_auto_continue.py     # Main watcher (logs + RPC + verification) / 主监控脚本
│   └── chatgpt_ui_helper.swift      # Native Swift AXUIElement helper & daemon / 原生 Swift 无障碍辅助工具
├── scripts/
│   ├── build_app.sh                 # Build & sign /Applications/ChatGPTAutoContinue.app
│   ├── install_launchagent.sh       # Install & start LaunchAgent / 安装系统级自启
│   └── uninstall_launchagent.sh     # Uninstall LaunchAgent (--remove-app) / 卸载服务
└── tests/
    └── test_auto_continue.py        # Automated unit tests / 单元测试套件
```

## License

MIT
