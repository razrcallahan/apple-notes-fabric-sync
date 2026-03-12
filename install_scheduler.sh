#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Old polling scheduler
OLD_PLIST_NAME="com.user.apple-notes-fabric-sync"
OLD_PLIST_DST="$HOME/Library/LaunchAgents/$OLD_PLIST_NAME.plist"

# New FSEvents watcher
PLIST_NAME="com.user.apple-notes-watcher"
PLIST_SRC="$SCRIPT_DIR/$PLIST_NAME.plist"
PLIST_DST="$HOME/Library/LaunchAgents/$PLIST_NAME.plist"

if [ ! -f "$PLIST_SRC" ]; then
    echo "Error: plist not found at $PLIST_SRC"
    exit 1
fi

# Unload old polling scheduler if present
if [ -f "$OLD_PLIST_DST" ]; then
    echo "Unloading old polling scheduler..."
    launchctl unload "$OLD_PLIST_DST" 2>/dev/null || true
    rm "$OLD_PLIST_DST"
    echo "Old scheduler removed."
fi

# Unload existing watcher if present (for re-install)
if [ -f "$PLIST_DST" ]; then
    launchctl unload "$PLIST_DST" 2>/dev/null || true
fi

# Install new watcher
cp "$PLIST_SRC" "$PLIST_DST"
launchctl load "$PLIST_DST"

echo "Watcher installed and loaded: $PLIST_DST"
echo "It will detect note changes in near-real-time via FSEvents."
echo "Check logs at: $SCRIPT_DIR/watcher.log"
echo ""

# Check Full Disk Access
NOTES_DB_DIR="$HOME/Library/Group Containers/group.com.apple.notes"
if ! python3 -c "import os; os.stat('$NOTES_DB_DIR')" 2>/dev/null; then
    echo "WARNING: Full Disk Access may not be granted."
    echo "The watcher needs FDA to read the Apple Notes database."
    echo ""
    echo "To grant FDA:"
    echo "  1. Open System Settings > Privacy & Security > Full Disk Access"
    echo "  2. Click '+' and add: $(which python3)"
    echo "  3. Restart the watcher: launchctl unload '$PLIST_DST' && launchctl load '$PLIST_DST'"
fi
