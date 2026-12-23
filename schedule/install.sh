#!/bin/bash
# Runs the scraper every N minutes (default 30) in the background, even after a restart.
# Usage: bash schedule/install.sh [minutes]
set -e
MINUTES="${1:-30}"
DIR="$(cd "$(dirname "$0")/.." && pwd)"
PLIST="$HOME/Library/LaunchAgents/com.jobhunt.scraper.plist"
chmod +x "$DIR/schedule/run.sh"
mkdir -p "$HOME/Library/LaunchAgents" "$DIR/logs"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.jobhunt.scraper</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$DIR/schedule/run.sh</string></array>
  <key>StartInterval</key><integer>$((MINUTES * 60))</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardErrorPath</key><string>$DIR/logs/launchd.err</string>
</dict>
</plist>
PL
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
echo "Scheduled every $MINUTES minutes. Log: $DIR/logs/scrape.log"
echo "To stop: bash schedule/uninstall.sh"
