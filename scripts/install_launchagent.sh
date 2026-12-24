#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_PATH="/Applications/ChatGPTAutoContinue.app"
APP_BIN="$APP_PATH/Contents/MacOS/ChatGPTAutoContinue"
PLIST_PATH="$HOME/Library/LaunchAgents/com.local.chatgpt-auto-continue.plist"
LOG_DIR="$HOME/.chatgpt-auto-continue"
MESSAGE="${1:-Continue}"

"$PROJECT_ROOT/scripts/build_app.sh"

mkdir -p "$LOG_DIR" "$HOME/Library/LaunchAgents"

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.local.chatgpt-auto-continue</string>
  <key>ProgramArguments</key>
  <array>
    <string>${APP_BIN}</string>
    <string>daemon</string>
    <string>--script</string>
    <string>${PROJECT_ROOT}/src/chatgpt_auto_continue.py</string>
    <string>--message</string>
    <string>${MESSAGE}</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>10</integer>
  <key>StandardOutPath</key>
  <string>${LOG_DIR}/launchd.log</string>
  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/launchd.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)" "$PLIST_PATH" 2>/dev/null || true
sleep 0.5
launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"
launchctl kickstart -k "gui/$(id -u)/com.local.chatgpt-auto-continue" 2>/dev/null || true

echo "Installed and started LaunchAgent: $PLIST_PATH"
