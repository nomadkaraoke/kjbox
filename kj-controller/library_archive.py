"""Archive a song out of the external (master-drive) library.

"Remove from library" in the KJ Library moves the file into an archive folder
the catalog never indexes, removes its catalog row, and records why. Nothing is
deleted: the file stays on the drive for our own records.

Two records of every removal are written:
- the ledger, one JSON object per line (``library_archive_log``, default
  ``~/kjdata/library-archive.jsonl``). ``/catalog/build`` reads it to skip
  archived paths, because the catalog is rebuilt from a static manifest that
  still lists them.
- a ``<file>.removed.json`` sidecar next to the archived file, so the archive
  folder explains itself without the ledger.

The archive folder (``library_archive_dir``) defaults to
``<external_media_mount>/Nomad Library Archive``: same drive, so the move is an
instant rename, and outside HyperMule/, so a fresh manifest of the master
folder won't pick it up.
"""

import json
import os
import shutil
import threading
import unicodedata
from datetime import datetime, timezone

MAX_REASON_CHARS = 2000
DEFAULT_ARCHIVE_DIRNAME = "Nomad Library Archive"

_lock = threading.Lock()


class ArchiveError(Exception):
    """A removal the caller asked for that can't be done. ``status`` is HTTP."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _mount(cfg):
    return ((cfg or {}).get("external_media_mount") or "").rstrip("/")


def archive_dir(cfg):
    configured = ((cfg or {}).get("library_archive_dir") or "").strip()
    if configured:
        return os.path.expanduser(configured)
    mount = _mount(cfg)
    return os.path.join(mount, DEFAULT_ARCHIVE_DIRNAME) if mount else ""


def log_path(cfg):
    configured = ((cfg or {}).get("library_archive_log") or "").strip()
    return os.path.expanduser(configured or "~/kjdata/library-archive.jsonl")


def read_log(cfg):
    """All ledger records, oldest first. Unreadable lines are skipped."""
    path = log_path(cfg)
    if not os.path.exists(path):
        return []
    records = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
    return records


def archived_paths(cfg):
    """Original paths of every archived song (NFC), for the catalog build."""
    out = set()
    for r in read_log(cfg):
        for key in ("original_path", "catalog_path"):
            if r.get(key):
                out.add(unicodedata.normalize("NFC", r[key]))
    return out


def _inside(path, root):
    return path == root or path.startswith(root + os.sep)


def _resolve(file_path, cfg):
    """Real on-disk path of a master-drive song, or raise ArchiveError."""
    mount = _mount(cfg)
    if not mount:
        raise ArchiveError("No external library drive is configured", 400)
    real_mount = os.path.realpath(mount)
    for form in (None, "NFC", "NFD"):
        cand = file_path if form is None else unicodedata.normalize(form, file_path)
        real = os.path.realpath(cand)
        if not _inside(real, real_mount) or real == real_mount:
            continue
        if os.path.isfile(real):
            arch = archive_dir(cfg)
            if arch and _inside(real, os.path.realpath(arch)):
                raise ArchiveError("That file is already in the archive", 409)
            return real
    if not _inside(os.path.realpath(file_path), real_mount):
        raise ArchiveError("Only songs on the library drive can be removed", 403)
    raise ArchiveError("File not found", 404)


def _unique_dest(dest):
    if not os.path.exists(dest) and not os.path.exists(dest + ".removed.json"):
        return dest
    stem, ext = os.path.splitext(dest)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    n = 0
    while True:
        cand = f"{stem} (removed {stamp}{'-' + str(n) if n else ''}){ext}"
        if not os.path.exists(cand):
            return cand
        n += 1


def archive_song(file_path, reason, cfg, catalog=None, now=None):
    """Move one master-drive song to the archive and drop it from the catalog.

    Returns the ledger record. Raises ArchiveError for bad input. The order
    is chosen so a failure never loses the file or leaves it half-removed:
    move, then ledger (undoing the move if the ledger can't be written), then
    sidecar and catalog row (best effort; the ledger already makes the next
    catalog rebuild skip it).
    """
    reason = (reason or "").strip()
    if not reason:
        raise ArchiveError("Please say why this song is being removed", 400)
    if len(reason) > MAX_REASON_CHARS:
        raise ArchiveError(f"Reason is too long (max {MAX_REASON_CHARS} characters)", 400)
    if not file_path:
        raise ArchiveError("file_path is required", 400)

    with _lock:
        src = _resolve(file_path, cfg)
        arch = archive_dir(cfg)
        rel = os.path.relpath(src, os.path.realpath(_mount(cfg)))
        dest = _unique_dest(os.path.join(arch, rel))
        os.makedirs(os.path.dirname(dest), exist_ok=True)

        row = catalog.get_by_path(src) if catalog is not None else None
        size = os.path.getsize(src)
        when = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
        record = {
            "archived_at": when,
            "original_path": src,
            "catalog_path": (row or {}).get("path") or file_path,
            "archive_path": dest,
            "reason": reason,
            "filename": os.path.basename(src),
            "artist": (row or {}).get("artist") or "",
            "title": (row or {}).get("title") or "",
            "disc_id": (row or {}).get("disc_id") or "",
            "size_bytes": size,
        }

        shutil.move(src, dest)
        try:
            ledger = log_path(cfg)
            os.makedirs(os.path.dirname(ledger), exist_ok=True)
            with open(ledger, "a+b") as f:
                # A torn earlier write (disk full) can leave a line without its
                # newline; start on a fresh line so this record still parses.
                prefix = b""
                if f.seek(0, os.SEEK_END) > 0:
                    f.seek(-1, os.SEEK_END)
                    if f.read(1) != b"\n":
                        prefix = b"\n"
                f.write(prefix + (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
        except OSError as e:
            shutil.move(dest, src)
            raise ArchiveError(f"Could not record the removal, file left in place: {e}", 500)

        warnings = []
        try:
            with open(dest + ".removed.json", "w", encoding="utf-8") as f:
                json.dump(record, f, ensure_ascii=False, indent=2)
        except OSError as e:
            warnings.append(f"sidecar not written: {e}")
        if catalog is not None:
            # The catalog stores the manifest path, which can differ from the
            # realpath (NFC/NFD, symlinks): try what the KJ clicked first.
            try:
                if catalog.remove_path(file_path) is None and file_path != src:
                    catalog.remove_path(src)
            except Exception as e:  # noqa: BLE001 — ledger already skips it on rebuild
                warnings.append(f"catalog row not removed: {e}")
        if warnings:
            record = dict(record, warnings=warnings)
        return record
