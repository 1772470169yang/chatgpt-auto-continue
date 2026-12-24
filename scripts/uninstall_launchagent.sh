#!/usr/bin/env bash
set -euo pipefail

PLIST_PATH="$HOME/Library/LaunchAgents/com.local.chatgpt-auto-continue.plist"
APP_PATH="/Applications/ChatGPTAutoContinue.app"

launchctl bootout "gui/$(id -u)" "$PLIST_PATH" 2>/dev/null || true
rm -f "$PLIST_PATH"
echo "Uninstalled LaunchAgent: $PLIST_PATH"
if [ "${1:-}" = "--remove-app" ]; then
  rm -rf "$APP_PATH"
  echo "Removed: $APP_PATH"
fi
