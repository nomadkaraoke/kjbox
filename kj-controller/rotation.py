"""RotationManager: thin coordinator for rotation data.

Delegates storage to RotationStore (SQLite) and optional background
backup to SheetSync (Google Sheets). Writes a local JSON display cache
after every mutation for the conky overlay.
"""

import json
import logging
import os
import queue
import threading
import time

import variant_titles
from rotation_store import RotationStore, diff_entries

# Local file cache for conky rotation display (avoids sheet polling delay)
ROTATION_CACHE_FILE = "/tmp/rotation_cache.json"

# Re-export _find_header so existing tests that import it from rotation still work
from rotation_sync import _find_header  # noqa: F401  (public re-export)


class RotationManager:
    """Coordinator for karaoke singer rotation.

    Owns a RotationStore for all persistence and an optional SheetSync
    for background Google Sheets backup.

    Attributes:
        store: The RotationStore instance.
        sync:  The SheetSync instance, or None if not configured.
        media: MediaIndex instance (set by app.py), used for duration lookup.
    """

    def __init__(self, db_path, sheet_id=None, credentials_file=None, sync_interval=30,
                 history_outbox=None):
        self.store = RotationStore(db_path)
        self.sync = None
        self.media = None  # Set by app.py if MediaIndex is available
        self.push_dispatcher = None  # Set by app.py if Web Push is configured
        # HistoryOutbox (sung songs -> decide); set by app.py.
        self.history_outbox = history_outbox
        # Serialises the gen-file linking paths (GenPoller thread vs a singer's
        # "Sing it now" request) so neither overwrites the other's link.
        self._gen_link_lock = threading.RLock()
        # Background duration probing for linked files the media index has no
        # duration for (only yt-dlp downloads carry one; SSD library files,
        # Nomad masters and community downloads don't). One worker so a full
        # queue of CDG zips never fans out into dozens of ffprobes at once.
        self._duration_queue = queue.Queue()
        self._duration_seen = set()  # paths queued/probed this process
        self._duration_seen_lock = threading.Lock()
        self._duration_worker = None

        if sheet_id and credentials_file:
            from rotation_sync import SheetSync
            self.sync = SheetSync(
                self.store,
                sheet_id,
                os.path.expanduser(credentials_file),
                sync_interval,
            )
            self.sync.start()

    # ------------------------------------------------------------------
    # Query methods (no mutation — no cache write needed)
    # ------------------------------------------------------------------

    def get_rotation(self, force_refresh=False):  # noqa: ARG002
        """Return the current rotation queue (non-done entries, ordered by position).

        force_refresh is accepted for API compatibility but ignored; SQLite
        always returns fresh data. Also refreshes the display cache so the
        conky overlay stays current even when no mutations occur.
        """
        entries = self.store.get_entries()
        self._write_display_cache()
        try:
            self._backfill_durations(entries)
        except Exception:
            # Display-only nicety — must never fail the rotation poll.
            logging.getLogger(__name__).exception("duration backfill failed")
        return entries

    def get_stats(self):
        """Return rotation statistics dict (singers, sung, queued, started)."""
        return self.store.get_stats()

    def get_sync_status(self):
        """Return sync status dict.

        If SheetSync is not configured, returns a default offline dict.
        """
        if self.sync is not None:
            return self.sync.get_status()
        return {"last_sync": None, "is_online": False, "next_sync_in": None}

    # ------------------------------------------------------------------
    # Mutation methods — each calls _after_mutation()
    # ------------------------------------------------------------------

    def add_entry(self, singer, song_artist='', notes='', file_path=None, duration=None, singers=None):
        """Add a new singer entry and return the entry dict."""
        if file_path and duration is None:
            duration = self._lookup_duration(file_path)
        self._before_mutation(f"Add {singer}" if singer else "Add singer")
        result = self.store.add_entry(singer, song_artist, notes, file_path=file_path, duration=duration, singers=singers)
        if file_path and result:
            # A library pick of an already-downloaded YouTube file never goes
            # through link_file — check it here too.
            warning = self._version_warning_for(file_path, song_artist, result.get("id"))
            if warning:
                result = self.store.set_version_warning(result["id"], warning)
        self._after_mutation()
        return result

    def update_entry(self, entry_id, singer=None, song_artist=None, singers=None):
        """Update singer name and/or song for entry_id. Returns updated entry."""
        self._before_mutation("Edit entry")
        result = self.store.update_entry(entry_id, singer=singer, song_artist=song_artist, singers=singers)
        self._after_mutation()
        return result

    def update_status(self, entry_id, new_status):
        """Update status for entry_id (with exclusivity rules for singing/up-next)."""
        self._before_mutation(f"Set status: {new_status}")
        self.store.update_status(entry_id, new_status)
        self._after_mutation()

    def update_statuses(self, updates, label="Advance rotation"):
        """Apply several status changes as a single undoable action.

        ``updates`` is a list of ``(entry_id, status)`` pairs. The whole batch is
        one checkpoint + one revision bump, so e.g. the Play button (current →
        Now Singing, next → Up Next) is a single undo step rather than two. The
        per-status exclusivity rules still apply (each delegates to the store).
        """
        self._before_mutation(label)
        for entry_id, status in updates:
            self.store.update_status(entry_id, status)
        self._after_mutation()

    def mark_singing(self, entry_id):
        """Mark entry as 'Now Singing', clearing any other singing entries."""
        self.update_status(entry_id, "Now Singing")

    def mark_up_next(self, entry_id):
        """Mark entry as 'Up Next', clearing any other up-next entries."""
        self.update_status(entry_id, "Up Next")

    def delete_entry(self, entry_id):
        """Delete entry_id and recompact positions."""
        existing = self.store.get_entry(entry_id)
        who = existing["singer"] if existing else None
        self._before_mutation(f"Remove {who}" if who else "Remove entry")
        self.store.delete_entry(entry_id)
        self._after_mutation()

    def move_entry(self, entry_id, new_position):
        """Move entry_id to new_position, shifting surrounding entries."""
        self._before_mutation("Reorder queue")
        self.store.move_entry(entry_id, new_position)
        self._after_mutation()

    def reorder_by_ids(self, ordered_ids, label="Auto Order", checkpoint=True):
        """Apply a computed reordering of the visible queue as one undoable step.

        ``ordered_ids`` is the new order for the entries it names; they keep the set
        of position slots they currently occupy (Done rows stay put). Checkpoints
        once so a single Undo reverts the whole reorder. Returns True if anything
        changed (no checkpoint/rev-bump when it's already in order — avoids polluting
        the undo stack when Auto Order is a no-op).

        ``checkpoint=False`` skips the undo checkpoint — used when the caller has
        already checkpointed a wider action (e.g. a priority bump that both sets the
        bias AND re-weaves, so the whole thing is a single Undo).
        """
        # Peek without mutating: only checkpoint if the order actually changes, so a
        # no-op Auto Order doesn't pollute the undo stack.
        current = [e["id"] for e in self.store.get_entries()]
        target = [i for i in ordered_ids if i in set(current)]
        if target == current:
            return False
        if checkpoint:
            self._before_mutation(label)
        changed = self.store.reorder_by_ids(ordered_ids)
        if changed:
            self._after_mutation()
        return changed

    def link_file(self, entry_id, file_path):
        """Link a file to entry_id, auto-looking up duration from self.media."""
        duration = None
        if self.media is not None:
            entry = self.store.get_entry(entry_id)
            if entry is not None:
                media_entry = self.media.index.get(file_path)
                if media_entry is not None:
                    duration = media_entry.get("duration")
        entry = self.store.get_entry(entry_id)
        warning = self._version_warning_for(
            file_path, (entry or {}).get("song_artist"), entry_id)
        self._before_mutation("Link file")
        self.store.link_file(entry_id, file_path, duration, version_warning=warning)
        self._after_mutation()

    def unlink_file(self, entry_id):
        """Remove any linked file from entry_id."""
        self._before_mutation("Unlink file")
        self.store.unlink_file(entry_id)
        self._after_mutation()

    def set_download_status(self, entry_id, source, status, download_id=None):
        """Set download tracking fields on a rotation entry."""
        entry = self.store.set_download_status(entry_id, source, status, download_id)
        self._after_mutation()
        return entry

    def set_url_fallback(self, entry_id, url):
        """Set a URL fallback for browser mode playback."""
        entry = self.store.set_url_fallback(entry_id, url)
        self._after_mutation()
        return entry

    def complete_download(self, download_id, file_path, title=None):
        """Called by download worker when a rotation-linked download completes.

        If ``title`` is given and the entry's ``song_artist`` is empty, write the
        resolved download title into ``song_artist`` — so sing-UI submissions
        that omit artist/title display the YouTube/divebar title instead of a
        blank row. Never overwrites an existing value.
        """
        entry = self.store.get_entry_by_download_id(download_id)
        if entry is None:
            return None
        # Expected song = the entry's own text, read BEFORE the title backfill
        # below (a backfilled YouTube title would always "agree" with itself).
        warning = self._version_warning_for(file_path, entry.get("song_artist"), entry["id"])
        self.store.link_file(entry["id"], file_path, self._lookup_duration(file_path),
                             version_warning=warning)
        if title and not (entry.get("song_artist") or "").strip():
            self.store.update_entry(entry["id"], song_artist=title.strip())
        self.store.set_download_status(entry["id"], entry["download_source"], "complete")
        self._after_mutation()
        return self.store.get_entry(entry["id"])

    def _version_warning_for(self, file_path, expected_text, entry_id=None):
        """JSON ``version_warning`` for linking ``file_path`` to an entry whose
        song text is ``expected_text``, or None.

        Only YouTube downloads carry a second title to check: the original
        YouTube title kept in media_library.raw_original_name (the tidy-up
        rename can drop "(Simlish version)"). Warning only, never blocks; any
        lookup trouble → None so a link can never fail because of it.
        """
        try:
            if not file_path or not (expected_text or "").strip():
                return None
            lib = getattr(self.media, "media_library", None) if self.media is not None else None
            if lib is None:
                return None
            row = lib.get_by_path(file_path)
            if not row or row.get("source") != "youtube":
                return None
            parsed = variant_titles.parse_youtube_raw_name(row.get("raw_original_name"))
            if not parsed:
                return None
            video_id, channel, yt_title = parsed
            tags = variant_titles.contradiction(yt_title, expected_text, ignore_text=channel)
            if not tags:
                return None
            kinds = [k for k in variant_titles.KINDS if any(t.kind == k for t in tags)]
            logging.getLogger(__name__).info(
                "Version warning: entry %s — YouTube calls it '%s' (%s)",
                entry_id, yt_title, ", ".join(kinds))
            return json.dumps({
                "kind": kinds[0], "kinds": kinds,
                "phrases": sorted({t.phrase for t in tags}),
                "youtube_title": yt_title, "channel": channel, "video_id": video_id,
            })
        except Exception:  # noqa: BLE001 — a warning must never break a link
            return None

    def _lookup_duration(self, file_path):
        """Look up duration from media index, if available."""
        if self.media is not None and hasattr(self.media, 'index'):
            media_entry = self.media.index.get(file_path)
            if media_entry is not None:
                return media_entry.get("duration")
        return None

    def _backfill_durations(self, entries):
        """Queue a background probe for linked entries missing a duration.

        Each path is probed at most once per process, so a file ffprobe can't
        read isn't retried on every 2s poll.
        """
        for e in entries:
            path = e.get("file_path")
            if not path or e.get("duration"):
                continue
            with self._duration_seen_lock:
                if path in self._duration_seen:
                    continue
                self._duration_seen.add(path)
            self._duration_queue.put((e["id"], path))
            self._ensure_duration_worker()

    def _ensure_duration_worker(self):
        # Same lock the worker takes to exit, so an item queued while it is
        # shutting down is never stranded and two workers never start.
        with self._duration_seen_lock:
            if self._duration_worker is not None:
                return
            self._duration_worker = threading.Thread(
                target=self._duration_worker_loop, name="rotation-duration-probe", daemon=True)
            self._duration_worker.start()

    # While draining a backlog, UIs are told to re-render at most this often.
    _DURATION_REV_INTERVAL_S = 3.0
    # An idle worker exits after this long; get_rotation restarts it. Tests
    # shorten it so a test's worker is gone before the next test runs.
    _DURATION_IDLE_EXIT_S = 30

    def _duration_worker_loop(self):
        try:
            self._duration_worker_body()
        finally:
            with self._duration_seen_lock:
                if self._duration_worker is threading.current_thread():
                    self._duration_worker = None

    def _duration_worker_body(self):
        # Low priority: on Linux a per-thread nice also applies to the ffprobe
        # children this thread spawns, so probing never competes with playback
        # or request handling for CPU.
        try:
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        except (AttributeError, OSError):
            pass
        dirty = False
        last_bump = time.monotonic()
        while True:
            try:
                entry_id, path = self._duration_queue.get(
                    timeout=0.5 if dirty else self._DURATION_IDLE_EXIT_S)
            except queue.Empty:
                if dirty:
                    self._bump_rev_for_durations()
                    dirty = False
                    continue
                with self._duration_seen_lock:
                    if self._duration_queue.empty():
                        self._duration_worker = None
                        return  # idle — get_rotation restarts us when there's work
                continue
            try:
                if self._probe_and_store_duration(entry_id, path, bump=False):
                    dirty = True
            except Exception:
                logging.getLogger(__name__).exception("duration probe failed for %s", path)
            # Coalesce: every rev bump makes the KJ page and every singer phone
            # refetch the rotation, so a 30-song backfill must not cause 30.
            if dirty and time.monotonic() - last_bump >= self._DURATION_REV_INTERVAL_S:
                self._bump_rev_for_durations()
                dirty = False
                last_bump = time.monotonic()

    def _bump_rev_for_durations(self):
        """Display-only change: bump rev so UIs re-render, but skip push
        notifications (no queue position changed)."""
        try:
            self.store.bump_rev()
        except Exception:
            logging.getLogger(__name__).exception("rev bump failed")
        self._write_display_cache()

    def _probe_and_store_duration(self, entry_id, path, bump=True):
        """Resolve ``path``'s duration (media index, else ffprobe) and store it
        on the entry. Caches a probed value back into the media index so later
        links of the same file are instant. Returns the duration if it was
        stored, else None. ``bump=False`` leaves the rev bump to the caller."""
        duration = self._lookup_duration(path)
        if not duration:
            if not os.path.isfile(path):
                return None
            from mediainfo import probe_media_info
            info = probe_media_info(path)
            raw = info.get("duration") if info.get("ok") else None
            if not raw or raw <= 0:
                return None
            duration = int(round(raw))
            media_entry = getattr(self.media, "index", {}).get(path) if self.media is not None else None
            if media_entry is not None:
                media_entry.setdefault("duration", duration)
        if not self.store.set_duration_if_missing(entry_id, path, int(duration)):
            return None
        if bump:
            self._bump_rev_for_durations()
        return duration

    def set_gen_status(self, entry_id, job_id, status):
        """Set gen job tracking fields on a rotation entry."""
        entry = self.store.set_gen_status(entry_id, job_id, status)
        self._after_mutation()
        return entry

    def set_paid(self, entry_id, paid):
        """Set paid priority flag on a rotation entry."""
        self._before_mutation("Toggle paid")
        entry = self.store.set_paid(entry_id, paid)
        self._after_mutation()
        return entry

    @staticmethod
    def _bias_label(bias):
        """Undo-stack label for a priority change."""
        b = RotationStore._coerce_bias(bias)
        return "Bump up" if b > 0 else "Bump down" if b < 0 else "Reset priority"

    def set_priority_bias(self, entry_id, bias):
        """Set the Auto Order priority bias (bump up/down) on a single entry."""
        # Validate BEFORE checkpointing: an unknown id must 404 without leaving an
        # undo checkpoint behind (which would also wipe the redo stack).
        if self.store.get_entry(entry_id) is None:
            raise ValueError(f"Entry {entry_id} not found")
        self._before_mutation(self._bias_label(bias))
        entry = self.store.set_priority_bias(entry_id, bias)
        self._after_mutation()
        return entry

    def set_singer_priority_bias(self, name, bias):
        """Set the priority bias on every non-done entry for a singer."""
        self._before_mutation(f"{self._bias_label(bias)}: {name}")
        self.store.set_singer_priority_bias(name, bias)
        self._after_mutation()

    BEING_MADE_STATUS = "Being Made (!)"

    def mark_being_made(self, entry_id):
        """Flag a just-added make entry as not yet singable.

        Part of the approval that created the entry, so no separate undo
        checkpoint (undoing the add removes the entry anyway)."""
        self.store.update_status(entry_id, self.BEING_MADE_STATUS)
        self._after_mutation()

    # An entry in one of these states is on the mic or finished — never swap its
    # file out from under it.
    _NO_SWAP_STATUSES = ("now singing", "done", "left")

    def complete_gen_job(self, job_id, file_path):
        """Called by gen poller when a gen job completes and its file is on disk.

        Links the file and, if the entry was still "Being Made (!)", makes it
        singable ("Waiting"). Any other status (the KJ moved it on hold, it is
        already up, …) is the KJ's call and is left alone.

        If the singer chose the job's quick (draft) version and hasn't sung it
        yet, the full version replaces it (Andrew, 2026-09-26); once they're on
        the mic or done, the quick version stays and the full one waits in the
        library for next time."""
        with self._gen_link_lock:
            entry = self.store.get_entry_by_gen_job_id(job_id)
            if entry is None:
                return None
            quick = self.store.get_quick_version(job_id)
            linked = entry.get("file_path")
            # The KJ may have linked something by hand while gen was still
            # working — their choice wins. The one exception is the job's own
            # quick draft (chosen by the singer, or linked by hand from the
            # library): the full version replaces it unless it's on the mic/done.
            if not linked:
                self.store.link_file(entry["id"], file_path, self._lookup_duration(file_path))
            elif (quick and quick.get("file_path") == linked
                  and (entry.get("status") or "").lower() not in self._NO_SWAP_STATUSES):
                self.store.link_file(entry["id"], file_path, self._lookup_duration(file_path))
                self.store.upsert_quick_version(job_id, status="upgraded")
            self.store.set_gen_status(entry["id"], job_id, "complete")
            if (entry.get("status") or "") == self.BEING_MADE_STATUS:
                self.store.update_status(entry["id"], "Waiting")
            self._after_mutation()
            return self.store.get_entry(entry["id"])

    def notify_changed(self):
        """Bump the revision (KJ + singer UIs re-render) for a change made
        outside rotation_entries — e.g. a quick version landing on the box."""
        self._after_mutation()

    def use_quick_version(self, entry_id, label="Use quick version"):
        """Link a make-it entry's downloaded quick version and make it singable.

        Returns the updated entry. Raises ValueError (unknown entry / no ready
        quick version) or LookupError (the entry already has a file). Idempotent
        when the quick version is already the linked file."""
        with self._gen_link_lock:
            return self._use_quick_version_locked(entry_id, label)

    def _use_quick_version_locked(self, entry_id, label):
        entry = self.store.get_entry(entry_id)
        if entry is None:
            raise ValueError(f"Entry {entry_id} not found")
        quick = self.store.get_quick_version(entry.get("gen_job_id"))
        path = (quick or {}).get("file_path")
        if not quick or quick.get("status") not in ("ready", "chosen") or not path:
            raise ValueError("No quick version is ready for this entry")
        if entry.get("file_path"):
            if entry["file_path"] == path:
                return entry
            raise LookupError("Entry already has a file linked")
        if not os.path.exists(path):
            raise ValueError("Quick version file is missing")
        self._before_mutation(label)
        self.store.link_file(entry_id, path, self._lookup_duration(path))
        if (entry.get("status") or "") == self.BEING_MADE_STATUS:
            self.store.update_status(entry_id, "Waiting")
        self.store.upsert_quick_version(
            entry["gen_job_id"], status="chosen",
            chosen_at=time.strftime("%Y-%m-%d %H:%M:%S"))
        self._after_mutation()
        return self.store.get_entry(entry_id)

    def archive_rotation(self):
        """Archive all current entries and reset the rotation.

        Clears undo/redo history too — it is session-scoped and the archived
        rotation lives safely in ``rotation_archive``.

        Returns the number of entries archived.
        """
        count = self.store.archive()
        self.store.clear_history()
        self._after_mutation()
        return count

    def restore_from_sheet(self):
        """Restore rotation from Google Sheet (emergency recovery).

        Raises RuntimeError if SheetSync is not configured.
        Returns number of entries imported.
        """
        if self.sync is None:
            raise RuntimeError("SheetSync is not configured; cannot restore from sheet")
        # Checkpoint first so an emergency sheet restore is itself undoable.
        self._before_mutation("Restore from sheet")
        count = self.sync.restore_from_sheet()
        self._after_mutation()
        return count

    def restore_entries(self, entries):
        """Atomically replace rotation with a snapshot (legacy direct restore)."""
        self.store.restore_entries(entries)
        self._after_mutation()

    # ------------------------------------------------------------------
    # Undo / redo (server-side, shared across all clients)
    # ------------------------------------------------------------------

    def undo(self):
        """Apply the most recent undo snapshot. Returns the store result dict."""
        result = self.store.undo()
        if result.get("ok"):
            self._after_mutation()
        return result

    def redo(self):
        """Re-apply the most recent redo snapshot. Returns the store result dict."""
        result = self.store.redo()
        if result.get("ok"):
            self._after_mutation()
        return result

    def preview_undo(self):
        """Return the diff an undo would apply, without applying it."""
        return self._preview_history(self.store.peek_undo())

    def preview_redo(self):
        """Return the diff a redo would apply, without applying it."""
        return self._preview_history(self.store.peek_redo())

    def _preview_history(self, peek):
        if peek is None:
            return {"ok": False, "reason": "empty"}
        current = self.store.get_all_entries()
        return {
            "ok": True,
            "label": peek["label"],
            "diff": diff_entries(current, peek["entries"]),
            "counts": self.store.history_counts(),
        }

    def history_status(self):
        """Return undo/redo depth + labels for surfacing on the UI buttons."""
        return self.store.history_counts()

    def get_singer_stats(self):
        """Return per-singer aggregate stats."""
        return self.store.get_singer_stats()

    def rename_singer(self, old_name, new_name):
        """Rename a singer across all entries."""
        self._before_mutation(f"Rename {old_name} → {new_name}")
        self.store.rename_singer(old_name, new_name)
        self._after_mutation()

    def rename_singer_in_entries(self, old_name, new_name, entry_ids):
        """Rename a singer within a specific set of entries (self-service scope)."""
        self._before_mutation(f"Rename {old_name} → {new_name}")
        self.store.rename_singer_in_entries(old_name, new_name, entry_ids)
        self._after_mutation()

    def merge_singers(self, source_name, target_name):
        """Merge source singer into target across all entries."""
        self._before_mutation(f"Merge {source_name} → {target_name}")
        self.store.merge_singers(source_name, target_name)
        self._after_mutation()

    def set_singer_status(self, name, new_status):
        """Set status on all non-done entries for a singer."""
        self._before_mutation(f"Set {name}: {new_status}")
        self.store.set_singer_status(name, new_status)
        self._after_mutation()

    def mark_singer_left(self, name):
        """Mark a singer as having left (session-scoped meta flag)."""
        self._before_mutation(f"{name} left")
        self.store.mark_singer_left(name)
        self._after_mutation()

    def unmark_singer_left(self, name):
        """Remove a singer from the left set."""
        self._before_mutation(f"{name} back")
        self.store.unmark_singer_left(name)
        self._after_mutation()

    def split_singer(self, source_name, new_name, entry_ids):
        """Reassign specific entries from source_name to new_name."""
        self._before_mutation(f"Split {source_name}")
        self.store.split_singer(source_name, new_name, entry_ids)
        self._after_mutation()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _before_mutation(self, label=None):
        """Checkpoint the current rotation for undo before a user-facing edit.

        Best-effort: a history failure must never block the actual rotation
        operation (same principle as the push dispatcher in _after_mutation).
        """
        try:
            self.store.checkpoint(label)
        except Exception:
            import logging
            logging.getLogger(__name__).exception("undo checkpoint failed")

    def _after_mutation(self):
        """Bump the revision counter, write display cache, trigger sync, notify push."""
        try:
            self.store.bump_rev()
        except Exception:
            import logging
            logging.getLogger(__name__).exception("rev bump failed")
        self._write_display_cache()
        if self.push_dispatcher is not None:
            try:
                self.push_dispatcher.notify_rotation_changed()
            except Exception:
                # Push is non-critical — never let a dispatcher bug block rotation ops.
                import logging
                logging.getLogger(__name__).exception("push dispatch notify failed")
        if self.history_outbox is not None:
            try:
                # Only wakes the outbox thread; it scans + delivers off this path.
                self.history_outbox.notify_rotation_changed()
            except Exception:
                # Never let history sync block rotation ops (and it's not page-worthy).
                import logging
                logging.getLogger(__name__).warning(
                    "history outbox notify failed", exc_info=True)
        if self.sync is not None:
            # Fire-and-forget: sync runs in its own daemon thread already.
            # Calling sync_now() here would block; instead, the background
            # thread will pick up the change within sync_interval seconds.
            # For an immediate push, callers can call self.sync.sync_now().
            pass

    def _write_display_cache(self):
        """Write current rotation to a local JSON file for the conky display.

        Uses an atomic tmp-file + os.replace write to avoid partial reads.
        Silently swallows all errors (best-effort).
        """
        try:
            entries = self.store.get_entries()
            queue = [
                {
                    "singer": e["singer"],
                    "song_artist": e["song_artist"],
                    "status": e["status"],
                    "paid": bool(e["paid"]),
                    "priority_bias": e["priority_bias"],
                }
                for e in entries
            ]
            stats = self.store.get_stats()
            data = {
                "queue": queue,
                "stats": stats,
                "updated": time.time(),
            }
            tmp = ROTATION_CACHE_FILE + ".tmp"
            with open(tmp, "w") as f:
                json.dump(data, f)
            os.replace(tmp, ROTATION_CACHE_FILE)
        except Exception:
            pass  # Best-effort; display will fall back to sheet polling
