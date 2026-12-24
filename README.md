# ChatGPT Auto-Continue (macOS)

适配 **macOS ChatGPT / Codex 桌面版** 的 **5 小时限额自动继续工具**。

当 ChatGPT 桌面版触发 5 小时使用限额（弹出 `You've hit your usage limit.` / `You’re out of usage until ...`）后，本工具会在后台静默等待额度重置，在 **5 小时额度真正恢复后的几秒内** 自动切回对应会话、填入并发送 `Continue`，并通过会话日志闭环确认任务重新启动。

---

## 适配版本说明（重要）

本工具当前基于以下实际环境开发并完成真机实测：

| 组件 | 已实测版本 / 标识 |
|---|---|
| **ChatGPT 桌面版** (`/Applications/ChatGPT.app`) | **`26.1218.42203`**（Build `47485`，Bundle ID: `com.openai.codex`） |
| **内置 Codex CLI** (`CodexCLI.app`) | **`codex-cli 0.180.0-alpha.5`** |
| **桌面框架** (`Codex Framework.framework`) | `159.0.8154.113` |
| **操作系统** | macOS 26.7.3 (Apple Silicon `arm64`，兼容 macOS 14+) |

> **后续版本更新适配提示**：OpenAI 经常更新 ChatGPT / Codex 桌面版客户端。如果未来升级 `ChatGPT.app` 后本工具失效，请优先对照以下 5 个依赖点做适配排查：
> 1. **应用标识与深度链接**：`CFBundleIdentifier` 是否仍为 `com.openai.codex`，会话跳转链接是否仍为 `codex://threads/<thread_id>`。
> 2. **内置 CLI 路径与实时额度 RPC**：`/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex app-server --stdio` 的 `account/rateLimits/read` 方法及返回字段（`ordinaryUsageAllowed`、`rateLimits.primary.usedPercent`、`windowDurationMins == 300`、`resetsAt`）。
> 3. **会话日志与数据库结构**：`~/.codex/state_5.sqlite`（`threads` 表）与 `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` 中的 `task_complete`（`error.codex_error_info == "usage_limit_exceeded"`）及 `token_count` 事件格式。
> 4. **前端 UI 无障碍节点（`src/chatgpt_ui_helper.swift`）**：输入框 `AXTextArea`（当前为 `ProseMirror`，`title/description: "Work with Codex"`）以及发送按钮 `AXButton`（当前 `title/description: "Send"` / `size-token-button-composer`，空输入框时会切换为 `Start voice chat`）。
> 5. **线程写锁机制**：`~/.codex/thread-writer-locks/<thread_id>.lock`（桌面端打开会话时会持有排他锁，故优先走桌面 UI 发送）。

---

## 核心特性

- **三路精准检测 5 小时限额**：
  - **官方会话日志**：监听 `~/.codex/sessions/.../rollout-*.jsonl` 与 `~/.codex/state_5.sqlite`，识别 `codex_error_info == "usage_limit_exceeded"`，自动区分 **5 小时限额（300 分钟）** 与周限额，且不会对已手动继续的会话重复发送。
  - **官方实时额度 RPC**：调用随 `ChatGPT.app` 内置的 `codex app-server --stdio` 的 `account/rateLimits/read` 接口，实时获取 `ordinaryUsageAllowed`、`primary.usedPercent` 与精确重置时间戳（临近重置自动切换为每 5 秒轮询）。
  - **原生 macOS 无障碍 UI 辅助（Swift）**：`ChatGPTAutoContinue.app`（基于 `AXUIElement`）在 ~150ms 内识别桌面端 ProseMirror 输入框与发送按钮。
- **彻底解决桌面端线程锁冲突（`thread-store conflict`）**：
  - ChatGPT 桌面版打开会话时会锁定 `~/.codex/thread-writer-locks/<thread_id>.lock`，外部 CLI（如 `codex exec resume`）无法直接接管。
  - 本工具优先通过官方深度链接 `codex://threads/<thread_id>` 定位原会话并激活窗口，**保存并恢复剪贴板后通过 `Cmd+V` 粘贴 `Continue`（避免中文输入法拦截英文按键）**，再点击启用的发送按钮。
  - 若 ChatGPT 桌面端未运行且线程未加锁，自动回退到 `codex exec resume`。
- **闭环校验 + 严格防误触**：
  - 发送前强制校验 `ChatGPT` 确为当前前台窗口，防止误输入到其他应用；若输入框已有未发送草稿则默认中止，不覆盖用户输入。
  - 发送后持续核验 `rollout-*.jsonl` 是否真正产生新回合（`user_message` / `task_started`），确认后持久化到 `~/.chatgpt-auto-continue/state.json`，绝不重复发送。
- **独立系统级自启**：
  - 封装为无 Dock 图标的轻量应用 `/Applications/ChatGPTAutoContinue.app`（`LSUIElement = true`），配合 macOS `LaunchAgent`，**无论重启 ChatGPT 还是关机重启电脑都会自动在后台运行**。

---

## 环境要求

- **macOS 14+**
- **ChatGPT 桌面版**（`/Applications/ChatGPT.app`，已实测版本 **`26.1218.42203`**）
- **Python 3**（macOS 自带 `/usr/bin/python3`）
- **Xcode Command Line Tools**（用于编译原生 Swift 辅助工具 `swiftc`，如未安装可执行 `xcode-select --install`）

---

## 安装教程

提供两种安装方式，推荐直接使用 **教程一** 让 ChatGPT 桌面版自动帮你装好，也可以按 **教程二** 在终端手动安装。

---

### 教程一（推荐 · 最省事）：发链接给 ChatGPT 让它帮你装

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

---

### 教程二：手动在终端安装（开机自动启动）

#### 1. 下载并解压

点击本仓库中的 **`chatgpt-auto-continue-v1.0.0.zip`** 直接下载（或 `git clone https://github.com/1772470169yang/chatgpt-auto-continue.git`），解压后在「终端（Terminal）」进入项目目录：

```bash
cd chatgpt-auto-continue
chmod +x bin/chatgpt-auto-continue scripts/*.sh src/chatgpt_auto_continue.py
```

#### 2. 一键构建并安装系统级自启服务

```bash
# 默认在 5 小时额度恢复后自动发送 "Continue"
./scripts/install_launchagent.sh

# 如需改为发送中文 "继续"，可传入自定义消息：
# ./scripts/install_launchagent.sh "继续"
```

该脚本会自动完成：
1. 编译并本地签名轻量无图标应用 `/Applications/ChatGPTAutoContinue.app`
2. 写入并启动开机自启服务 `~/Library/LaunchAgents/com.local.chatgpt-auto-continue.plist`

#### 3. 授予一次「辅助功能」权限（必做）

因为后台服务需要向 ChatGPT 桌面版窗口自动填入并点击发送，请打开：

**系统设置 → 隐私与安全性 → 辅助功能**

点击左下角 **`+`**，选择 `/Applications/ChatGPTAutoContinue.app` 并打开开关。授权后重启一次服务使其立即生效：

```bash
launchctl kickstart -k "gui/$(id -u)/com.local.chatgpt-auto-continue"
```

查看日志确认显示 `axTrusted=True` 即配置完成：

```bash
tail -n 10 ~/.chatgpt-auto-continue/watcher.log
```

---

## 日常使用命令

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

# 同时监听周限额等所有限额（默认仅监听 5 小时限额）
./bin/chatgpt-auto-continue watch --message "Continue" --all-limits
```

---

## 测试与排查

运行自带的单元测试套件：

```bash
python3 tests/test_auto_continue.py
```

### 常见问题

1. **日志提示 `axTrusted=False`**
   - 请在「系统设置 → 隐私与安全性 → 辅助功能」勾选 `/Applications/ChatGPTAutoContinue.app`，然后执行：
     ```bash
     launchctl kickstart -k "gui/$(id -u)/com.local.chatgpt-auto-continue"
     ```
2. **到达重置时间时电脑锁屏/休眠会怎样？**
   - 桌面 UI 自动化需要亮屏且未锁屏状态；如果电脑休眠，唤醒后会立即检测额度是否已恢复并尝试续跑。
3. **如何排查 ChatGPT 新版本不兼容？**
   - 先运行 `./bin/chatgpt-auto-continue status` 与 `./bin/chatgpt-auto-continue send-now --dry-run`，分别检查 `rateLimitsRpc.ok`、`uiInspect.composer.found` 与 `limitedThreads` 哪一步发生变化，再对照顶部「适配版本说明」更新对应代码。
4. **不想用了怎么彻底卸载？**
   ```bash
   # 卸载开机自启并同时删除 /Applications/ChatGPTAutoContinue.app
   ./scripts/uninstall_launchagent.sh --remove-app

   # （可选）清理本地运行日志与状态文件
   rm -rf ~/.chatgpt-auto-continue
   ```

---

## 目录结构

```text
chatgpt-auto-continue/
├── README.md                        # 使用说明与版本适配文档
├── LICENSE                          # MIT 开源协议
├── chatgpt-auto-continue-v1.0.0.zip # 一键下载源码压缩包
├── bin/
│   └── chatgpt-auto-continue        # CLI 快捷入口
├── src/
│   ├── chatgpt_auto_continue.py     # 主监控脚本（日志监听 + 官方RPC + 闭环校验）
│   └── chatgpt_ui_helper.swift      # 原生 Swift macOS AXUIElement 辅助工具与守护启动器
├── scripts/
│   ├── build_app.sh                 # 编译并签名 /Applications/ChatGPTAutoContinue.app
│   ├── install_launchagent.sh       # 安装并启动系统级 LaunchAgent
│   └── uninstall_launchagent.sh     # 卸载 LaunchAgent（可附带 --remove-app）
└── tests/
    └── test_auto_continue.py        # 单元测试套件
```

## License

MIT
