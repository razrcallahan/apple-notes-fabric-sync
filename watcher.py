#!/usr/bin/env python3
"""FSEvents-based watcher for Apple Notes database changes.

Monitors the NoteStore.sqlite database for modifications and triggers
the sync pipeline only when notes actually change. Uses app focus tracking
to avoid syncing while the user is actively editing — sync only starts
after the user leaves Notes.app and stays away for a cooldown period.

Requires Full Disk Access for the Python binary (TCC-protected path).
"""

import json
import logging
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

SCRIPT_DIR = Path(__file__).resolve().parent
NOTES_DB_DIR = Path.home() / "Library" / "Group Containers" / "group.com.apple.notes"
NOTES_DB_FILE = NOTES_DB_DIR / "NoteStore.sqlite"
STATE_FILE = SCRIPT_DIR / "watcher_state.json"
RUN_SYNC_SCRIPT = SCRIPT_DIR / "run_sync.sh"

NOTES_APP_NAME = "Notes"

# After Notes.app loses focus, wait this long before syncing.
# If the user returns to Notes within this window, the timer resets.
FOCUS_COOLDOWN_SECONDS = 3 * 60  # 3 minutes

# How often to poll which app is in the foreground
FOCUS_POLL_INTERVAL = 2.0  # seconds

# Fallback: run a full sync every N seconds regardless of events
FALLBACK_POLL_SECONDS = 2 * 60 * 60  # 2 hours

# Core Data epoch offset (2001-01-01 vs 1970-01-01)
CORE_DATA_EPOCH_OFFSET = 978307200

# Temp dir for SQLite copy
TEMP_DB_DIR = Path("/tmp/notestore_check")

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

log = logging.getLogger("watcher")
log.setLevel(logging.DEBUG)

_fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

_console = logging.StreamHandler(sys.stdout)
_console.setLevel(logging.INFO)
_console.setFormatter(_fmt)
log.addHandler(_console)

_file_handler = RotatingFileHandler(
    SCRIPT_DIR / "watcher.log", maxBytes=5_000_000, backupCount=3
)
_file_handler.setLevel(logging.DEBUG)
_file_handler.setFormatter(_fmt)
log.addHandler(_file_handler)

# ---------------------------------------------------------------------------
# State persistence
# ---------------------------------------------------------------------------


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except (json.JSONDecodeError, OSError):
            log.warning("Corrupted state file, starting fresh")
    return {}


def save_state(state: dict):
    STATE_FILE.write_text(json.dumps(state, indent=2))


# ---------------------------------------------------------------------------
# Full Disk Access check
# ---------------------------------------------------------------------------


def check_fda():
    """Verify we can access the Notes database directory."""
    try:
        os.stat(str(NOTES_DB_DIR))
        log.info("Full Disk Access check passed: can access %s", NOTES_DB_DIR)
    except PermissionError:
        log.error("=" * 60)
        log.error("PERMISSION DENIED: Cannot access Apple Notes database.")
        log.error("")
        log.error("You need to grant Full Disk Access to the Python binary:")
        log.error("  1. Open System Settings > Privacy & Security > Full Disk Access")
        log.error("  2. Click '+' and add: %s", sys.executable)
        log.error("  3. Restart this watcher")
        log.error("=" * 60)
        sys.exit(1)


# ---------------------------------------------------------------------------
# Frontmost app detection
# ---------------------------------------------------------------------------


def get_frontmost_app() -> str:
    """Return the display name of the frontmost application."""
    try:
        front = subprocess.run(
            ["lsappinfo", "front"],
            capture_output=True, text=True, timeout=5,
        )
        asn = front.stdout.strip()
        if not asn:
            return ""
        info = subprocess.run(
            ["lsappinfo", "info", "-only", "name", asn],
            capture_output=True, text=True, timeout=5,
        )
        # Output looks like: "LSDisplayName"="Notes"
        output = info.stdout.strip()
        for prefix in ('"LSDisplayName"="', '"name"="'):
            if prefix in output:
                return output.split(prefix, 1)[1].rstrip('"')
        return ""
    except Exception:
        return ""


def is_notes_frontmost() -> bool:
    return get_frontmost_app() == NOTES_APP_NAME


# ---------------------------------------------------------------------------
# SQLite change detection
# ---------------------------------------------------------------------------


def get_changed_notes(since_timestamp: float) -> list[dict]:
    """Query NoteStore.sqlite for notes modified after since_timestamp.

    Copies the DB files to a temp location to avoid lock conflicts with Notes.app.
    Returns a list of dicts with 'title', 'identifier', and 'modified_ts' keys.
    """
    TEMP_DB_DIR.mkdir(parents=True, exist_ok=True)
    try:
        for suffix in ("", "-wal", "-shm"):
            src = NOTES_DB_DIR / f"NoteStore.sqlite{suffix}"
            dst = TEMP_DB_DIR / f"NoteStore.sqlite{suffix}"
            if src.exists():
                shutil.copy2(str(src), str(dst))

        db_path = TEMP_DB_DIR / "NoteStore.sqlite"
        if not db_path.exists():
            log.warning("NoteStore.sqlite not found in temp copy")
            return []

        core_data_since = since_timestamp - CORE_DATA_EPOCH_OFFSET

        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            cursor = conn.execute(
                """
                SELECT
                    Z_PK,
                    ZTITLE1 AS title,
                    ZIDENTIFIER AS identifier,
                    ZMODIFICATIONDATE1 AS mod_date
                FROM ZICCLOUDSYNCINGOBJECT
                WHERE ZTITLE1 IS NOT NULL
                  AND ZMODIFICATIONDATE1 > ?
                ORDER BY ZMODIFICATIONDATE1 DESC
                """,
                (core_data_since,),
            )
            results = []
            for row in cursor:
                mod_unix = row["mod_date"] + CORE_DATA_EPOCH_OFFSET if row["mod_date"] else 0
                results.append({
                    "pk": row["Z_PK"],
                    "title": row["title"],
                    "identifier": row["identifier"],
                    "modified_ts": mod_unix,
                })
            return results
        finally:
            conn.close()
    except sqlite3.Error as e:
        log.error("SQLite error querying NoteStore: %s", e)
        return []
    finally:
        shutil.rmtree(str(TEMP_DB_DIR), ignore_errors=True)


# ---------------------------------------------------------------------------
# Sync pipeline trigger
# ---------------------------------------------------------------------------


def run_sync_pipeline():
    """Run the existing sync pipeline via run_sync.sh."""
    log.info("Triggering sync pipeline: %s", RUN_SYNC_SCRIPT)
    try:
        result = subprocess.run(
            ["/bin/bash", str(RUN_SYNC_SCRIPT)],
            cwd=str(SCRIPT_DIR),
            capture_output=True,
            text=True,
            timeout=600,
        )
        if result.returncode == 0:
            log.info("Sync pipeline completed successfully")
        else:
            log.error("Sync pipeline failed (exit %d)", result.returncode)
            if result.stderr:
                log.error("stderr: %s", result.stderr[-500:])
        if result.stdout:
            log.debug("stdout: %s", result.stdout[-500:])
    except subprocess.TimeoutExpired:
        log.error("Sync pipeline timed out after 600 seconds")
    except Exception:
        log.exception("Failed to run sync pipeline")


# ---------------------------------------------------------------------------
# FSEvents handler — just flags that changes happened
# ---------------------------------------------------------------------------


class NoteStoreHandler(FileSystemEventHandler):
    """Watches for changes to NoteStore.sqlite* files.

    Instead of triggering sync directly, sets a flag so the focus tracker
    can decide when to actually sync.
    """

    def __init__(self, on_change):
        super().__init__()
        self._on_change = on_change

    def on_any_event(self, event):
        src = event.src_path
        if not src or "NoteStore.sqlite" not in os.path.basename(src):
            return
        log.debug("FSEvent: %s %s", event.event_type, src)
        self._on_change()


# ---------------------------------------------------------------------------
# Main watcher daemon
# ---------------------------------------------------------------------------


class Watcher:
    def __init__(self):
        self._state = load_state()
        self._observer = None
        self._running = True
        self._sync_lock = threading.Lock()
        self._last_fallback_check = time.time()

        # Focus tracking state
        self._changes_pending = False
        self._changes_lock = threading.Lock()
        self._cooldown_timer = None
        self._notes_was_frontmost = False

    def _get_last_check_time(self) -> float:
        return self._state.get("last_check_time", 0.0)

    # -- FSEvents callback --

    def _on_db_change(self):
        """Called by FSEvents handler when NoteStore.sqlite changes."""
        with self._changes_lock:
            if not self._changes_pending:
                log.info("Database change detected, marking pending")
            self._changes_pending = True

            # If Notes is NOT frontmost, start the cooldown immediately.
            # This handles iCloud background syncs or edits from other devices.
            if not self._notes_was_frontmost:
                self._start_cooldown()

    # -- Focus tracking --

    def _focus_poll_loop(self):
        """Poll the frontmost app and manage the cooldown timer."""
        while self._running:
            time.sleep(FOCUS_POLL_INTERVAL)
            if not self._running:
                break

            notes_is_front = is_notes_frontmost()

            with self._changes_lock:
                # Detect focus transitions
                if self._notes_was_frontmost and not notes_is_front:
                    # Notes just lost focus
                    if self._changes_pending:
                        log.info("Notes.app lost focus with pending changes, "
                                 "starting %.0fs cooldown", FOCUS_COOLDOWN_SECONDS)
                        self._start_cooldown()

                elif not self._notes_was_frontmost and notes_is_front:
                    # Notes just gained focus — cancel cooldown if running
                    if self._cooldown_timer is not None:
                        log.info("Notes.app regained focus, cancelling cooldown timer")
                        self._cancel_cooldown()

                self._notes_was_frontmost = notes_is_front

    def _start_cooldown(self):
        """Start (or restart) the cooldown timer. Must hold _changes_lock."""
        self._cancel_cooldown()
        self._cooldown_timer = threading.Timer(FOCUS_COOLDOWN_SECONDS, self._cooldown_fired)
        self._cooldown_timer.daemon = True
        self._cooldown_timer.start()

    def _cancel_cooldown(self):
        """Cancel the cooldown timer if running. Must hold _changes_lock."""
        if self._cooldown_timer is not None:
            self._cooldown_timer.cancel()
            self._cooldown_timer = None

    def _cooldown_fired(self):
        """Called when cooldown expires — time to sync."""
        with self._changes_lock:
            self._cooldown_timer = None
            if not self._changes_pending:
                return
            # If Notes regained focus while we were about to fire, abort
            if self._notes_was_frontmost:
                log.info("Cooldown fired but Notes.app is frontmost again, deferring")
                return
            self._changes_pending = False

        log.info("Cooldown expired, checking for changes to sync")
        self._check_and_sync()

    # -- Sync logic --

    def _check_and_sync(self):
        """Query the DB for changes and trigger sync if needed."""
        if not self._sync_lock.acquire(blocking=False):
            log.info("Sync already in progress, skipping this trigger")
            return
        try:
            last_check = self._get_last_check_time()
            now = time.time()

            log.info("Checking for note changes since %s",
                     datetime.fromtimestamp(last_check).isoformat() if last_check else "beginning")

            changed = get_changed_notes(last_check)

            if changed:
                log.info("Found %d changed note(s):", len(changed))
                for note in changed[:10]:
                    mod_dt = datetime.fromtimestamp(note["modified_ts"]).isoformat()
                    log.info("  - %s (modified %s)", note["title"], mod_dt)
                if len(changed) > 10:
                    log.info("  ... and %d more", len(changed) - 10)

                self._state["last_check_time"] = now
                save_state(self._state)
                run_sync_pipeline()
            else:
                log.info("No note changes detected")
                self._state["last_check_time"] = now
                save_state(self._state)

            self._last_fallback_check = now
        finally:
            self._sync_lock.release()

    # -- Fallback polling --

    def _fallback_poll_loop(self):
        """Background thread: trigger a full check every FALLBACK_POLL_SECONDS."""
        while self._running:
            time.sleep(60)
            if not self._running:
                break
            elapsed = time.time() - self._last_fallback_check
            if elapsed >= FALLBACK_POLL_SECONDS:
                log.info("Fallback poll triggered (%.0f hours since last check)",
                         elapsed / 3600)
                self._check_and_sync()

    # -- Daemon lifecycle --

    def run(self):
        """Start the watcher daemon."""
        log.info("=" * 60)
        log.info("Apple Notes Watcher starting")
        log.info("Watching: %s", NOTES_DB_DIR)
        log.info("Sync cooldown: %.0fs after Notes.app loses focus", FOCUS_COOLDOWN_SECONDS)
        log.info("Fallback poll: every %d hours", FALLBACK_POLL_SECONDS // 3600)
        log.info("=" * 60)

        check_fda()

        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)

        # Log directory contents for debugging
        try:
            contents = os.listdir(str(NOTES_DB_DIR))
            sqlite_files = [f for f in contents if "NoteStore" in f]
            log.info("NoteStore files found: %s", sqlite_files)
        except Exception as e:
            log.error("Cannot list Notes DB dir: %s", e)

        # Start FSEvents observer
        handler = NoteStoreHandler(self._on_db_change)
        self._observer = Observer()
        self._observer.schedule(handler, str(NOTES_DB_DIR), recursive=True)
        self._observer.start()
        log.info("FSEvents observer started")

        # Initialize focus state
        self._notes_was_frontmost = is_notes_frontmost()
        log.info("Notes.app currently frontmost: %s", self._notes_was_frontmost)

        # Start focus polling thread
        focus_thread = threading.Thread(target=self._focus_poll_loop, daemon=True)
        focus_thread.start()
        log.info("Focus tracker started (polling every %.0fs)", FOCUS_POLL_INTERVAL)

        # Start fallback poll thread
        fallback_thread = threading.Thread(target=self._fallback_poll_loop, daemon=True)
        fallback_thread.start()

        # Run an initial check on startup
        log.info("Running initial change check...")
        self._check_and_sync()

        # Main loop
        try:
            while self._running:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            self._shutdown()

    def _handle_signal(self, signum, frame):
        sig_name = signal.Signals(signum).name
        log.info("Received %s, shutting down gracefully...", sig_name)
        self._running = False

    def _shutdown(self):
        log.info("Shutting down watcher...")
        with self._changes_lock:
            self._cancel_cooldown()
        if self._observer:
            self._observer.stop()
            self._observer.join(timeout=5)
        log.info("Watcher stopped")


if __name__ == "__main__":
    Watcher().run()
