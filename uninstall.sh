#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "=== Apple Notes → Fabric.so Sync — Full Uninstall ==="
echo ""
echo "This will remove:"
echo "  - Watcher daemon (launchd)"
echo "  - Old polling scheduler (if present)"
echo "  - Python virtual environment (.venv)"
echo "  - Exported notes (export/)"
echo "  - Log files and state files"
echo "  - Environment config (.env)"
echo ""
echo "This will NOT remove:"
echo "  - Notes already synced to Fabric (delete them from fabric.so)"
echo "  - Full Disk Access permission (remove manually in System Settings)"
echo "  - This project directory itself"
echo ""
read -p "Are you sure? (y/N) " CONFIRM
if [[ ! "$CONFIRM" =~ ^[Yy]$ ]]; then
    echo "Cancelled."
    exit 0
fi

echo ""

# 1. Unload watcher daemon
WATCHER_PLIST="$HOME/Library/LaunchAgents/com.user.apple-notes-watcher.plist"
if [ -f "$WATCHER_PLIST" ]; then
    echo "Stopping watcher daemon..."
    launchctl unload "$WATCHER_PLIST" 2>/dev/null || true
    rm "$WATCHER_PLIST"
    echo "  Removed: $WATCHER_PLIST"
fi

# 2. Unload old polling scheduler
OLD_PLIST="$HOME/Library/LaunchAgents/com.user.apple-notes-fabric-sync.plist"
if [ -f "$OLD_PLIST" ]; then
    echo "Stopping old polling scheduler..."
    launchctl unload "$OLD_PLIST" 2>/dev/null || true
    rm "$OLD_PLIST"
    echo "  Removed: $OLD_PLIST"
fi

# 3. Remove Python venv
if [ -d "$SCRIPT_DIR/.venv" ]; then
    echo "Removing Python virtual environment..."
    rm -rf "$SCRIPT_DIR/.venv"
    echo "  Removed: .venv/"
fi

# 4. Remove exported notes
if [ -d "$SCRIPT_DIR/export" ]; then
    echo "Removing exported notes..."
    rm -rf "$SCRIPT_DIR/export"
    echo "  Removed: export/"
fi

# 5. Remove log files
echo "Removing log files..."
rm -f "$SCRIPT_DIR/sync.log"* \
      "$SCRIPT_DIR/watcher.log"* \
      "$SCRIPT_DIR/watcher_stdout.log" \
      "$SCRIPT_DIR/watcher_stderr.log" \
      "$SCRIPT_DIR/launchd_stdout.log" \
      "$SCRIPT_DIR/launchd_stderr.log"
echo "  Removed log files"

# 6. Remove state files
echo "Removing state files..."
rm -f "$SCRIPT_DIR/sync_state.json" \
      "$SCRIPT_DIR/watcher_state.json"
echo "  Removed state files"

# 7. Remove .env
if [ -f "$SCRIPT_DIR/.env" ]; then
    echo "Removing .env..."
    rm "$SCRIPT_DIR/.env"
    echo "  Removed: .env"
fi

# 8. Remove __pycache__
rm -rf "$SCRIPT_DIR/__pycache__"

echo ""
echo "=== Uninstall complete ==="
echo ""
echo "To also remove Full Disk Access for Python:"
echo "  System Settings > Privacy & Security > Full Disk Access"
echo "  Remove the python3 entry"
echo ""
echo "To remove the project entirely: rm -rf $SCRIPT_DIR"
