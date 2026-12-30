#!/usr/bin/env bash
# Installs a weekly schedule (Mondays at 12:00 PM) to run scripts/sync_local.py --headless --push
# Optional: pass an Ollama model name as the first argument, e.g.:
#   ./scripts/install_weekly_schedule.sh llama3.2
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -x "$REPO_DIR/.venv/bin/python3" ]; then
  PYTHON_BIN="$REPO_DIR/.venv/bin/python3"
else
  PYTHON_BIN="$(command -v python3)"
fi
OLLAMA_MODEL="${1:-}"
EXTRA_ARGS="--headless --push"
if [ -n "$OLLAMA_MODEL" ]; then
  EXTRA_ARGS="$EXTRA_ARGS --ollama-model $OLLAMA_MODEL"
fi

if [[ "$OSTYPE" == "darwin"* ]]; then
  PLIST="$HOME/Library/LaunchAgents/com.tesoro.stats.weekly.plist"
  mkdir -p "$HOME/Library/LaunchAgents"
  cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.tesoro.stats.weekly</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${REPO_DIR}/scripts/sync_local.py</string>
    <string>--headless</string>
    <string>--push</string>
$(if [ -n "$OLLAMA_MODEL" ]; then echo "    <string>--ollama-model</string><string>${OLLAMA_MODEL}</string>"; fi)
  </array>
  <key>WorkingDirectory</key>
  <string>${REPO_DIR}</string>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Weekday</key>
    <integer>1</integer>
    <key>Hour</key>
    <integer>12</integer>
    <key>Minute</key>
    <integer>0</integer>
  </dict>
  <key>StandardOutPath</key>
  <string>${HOME}/.tesoro-stats-sync.log</string>
  <key>StandardErrorPath</key>
  <string>${HOME}/.tesoro-stats-sync.log</string>
</dict>
</plist>
EOF
  launchctl unload "$PLIST" 2>/dev/null || true
  launchctl load "$PLIST"
  echo "Installed macOS weekly launchd job (Mondays 12:00 PM): $PLIST"
else
  CRON_CMD="0 12 * * 1 cd \"$REPO_DIR\" && \"$PYTHON_BIN\" \"$REPO_DIR/scripts/sync_local.py\" $EXTRA_ARGS >> \"$HOME/.tesoro-stats-sync.log\" 2>&1"
  (crontab -l 2>/dev/null | grep -v "sync_local.py" || true; echo "$CRON_CMD") | crontab -
  echo "Installed weekly cron job (Mondays 12:00 PM)."
fi
