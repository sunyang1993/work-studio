#!/usr/bin/env bash
# Install Work Studio Collector Agent as a background service (macOS launchd / Linux systemd --user)
set -euo pipefail

SERVER="${1:-${STUDIO_SERVER:-}}"
TOKEN="${2:-${STUDIO_INGEST_TOKEN:-}}"
MACHINE="${3:-${STUDIO_MACHINE:-$(hostname -s)}}"
BIN_PATH="${4:-$(cd "$(dirname "$0")/.." && pwd)/dist/WorkStudio}"

if [ -z "$SERVER" ] || [ -z "$TOKEN" ]; then
  echo "Usage: $0 <SERVER_URL> <INGEST_TOKEN> [MACHINE_NAME] [WORKSTUDIO_BIN]"
  echo "Example: $0 https://studio.example.com wst_xxx macbook-pro"
  exit 1
fi

if [ ! -f "$BIN_PATH" ]; then
  echo "Building dist/WorkStudio..."
  (cd "$(dirname "$0")/.." && bash build.sh)
fi

if [ "$(uname -s)" = "Darwin" ]; then
  PLIST="$HOME/Library/LaunchAgents/com.workstudio.collector.plist"
  mkdir -p "$(dirname "$PLIST")"
  cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.workstudio.collector</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/python3</string>
    <string>$BIN_PATH</string>
    <string>--collect</string>
    <string>--server</string><string>$SERVER</string>
    <string>--machine</string><string>$MACHINE</string>
  </array>
  <key>EnvironmentVariables</key><dict>
    <key>STUDIO_INGEST_TOKEN</key><string>$TOKEN</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>/tmp/work-studio-collector.log</string>
  <key>StandardErrorPath</key><string>/tmp/work-studio-collector.err</string>
</dict></plist>
EOF
  chmod 600 "$PLIST"
  launchctl unload "$PLIST" 2>/dev/null || true
  launchctl load -w "$PLIST"
  echo "Installed macOS launchd service: $PLIST"
else
  UNIT_DIR="$HOME/.config/systemd/user"
  ENV_FILE="$HOME/.config/work-studio/collector.env"
  mkdir -p "$UNIT_DIR" "$(dirname "$ENV_FILE")"
  printf "STUDIO_SERVER=%s\nSTUDIO_INGEST_TOKEN=%s\nSTUDIO_MACHINE=%s\n" "$SERVER" "$TOKEN" "$MACHINE" > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  cat > "$UNIT_DIR/work-studio-collector.service" <<EOF
[Unit]
Description=Work Studio Collector Agent
After=network-online.target

[Service]
EnvironmentFile=$ENV_FILE
ExecStart=/usr/bin/python3 $BIN_PATH --collect
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now work-studio-collector.service
  echo "Installed Linux systemd --user service: work-studio-collector.service"
fi
