#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_PATH="/Applications/ChatGPTAutoContinue.app"
BIN_PATH="$APP_PATH/Contents/MacOS/ChatGPTAutoContinue"

mkdir -p "$APP_PATH/Contents/MacOS" "$APP_PATH/Contents/Resources"

cat > "$APP_PATH/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>en</string>
  <key>CFBundleDisplayName</key>
  <string>ChatGPTAutoContinue</string>
  <key>CFBundleExecutable</key>
  <string>ChatGPTAutoContinue</string>
  <key>CFBundleIdentifier</key>
  <string>com.local.chatgpt-auto-continue</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>ChatGPTAutoContinue</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>1.0.0</string>
  <key>CFBundleVersion</key>
  <string>1</string>
  <key>LSMinimumSystemVersion</key>
  <string>14.0</string>
  <key>LSUIElement</key>
  <true/>
</dict>
</plist>
EOF

echo "Compiling native Swift binary into $BIN_PATH ..."
swiftc -O "$PROJECT_ROOT/src/chatgpt_ui_helper.swift" -o "$BIN_PATH"
cp "$BIN_PATH" "$PROJECT_ROOT/bin/chatgpt-ui-helper"
chmod +x "$BIN_PATH" "$PROJECT_ROOT/bin/chatgpt-ui-helper"

echo "Signing $APP_PATH (ad-hoc with stable bundle identifier) ..."
codesign --force --deep --sign - --identifier "com.local.chatgpt-auto-continue" "$APP_PATH"
codesign --verify --verbose "$APP_PATH"
echo "Built: $APP_PATH"
