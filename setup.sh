#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

echo "=== Apple Notes → Fabric.so Sync Setup ==="
echo ""

# 1. Check/install Homebrew dependencies
echo "Checking dependencies..."
if ! command -v pandoc &>/dev/null; then
    echo "Installing pandoc..."
    brew install pandoc
fi
echo "  pandoc: $(pandoc --version | head -1)"

# 2. Clone notes-exporter if not present
if [ ! -d "$SCRIPT_DIR/notes-exporter" ]; then
    echo "Cloning notes-exporter..."
    git clone https://github.com/storizzi/notes-exporter.git "$SCRIPT_DIR/notes-exporter"
fi
echo "  notes-exporter: OK"

# 3. Set up Python venv and install dependencies
if [ ! -d "$SCRIPT_DIR/.venv" ]; then
    echo "Creating Python virtual environment..."
    /opt/homebrew/bin/python3.12 -m venv "$SCRIPT_DIR/.venv"
fi
source "$SCRIPT_DIR/.venv/bin/activate"
pip install -q beautifulsoup4 markdownify pypandoc requests watchdog
echo "  Python venv: OK"

# 4. Set up Fabric API key
NEED_API_KEY=false
if [ -f "$SCRIPT_DIR/.env" ]; then
    set -a
    source "$SCRIPT_DIR/.env"
    set +a
fi

if [ "$FABRIC_API_KEY" = "your_api_key_here" ] || [ -z "$FABRIC_API_KEY" ]; then
    NEED_API_KEY=true
fi

if [ "$NEED_API_KEY" = true ]; then
    echo ""
    echo "You need a Fabric API key to sync notes."
    echo ""
    echo "  To get your key:"
    echo "    1. Go to https://fabric.so and sign in (or create an account)"
    echo "    2. Click your profile icon (bottom-left) > Settings"
    echo "    3. Go to the 'API' tab"
    echo "    4. Click 'Create API Key' and copy it"
    echo ""
    while true; do
        read -p "Paste your Fabric API key: " API_KEY
        # Trim whitespace
        API_KEY="$(echo "$API_KEY" | xargs)"
        if [ -n "$API_KEY" ] && [ "$API_KEY" != "your_api_key_here" ]; then
            break
        fi
        echo "  Invalid key, please try again."
    done
    echo "FABRIC_API_KEY=$API_KEY" > "$SCRIPT_DIR/.env"
    export FABRIC_API_KEY="$API_KEY"
    echo "  API key saved to .env"
fi

# 5. Run export once (triggers macOS permissions prompt)
echo ""
echo "Running Apple Notes export (this will prompt for macOS permissions on first run)..."
echo "Limiting to 2 notes for initial test..."
"$SCRIPT_DIR/run_export.sh" --note-limit 2

# 6. Run sync once
echo ""
echo "Running initial sync to Fabric..."
python3 "$SCRIPT_DIR/sync_to_fabric.py"

# 7. Check Full Disk Access for the watcher
echo ""
PYTHON_BIN="$(readlink -f "$SCRIPT_DIR/.venv/bin/python3")"
NOTES_DB_DIR="$HOME/Library/Group Containers/group.com.apple.notes"
if ! "$SCRIPT_DIR/.venv/bin/python3" -c "import os; os.listdir('$NOTES_DB_DIR')" 2>/dev/null; then
    echo ">>> IMPORTANT: Grant Full Disk Access to Python for real-time sync <<<"
    echo ""
    echo "  1. Open System Settings > Privacy & Security > Full Disk Access"
    echo "  2. Click '+' and add: $PYTHON_BIN"
    echo "     (Press Cmd+Shift+G in the file picker to paste the path)"
    echo "  3. Also add your terminal app (e.g., Warp, Terminal, iTerm)"
    echo ""
    read -p "Press Enter after you've granted FDA..."
fi

# 8. Install the real-time watcher daemon
echo ""
echo "Installing real-time watcher daemon..."
"$SCRIPT_DIR/install_scheduler.sh"

echo ""
echo "=== Setup complete! ==="
echo ""
echo "The watcher is now running. It will:"
echo "  - Detect note changes in near-real-time via FSEvents"
echo "  - Automatically sync changed notes to Fabric"
echo "  - Restart automatically after reboot"
echo ""
echo "Check logs: tail -f $SCRIPT_DIR/watcher.log"
echo "To uninstall: ./uninstall_scheduler.sh"
echo "To run manually: ./run_sync.sh"
