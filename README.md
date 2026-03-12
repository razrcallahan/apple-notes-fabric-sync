# Apple Notes → Fabric Sync

Automatically sync your Apple Notes to [Fabric.so](https://fabric.so) in near-real-time. When you edit a note, it's detected within seconds and synced as a searchable PDF to your Fabric workspace.

## How It Works

A lightweight daemon watches the Apple Notes SQLite database for changes using macOS FSEvents. When a change is detected, it identifies which notes were modified, exports them as PDFs, and uploads them to Fabric.

```
Apple Notes edit (~0s)
  → FSEvents detects DB change (~50ms)
  → Changes marked as pending
  → You switch away from Notes.app
  → 3-minute cooldown starts
  → You don't go back? → SQLite query finds changed notes (~100ms)
  → Export changed notes as PDF (~25s)
  → Upload to Fabric via API (~5s)
```

### Features

- **Smart sync timing** — waits until you leave Notes.app, then syncs after a 3-minute cooldown. No wasted Fabric AI credits from mid-edit syncs
- **Near-real-time sync** — changes detected in seconds, synced minutes after you stop editing
- **Incremental** — only exports and syncs notes that actually changed
- **Handles typed and handwritten notes** — typed notes get markdown, handwritten notes get PDF
- **Survives reboots** — runs as a launchd daemon with auto-restart
- **Fallback polling** — full check every 2 hours in case FSEvents misses something
- **Graceful updates** — replaces old Fabric resources on re-sync, no duplicates

## Requirements

- macOS (uses FSEvents and AppleScript)
- [Homebrew](https://brew.sh)
- Python 3.12+
- A [Fabric.so](https://fabric.so) account with an API key

## Quick Start

```bash
git clone https://github.com/razrcallahan/apple-notes-fabric-sync.git
cd apple-notes-fabric-sync
./setup.sh
```

The setup script handles everything:

1. Installs dependencies (pandoc, Python packages)
2. Asks for your Fabric API key (with instructions on where to find it)
3. Runs a test export and sync
4. Prompts you to grant Full Disk Access (required to read the Notes database)
5. Installs and starts the background watcher daemon

### Full Disk Access

The watcher needs Full Disk Access to read Apple's Notes database, which is in a TCC-protected directory. During setup you'll be prompted to:

1. Open **System Settings > Privacy & Security > Full Disk Access**
2. Add the Python binary (the setup script tells you the exact path)
3. Add your terminal app (Warp, Terminal, iTerm, etc.)

## Project Structure

```
├── setup.sh                 # One-shot setup (run this first)
├── uninstall.sh             # Full teardown
├── watcher.py               # FSEvents daemon (the core)
├── sync_to_fabric.py        # Fabric API sync logic
├── run_sync.sh              # Orchestrates export → sync
├── run_export.sh            # Runs Apple Notes export
├── install_scheduler.sh     # Install/reinstall the launchd daemon
├── uninstall_scheduler.sh   # Stop the daemon only
├── com.user.apple-notes-watcher.plist  # launchd config
├── .env.example             # Template for API key
└── .gitignore
```

## Usage

### Check logs

```bash
# Watch real-time watcher activity
tail -f watcher.log

# Check sync history
tail -f sync.log
```

### Run a manual sync

```bash
./run_sync.sh
```

### Restart the watcher

```bash
launchctl unload ~/Library/LaunchAgents/com.user.apple-notes-watcher.plist
launchctl load ~/Library/LaunchAgents/com.user.apple-notes-watcher.plist
```

### Check watcher status

```bash
launchctl list | grep apple-notes-watcher
# Output: PID  ExitCode  Label
# A non-zero PID means it's running
```

## Uninstall

```bash
./uninstall.sh
```

This stops the daemon and removes all generated files (venv, exports, logs, state, .env). Your notes in Fabric and the source code are left intact.

To remove everything:

```bash
./uninstall.sh
cd .. && rm -rf apple-notes-fabric-sync
```

Then optionally remove the Python entry from Full Disk Access in System Settings.

## Troubleshooting

### Watcher isn't detecting changes

Check if the process is running:

```bash
launchctl list | grep apple-notes-watcher
```

If the PID column is `-`, it's not running. Check stderr:

```bash
cat watcher_stderr.log
```

### PermissionError on NoteStore.sqlite

Full Disk Access isn't granted to the correct Python binary. Run this to find it:

```bash
readlink -f .venv/bin/python3
```

Add that exact path to Full Disk Access, then restart the watcher.

### Notes not syncing to Fabric

Check `sync.log` for API errors. Common issues:

- **429 Rate Limited** — the sync backs off automatically, just wait
- **403 Forbidden** — check your API key in `.env`
- **Storage limit** — check your Fabric plan

### After a Python/Homebrew upgrade

The plist points to a specific Python binary. If Homebrew upgrades Python:

```bash
./install_scheduler.sh
```

Then re-grant Full Disk Access to the new Python binary.

## How It Works (Technical Details)

### Watcher (`watcher.py`)

- Uses [watchdog](https://github.com/gorakhargosh/watchdog) with the FSEvents backend to monitor `~/Library/Group Containers/group.com.apple.notes/`
- Filters events to only `NoteStore.sqlite*` files (includes `-wal` and `-shm`)
- Tracks Notes.app focus state via `lsappinfo` (polled every 2s)
- When changes are detected and Notes loses focus, starts a 3-minute cooldown timer
- If Notes regains focus during cooldown, the timer cancels (no wasted syncs)
- If changes arrive while Notes isn't frontmost (e.g., iCloud sync), cooldown starts immediately
- Copies the SQLite database to `/tmp` to avoid locking conflicts with Notes.app
- Queries `ZICCLOUDSYNCINGOBJECT` for notes with `ZMODIFICATIONDATE1` after the last check
- Converts Core Data timestamps (epoch 2001-01-01) to Unix timestamps

### Sync (`sync_to_fabric.py`)

- Discovers exported notes (markdown + PDF) from the `export/` directory
- Classifies notes as typed (markdown) or handwritten (PDF-only)
- Filters by date cutoff and locked/empty status
- Uploads PDFs via Fabric's signed URL flow
- Tracks sync state in `sync_state.json` to avoid re-uploading unchanged notes
- On update: uploads new version first, then deletes old resource

### Export (`run_export.sh` → `notes-exporter`)

- Uses [notes-exporter](https://github.com/storizzi/notes-exporter) to extract notes via AppleScript
- Converts to markdown (via pandoc) and PDF
- Supports `--since-date` to only export recently modified notes

## License

MIT
