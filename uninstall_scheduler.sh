#!/bin/bash
set -e

# Unload the FSEvents watcher
WATCHER_PLIST_NAME="com.user.apple-notes-watcher"
WATCHER_PLIST_DST="$HOME/Library/LaunchAgents/$WATCHER_PLIST_NAME.plist"

if [ -f "$WATCHER_PLIST_DST" ]; then
    launchctl unload "$WATCHER_PLIST_DST" 2>/dev/null || true
    rm "$WATCHER_PLIST_DST"
    echo "Watcher uninstalled: $WATCHER_PLIST_DST"
else
    echo "No watcher found at $WATCHER_PLIST_DST"
fi

# Also clean up old polling scheduler if still present
OLD_PLIST_NAME="com.user.apple-notes-fabric-sync"
OLD_PLIST_DST="$HOME/Library/LaunchAgents/$OLD_PLIST_NAME.plist"

if [ -f "$OLD_PLIST_DST" ]; then
    launchctl unload "$OLD_PLIST_DST" 2>/dev/null || true
    rm "$OLD_PLIST_DST"
    echo "Old polling scheduler also removed: $OLD_PLIST_DST"
fi
