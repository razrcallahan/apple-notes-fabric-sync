#!/usr/bin/env python3
"""Sync exported Apple Notes to Fabric.so as searchable resources."""

import json
import logging
import os
import re
import sys
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

import requests

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

FABRIC_API_KEY = os.environ.get("FABRIC_API_KEY", "")
FABRIC_BASE_URL = "https://api.fabric.so"
SCRIPT_DIR = Path(__file__).resolve().parent
EXPORT_DIR = SCRIPT_DIR / "export"
SYNC_STATE_FILE = SCRIPT_DIR / "sync_state.json"
FABRIC_SPACE_NAME = "Apple Notes"

# Only sync notes modified/created on or after this date.
# This prevents bulk-importing the entire Apple Notes history.
SYNC_CUTOFF_DATE = datetime(2026, 3, 11)

# Minimum PDF file size (bytes) to consider valid — locked/empty notes produce tiny PDFs
MIN_PDF_SIZE = 5000

# Minimum meaningful markdown content length (beyond just a title line)
MIN_TYPED_CONTENT_LENGTH = 80

# Delay between API calls to respect rate limits (seconds)
API_CALL_DELAY = 2.0

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

log = logging.getLogger("fabric_sync")
log.setLevel(logging.DEBUG)

_fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

_console = logging.StreamHandler(sys.stdout)
_console.setLevel(logging.INFO)
_console.setFormatter(_fmt)
log.addHandler(_console)

_file_handler = RotatingFileHandler(
    SCRIPT_DIR / "sync.log", maxBytes=5_000_000, backupCount=3
)
_file_handler.setLevel(logging.DEBUG)
_file_handler.setFormatter(_fmt)
log.addHandler(_file_handler)

# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


def _headers():
    return {"X-Api-Key": FABRIC_API_KEY, "Content-Type": "application/json"}


def _api(method: str, path: str, retries: int = 5, **kwargs):
    """Make an API call with retries and exponential backoff."""
    url = f"{FABRIC_BASE_URL}{path}" if path.startswith("/") else path
    headers = kwargs.pop("headers", _headers())
    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.request(method, url, headers=headers, timeout=30, **kwargs)
            if resp.status_code == 429:
                # Fabric has per-second (10 req/s) and hourly (1000/hr free) limits.
                # Short waits handle per-second bursts; longer waits won't help hourly limits.
                wait = min(3 * attempt, 15)
                log.warning("Rate limited (429). Waiting %ds before retry %d/%d…", wait, attempt, retries)
                time.sleep(wait)
                last_exc = requests.exceptions.HTTPError(f"429 Rate Limited", response=resp)
                continue
            if resp.status_code == 403:
                body = resp.text
                if "exceeds_storage_limit" in body or "exceeds_credit_limit" in body:
                    log.error("Fabric account limit reached: %s", body)
                    raise RuntimeError(f"Fabric limit: {body}")
            resp.raise_for_status()
            return resp
        except requests.exceptions.RequestException as exc:
            last_exc = exc
            if attempt == retries:
                raise
            wait = min(2 ** attempt, 30)
            log.warning("Request failed (%s), retry %d/%d in %ds", exc, attempt, retries, wait)
            time.sleep(wait)
    # All retries exhausted (e.g. persistent 429s)
    raise last_exc or RuntimeError(f"API call failed after {retries} retries")


# ---------------------------------------------------------------------------
# Fabric space management
# ---------------------------------------------------------------------------


def ensure_fabric_space() -> str:
    """Return the resource-root ID for the 'Apple Notes' space, creating if needed."""
    resp = _api("GET", "/v2/resource-roots")
    roots = resp.json()
    log.debug("Resource roots response: %s", json.dumps(roots, indent=2)[:500])

    # Response structure: { "data": { "roots": [ { "id": ..., "folder": { "name": ... } } ] } }
    items = roots.get("data", {}).get("roots", [])

    for item in items:
        folder = item.get("folder", {})
        name = folder.get("name", "") if isinstance(folder, dict) else ""
        if name == FABRIC_SPACE_NAME:
            root_id = item.get("id")
            log.info("Found existing space '%s' with root id: %s", FABRIC_SPACE_NAME, root_id)
            return root_id

    # Create the space
    log.info("Creating Fabric space '%s'…", FABRIC_SPACE_NAME)
    resp = _api("POST", "/v2/spaces", json={"name": FABRIC_SPACE_NAME})
    space = resp.json()
    log.debug("Created space response: %s", json.dumps(space, indent=2)[:500])
    # The response may contain a resourceRootId or id
    root_id = space.get("resourceRootId") or space.get("id")
    log.info("Created space '%s' → root id: %s", FABRIC_SPACE_NAME, root_id)
    return root_id


# ---------------------------------------------------------------------------
# Sync state persistence
# ---------------------------------------------------------------------------


def load_sync_state() -> dict:
    if SYNC_STATE_FILE.exists():
        return json.loads(SYNC_STATE_FILE.read_text())
    return {}


def save_sync_state(state: dict):
    SYNC_STATE_FILE.write_text(json.dumps(state, indent=2))


# ---------------------------------------------------------------------------
# Note discovery
# ---------------------------------------------------------------------------


def discover_notes() -> list[dict]:
    """Walk the export directory and return a list of note dicts.

    Each dict has keys: id, title, markdown_path, pdf_path, modified_time
    The export structure from notes-exporter is:
      export/
        data/          ← tracking JSON files
        markdown/      ← converted markdown files (in subdirs by account-folder)
        pdf/           ← converted PDF files (in subdirs by account-folder)
        html/          ← processed HTML
        raw/           ← raw HTML
    """
    notes = {}

    # Scan for markdown files (notes-exporter uses "md/" directory)
    md_dir = EXPORT_DIR / "md"
    if md_dir.exists():
        for md_file in md_dir.rglob("*.md"):
            note_id = md_file.stem  # e.g. "My-Note-4159"
            if note_id not in notes:
                notes[note_id] = {
                    "id": note_id,
                    "title": _title_from_filename(note_id),
                    "markdown_path": None,
                    "pdf_path": None,
                    "modified_time": 0,
                }
            notes[note_id]["markdown_path"] = str(md_file)
            notes[note_id]["modified_time"] = max(
                notes[note_id]["modified_time"], md_file.stat().st_mtime
            )

    # Scan for PDF files
    pdf_dir = EXPORT_DIR / "pdf"
    if pdf_dir.exists():
        for pdf_file in pdf_dir.rglob("*.pdf"):
            note_id = pdf_file.stem
            if note_id not in notes:
                notes[note_id] = {
                    "id": note_id,
                    "title": _title_from_filename(note_id),
                    "markdown_path": None,
                    "pdf_path": None,
                    "modified_time": 0,
                }
            notes[note_id]["pdf_path"] = str(pdf_file)
            notes[note_id]["modified_time"] = max(
                notes[note_id]["modified_time"], pdf_file.stat().st_mtime
            )

    # Also check the data/ tracking JSONs for better titles/metadata
    data_dir = EXPORT_DIR / "data"
    if data_dir.exists():
        for json_file in data_dir.rglob("*.json"):
            try:
                meta = json.loads(json_file.read_text())
                if isinstance(meta, dict):
                    _enrich_from_metadata(notes, meta)
            except (json.JSONDecodeError, KeyError):
                continue

    return list(notes.values())


def _title_from_filename(note_id: str) -> str:
    """Extract a human-readable title from the filename format 'Title-Words-1234'."""
    # Strip trailing numeric ID (the Apple Note internal ID)
    parts = note_id.rsplit("-", 1)
    if len(parts) == 2 and parts[1].isdigit():
        return parts[0].replace("-", " ")
    return note_id.replace("-", " ")


def _parse_apple_date(date_str: str) -> datetime | None:
    """Parse Apple Notes date strings like 'Thursday, 8 June 2023 at 2:49:49\u202fPM'."""
    if not date_str:
        return None
    try:
        # Remove narrow no-break space (\u202f) and other unicode whitespace
        cleaned = re.sub(r'[\u202f\u00a0]', ' ', date_str)
        # Remove day name prefix (e.g. "Thursday, ")
        cleaned = re.sub(r'^[A-Za-z]+,\s*', '', cleaned)
        # Remove "at " between date and time
        cleaned = cleaned.replace(' at ', ' ')
        return datetime.strptime(cleaned, "%d %B %Y %I:%M:%S %p")
    except (ValueError, TypeError):
        return None


def _enrich_from_metadata(notes: dict, meta: dict):
    """Pull dates and locked status from the tracking JSON into note dicts."""
    # The tracking JSON is keyed by note ID (numeric string): { "603": { "filename": "...", "modified": "...", ... } }
    for note_numeric_id, record in meta.items():
        if not isinstance(record, dict):
            continue
        filename = record.get("filename", "")
        if filename not in notes:
            continue

        # Parse actual Apple Notes dates
        modified = _parse_apple_date(record.get("modified", ""))
        created = _parse_apple_date(record.get("created", ""))
        if modified:
            notes[filename]["apple_modified"] = modified
        if created:
            notes[filename]["apple_created"] = created

        # Check for password-protected/locked notes — they have empty or
        # near-empty exports. The AppleScript can't read locked note bodies,
        # so the HTML export will be essentially empty.
        notes[filename]["_numeric_id"] = note_numeric_id


# ---------------------------------------------------------------------------
# Note classification
# ---------------------------------------------------------------------------


def classify_note(note: dict) -> str:
    """Determine if a note is 'typed' or 'handwritten'.

    Heuristic:
    - If markdown exists and has substantial text → typed
    - If markdown is empty/minimal but PDF exists → handwritten
    - If only PDF → handwritten
    - If only markdown → typed
    """
    if note["markdown_path"]:
        try:
            content = Path(note["markdown_path"]).read_text(errors="replace")
            # Strip title line(s) and whitespace
            lines = [l for l in content.strip().splitlines() if l.strip() and not l.startswith("#")]
            text = "\n".join(lines).strip()
            if len(text) > MIN_TYPED_CONTENT_LENGTH:
                return "typed"
        except OSError:
            pass

    if note["pdf_path"]:
        return "handwritten"

    # Fallback: if we have markdown but it's short, still treat as typed
    if note["markdown_path"]:
        return "typed"

    return "unknown"


# ---------------------------------------------------------------------------
# Fabric upload functions
# ---------------------------------------------------------------------------


def sync_typed_note(note: dict, parent_id: str) -> str:
    """Create a Fabric notepad for a typed note. Returns the resource ID."""
    content = Path(note["markdown_path"]).read_text(errors="replace")
    title = note["title"]

    log.info("Syncing typed note: %s", title)
    resp = _api("POST", "/v2/notepads", json={
        "name": title,
        "text": content,
        "parentId": parent_id,
        "tags": [{"name": "apple-notes"}, {"name": "typed"}],
    })
    time.sleep(API_CALL_DELAY)

    result = resp.json()
    resource_id = result.get("id", "")
    log.info("Created notepad for '%s' → %s", title, resource_id)
    return resource_id


def sync_note_as_pdf(note: dict, parent_id: str) -> str:
    """Upload a note's PDF to Fabric. Returns the resource ID."""
    pdf_path = Path(note["pdf_path"])
    title = note["title"]
    filename = pdf_path.name
    file_size = pdf_path.stat().st_size

    log.info("Syncing handwritten note (PDF): %s (%d bytes)", title, file_size)

    # Step 1: Get signed upload URL
    resp = _api("GET", f"/v2/upload?size={file_size}&filename={filename}")
    upload_info = resp.json()
    signed_url = upload_info["url"]
    upload_headers = upload_info.get("headers", {})
    time.sleep(API_CALL_DELAY)

    # Step 2: Upload PDF binary to the signed URL
    with open(pdf_path, "rb") as f:
        pdf_bytes = f.read()

    put_resp = requests.put(signed_url, headers=upload_headers, data=pdf_bytes, timeout=120)
    put_resp.raise_for_status()
    time.sleep(API_CALL_DELAY)

    # Step 3: Extract the storage path from the signed URL
    from urllib.parse import urlparse
    parsed = urlparse(signed_url)
    # The path typically looks like /stored-files/uuid.pdf or similar
    storage_path = parsed.path.lstrip("/")

    # Step 3: Create file resource in Fabric
    resp = _api("POST", "/v2/files", json={
        "attachment": {
            "path": storage_path,
            "filename": filename,
        },
        "parentId": parent_id,
        "mimeType": "application/pdf",
        "tags": [{"name": "apple-notes"}, {"name": "handwritten"}],
    })
    time.sleep(API_CALL_DELAY)

    result = resp.json()
    resource_id = result.get("id", "")
    log.info("Created PDF resource for '%s' → %s", title, resource_id)
    return resource_id


# ---------------------------------------------------------------------------
# Note filtering
# ---------------------------------------------------------------------------


def is_note_eligible(note: dict) -> tuple[bool, str]:
    """Check if a note should be synced. Returns (eligible, reason)."""
    title = note["title"]

    # 1) Must have a PDF export
    if not note.get("pdf_path"):
        return False, "no PDF export"

    # 2) Check for locked/empty notes — tiny PDFs indicate the note body couldn't be read
    pdf_path = Path(note["pdf_path"])
    if pdf_path.exists() and pdf_path.stat().st_size < MIN_PDF_SIZE:
        return False, f"PDF too small ({pdf_path.stat().st_size}B) — likely locked/empty"

    # 3) Check the raw HTML export — locked notes produce empty or near-empty HTML
    raw_dir = EXPORT_DIR / "raw"
    if raw_dir.exists():
        for html_file in raw_dir.rglob(f"{note['id']}.html"):
            content = html_file.read_text(errors="replace").strip()
            # Locked notes export as empty or just whitespace/boilerplate tags
            if len(content) < 50:
                return False, "empty HTML export — likely locked"
            # Apple Notes locked note marker
            if "This note is locked" in content:
                return False, "locked note"
            break

    # 4) Date cutoff — only sync notes modified or created on/after the cutoff
    apple_modified = note.get("apple_modified")
    apple_created = note.get("apple_created")

    if apple_modified or apple_created:
        latest_date = max(d for d in [apple_modified, apple_created] if d)
        if latest_date < SYNC_CUTOFF_DATE:
            return False, f"last modified {latest_date.strftime('%Y-%m-%d')} (before cutoff {SYNC_CUTOFF_DATE.strftime('%Y-%m-%d')})"
    # If no Apple dates available, fall through and allow sync (conservative)

    return True, "eligible"


# ---------------------------------------------------------------------------
# Main sync logic
# ---------------------------------------------------------------------------


def main():
    if not FABRIC_API_KEY:
        log.error("FABRIC_API_KEY environment variable is not set. Aborting.")
        sys.exit(1)

    log.info("=" * 60)
    log.info("Starting Apple Notes → Fabric sync")
    log.info("Export directory: %s", EXPORT_DIR)

    if not EXPORT_DIR.exists():
        log.error("Export directory does not exist: %s", EXPORT_DIR)
        log.error("Run run_export.sh first to export Apple Notes.")
        sys.exit(1)

    # Ensure Fabric space exists
    parent_id = ensure_fabric_space()
    if not parent_id:
        log.error("Could not determine Fabric space ID. Aborting.")
        sys.exit(1)

    # Discover notes
    notes = discover_notes()
    log.info("Found %d notes in export directory", len(notes))
    log.info("Sync cutoff date: %s", SYNC_CUTOFF_DATE.strftime("%Y-%m-%d"))

    if not notes:
        log.info("No notes found. Nothing to sync.")
        return

    # Load sync state
    state = load_sync_state()

    # Filter and classify
    new_notes = []
    modified_notes = []
    skipped = 0
    filtered = 0

    for note in notes:
        note_id = note["id"]
        note["note_type"] = classify_note(note)

        # Check eligibility (date cutoff, locked, etc.)
        eligible, reason = is_note_eligible(note)
        if not eligible:
            log.debug("Filtered out '%s': %s", note["title"], reason)
            filtered += 1
            continue

        if note_id in state:
            # Compare using Apple Notes modification date (not file timestamp)
            apple_mod = note.get("apple_modified")
            last_synced_date_str = state[note_id].get("apple_modified_date", "")
            if apple_mod and last_synced_date_str:
                if apple_mod.isoformat() == last_synced_date_str:
                    skipped += 1
                    continue
            modified_notes.append(note)
        else:
            new_notes.append(note)

    log.info("New: %d | Modified: %d | Skipped (unchanged): %d | Filtered (ineligible): %d",
             len(new_notes), len(modified_notes), skipped, filtered)

    # Sync
    to_sync = new_notes + modified_notes
    synced_new = 0
    synced_updated = 0
    errors = 0

    for note in to_sync:
        note_id = note["id"]
        note_type = note["note_type"]
        apple_mod = note.get("apple_modified")
        try:
            if not note["pdf_path"]:
                log.warning("Note '%s' has no PDF export, skipping.", note["title"])
                continue

            # Create new resource first
            resource_id = sync_note_as_pdf(note, parent_id)

            # If this is an update, delete the old resource
            old_resource_id = state.get(note_id, {}).get("fabric_resource_id")
            if old_resource_id and old_resource_id != resource_id:
                log.info("Deleting old resource %s for updated note '%s'", old_resource_id, note["title"])
                try:
                    _api("POST", "/v2/resources/delete", retries=2, json={
                        "resourceIds": [old_resource_id],
                        "archive": False,
                    })
                    time.sleep(API_CALL_DELAY)
                    log.info("Deleted old resource %s", old_resource_id)
                except Exception:
                    log.warning("Failed to delete old resource %s, continuing", old_resource_id)
                synced_updated += 1
            else:
                synced_new += 1

            state[note_id] = {
                "fabric_resource_id": resource_id,
                "apple_modified_date": apple_mod.isoformat() if apple_mod else "",
                "note_type": note_type,
                "title": note["title"],
            }
            save_sync_state(state)

        except Exception:
            errors += 1
            log.exception("Failed to sync note '%s'", note["title"])
            continue

    log.info("Sync complete. New: %d | Updated: %d | Errors: %d", synced_new, synced_updated, errors)
    log.info("=" * 60)


if __name__ == "__main__":
    main()
