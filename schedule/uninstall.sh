#!/bin/bash
PLIST="$HOME/Library/LaunchAgents/com.jobhunt.scraper.plist"
launchctl unload "$PLIST" 2>/dev/null
rm -f "$PLIST"
echo "Schedule removed."
