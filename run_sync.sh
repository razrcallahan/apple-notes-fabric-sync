#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Source env file if it exists
if [ -f "$SCRIPT_DIR/.env" ]; then
    set -a
    source "$SCRIPT_DIR/.env"
    set +a
fi

# Activate venv
source "$SCRIPT_DIR/.venv/bin/activate"

# Step 1: Run Apple Notes export (only notes modified on/after SYNC_CUTOFF_DATE)
SINCE_DATE="${SYNC_CUTOFF_DATE:-2026-03-11}"
echo "=== Running Apple Notes export (since $SINCE_DATE) ==="
"$SCRIPT_DIR/run_export.sh" --since-date "$SINCE_DATE"

# Step 2: Check if any notes were processed — skip sync if nothing changed
TRIGGER_FILE="$SCRIPT_DIR/export/data/sync_trigger.tmp"
if [[ -f "$TRIGGER_FILE" ]]; then
    source "$TRIGGER_FILE"
    rm -f "$TRIGGER_FILE"
    if [[ "${NOTES_PROCESSED:-0}" -eq 0 ]]; then
        echo "=== No new/modified notes — skipping Fabric sync ==="
        exit 0
    fi
    echo "=== $NOTES_PROCESSED notes changed — running Fabric sync ==="
fi

# Step 3: Run Fabric sync
python3 "$SCRIPT_DIR/sync_to_fabric.py"
