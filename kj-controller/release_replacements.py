"""Nomad releases that were replaced by a remake.

gen's admin "Replaces Old" action deletes an old Nomad release (e.g. NOMAD-0165, made in
2023) once Andrew confirms a remake (NOMAD-1986) replaces it, and publishes the list of
replacements to the divebar bucket (``files/Nomad Karaoke/release-replacements.json``).
``scripts/sync_masters`` downloads it next to rotation.db and pokes
``/library/replacements/apply``.

The KJ box can't delete every old copy itself (the 4TB library drive keeps its own), so it:

* hides files of a replaced release from search (``drop_superseded``), and
* moves rotation entries that haven't been sung yet onto the new version
  (``relink_rotation``), including when a KJ links an old copy by hand.

Matching is by the ``NOMAD-#### - `` filename prefix, the only part every copy shares.
"""
import glob
import json
import logging
import os
import re
import threading
import unicodedata

logger = logging.getLogger(__name__)

MANIFEST_NAME = "release-replacements.json"
_CODE_RE = re.compile(r"^(NOMAD-\d{4,}) - ")
# Entries in these states are on stage or finished: never swap their file.
_LOCKED_STATUSES = {"done", "left", "now singing", "singing", "playing"}

_lock = threading.Lock()
_cache = {"path": None, "mtime": None, "map": {}}


def manifest_path(config):
    explicit = (config or {}).get("release_replacements_file")
    if explicit:
        return os.path.expanduser(explicit)
    # Next to rotation.db, NOT in the NOMAD-720p mirror: the mirror's reconcile step
    # deletes any local file that isn't in GCS's MP4-720p folder.
    db = (config or {}).get("rotation_db_path") or os.path.expanduser("~/kjdata/rotation.db")
    folder = os.path.dirname(os.path.expanduser(db))
    if not folder:  # e.g. an in-memory rotation db
        folder = (config or {}).get("download_folder") or os.path.expanduser("~/kjdata")
    return os.path.join(folder, MANIFEST_NAME)


def master_dir(config):
    """The NOMAD-720p mirror folder (same rule as scripts.sync_masters._dest)."""
    config = config or {}
    dest = config.get("master_sync_dest") or ""
    if dest:
        return os.path.expanduser(dest)
    return os.path.join(config.get("download_folder", ""), "NOMAD-720p")


def load_map(config):
    """``{"NOMAD-0165": "NOMAD-1986", ...}``; empty when there's no manifest yet."""
    path = manifest_path(config)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    with _lock:
        if _cache["path"] == path and _cache["mtime"] == mtime:
            return _cache["map"]
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            mapping = {}
            for item in data.get("replacements") or []:
                old, new = item.get("old"), item.get("new")
                if _CODE_RE.match(f"{old} - ") and _CODE_RE.match(f"{new} - ") and old != new:
                    mapping[old] = new
        except (OSError, ValueError, AttributeError) as exc:
            logger.warning("Ignoring unreadable %s: %s", path, exc)
            mapping = {}
        _cache.update(path=path, mtime=mtime, map=mapping)
        return mapping


def code_of(path_or_name):
    name = unicodedata.normalize("NFC", os.path.basename(path_or_name or ""))
    match = _CODE_RE.match(name)
    return match.group(1) if match else None


def superseded_by(path_or_name, config, mapping=None):
    """The new brand code if this file belongs to a replaced release, else None."""
    code = code_of(path_or_name)
    if not code:
        return None
    mapping = load_map(config) if mapping is None else mapping
    return mapping.get(code)


def drop_superseded(rows, config, fields=("path", "file_path", "filename", "name")):
    """Search rows minus copies of replaced releases (rows are left untouched)."""
    mapping = load_map(config)
    if not mapping or not rows:
        return rows
    kept = []
    for row in rows:
        names = [row.get(f) for f in fields if isinstance(row, dict) and row.get(f)]
        if any(superseded_by(n, config, mapping) for n in names):
            continue
        kept.append(row)
    return kept


def drop_superseded_groups(groups, config):
    """Grouped Divebar results (``{"artist", "title", "tracks": [...]}``) minus tracks of
    replaced releases; a song left with no tracks is dropped."""
    mapping = load_map(config)
    if not mapping or not groups:
        return groups
    kept = []
    for group in groups:
        tracks = (group or {}).get("tracks") if isinstance(group, dict) else None
        if not tracks:
            kept.append(group)
            continue
        live = [t for t in tracks
                if not superseded_by((t or {}).get("drive_path") or (t or {}).get("filename"), config, mapping)]
        if live:
            kept.append({**group, "tracks": live} if len(live) != len(tracks) else group)
    return kept


def replacement_file(new_code, config):
    """The new release's file in the NOMAD-720p mirror, or None if it hasn't arrived."""
    folder = master_dir(config)
    matches = sorted(
        p for p in glob.glob(os.path.join(glob.escape(folder), f"{new_code} - *"))
        if p.lower().endswith((".mp4", ".mkv", ".webm", ".mov")) and os.path.isfile(p)
    )
    return matches[0] if matches else None


def resolve(path, config):
    """The path to use for ``path``: its replacement when there is one on disk."""
    new_code = superseded_by(path, config)
    if not new_code:
        return path
    return replacement_file(new_code, config) or path


def relink_rotation(rotation, config):
    """Move not-yet-sung rotation entries off replaced releases. Returns the changes."""
    mapping = load_map(config)
    if not mapping or rotation is None:
        return []
    changes = []
    for entry in rotation.store.get_entries():
        status = (entry.get("status") or "").strip().lower()
        old_path = entry.get("file_path")
        if status in _LOCKED_STATUSES or not old_path:
            continue
        new_code = superseded_by(old_path, config, mapping)
        if not new_code:
            continue
        new_path = replacement_file(new_code, config)
        if not new_path or new_path == old_path:
            continue
        try:
            rotation.link_file(entry["id"], new_path)
            changes.append({"id": entry["id"], "old": old_path, "new": new_path})
            logger.info("Rotation entry %s moved from %s to %s (replaced release)",
                        entry["id"], old_path, new_path)
        except Exception as exc:  # noqa: BLE001 - one bad entry must not stop the rest
            logger.warning("Couldn't relink rotation entry %s: %s", entry.get("id"), exc)
    return changes
