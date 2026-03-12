#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
EXPORT_DIR="$SCRIPT_DIR/export"
NOTES_EXPORTER="$SCRIPT_DIR/notes-exporter/exportnotes.zsh"

# Activate venv so 'python' command is available for notes-exporter scripts
source "$SCRIPT_DIR/.venv/bin/activate"

mkdir -p "$EXPORT_DIR"

# Run notes-exporter in incremental mode with markdown + PDF output
exec zsh "$NOTES_EXPORTER" \
    --root-dir "$EXPORT_DIR" \
    --convert-markdown true \
    --convert-pdf true \
    "$@"
