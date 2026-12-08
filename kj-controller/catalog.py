"""ExternalCatalog: SQLite FTS5-backed searchable catalog for external media."""

import os
import re
import sqlite3
import threading
import unicodedata

import fuzzy_match
from sqlite_conn import ThreadLocalConnection
from text_normalize import (
    normalize as _normalize_for_search,
    index_text as _index_text,
    fts_match_query as _fts5_safe_query,
    fts_supplement_queries as _fts5_supplement_queries,
    SUPPLEMENT_WINDOW as _SUPPLEMENT_WINDOW,
    supplement_row_ok as _supplement_row_ok,
    tokens as _query_tokens,
    LATIN_SPECIAL_MAP,  # re-export for any external importers
    NORMALIZER_VERSION,  # noqa: F401 (re-export for any external importers)
    SEARCH_INDEX_VERSION,
)

# Fuzzy fallback tunables live in fuzzy_match (shared with the media-index
# search in routes.unified_search). Re-exported here for backward compat.
FUZZY_SCORE_CUTOFF = fuzzy_match.FUZZY_SCORE_CUTOFF
FUZZY_SHORT_QUERY_CUTOFF = fuzzy_match.FUZZY_SHORT_QUERY_CUTOFF


def parse_karaoke_filename(filename):
    """Parse karaoke filename into (disc_id, artist, title) components.

    Splits on ' - ' delimiter:
    - 3+ parts: disc_id - artist - title (title may contain ' - ')
    - 2 parts: heuristic — if first part has digits, treat as disc_id
    - 1 part: entire stem as title
    """
    stem = os.path.splitext(filename)[0]
    parts = stem.split(' - ', 2)

    if len(parts) >= 3:
        return (parts[0].strip(), parts[1].strip(), parts[2].strip())
    elif len(parts) == 2:
        first, second = parts[0].strip(), parts[1].strip()
        if re.search(r'\d', first):
            return (first, '', second)
        else:
            return ('', first, second)
    else:
        return ('', '', stem.strip())


def _detect_format(filename):
    """Return format string from filename extension."""
    ext = os.path.splitext(filename)[1].lower()
    format_map = {
        '.zip': 'cdg+mp3',
        '.mp4': 'mp4',
        '.mkv': 'mkv',
        '.avi': 'avi',
        '.webm': 'webm',
        '.mov': 'mov',
        '.mp3': 'mp3',
        '.cdg': 'cdg',
    }
    return format_map.get(ext, ext.lstrip('.') if ext else 'unknown')


class ExternalCatalog:
    """SQLite FTS5-backed catalog for external media files."""

    def __init__(self, config, db_path=None):
        self.config = config
        self.db_path = db_path or config.get(
            'external_catalog_db',
            os.path.join(os.path.dirname(os.path.abspath(__file__)), 'external_media.db')
        )
        self._conns = None
        # Serializes the whole-index writers (build_from_file_list,
        # rebuild_fts). Both run one long write transaction; without this a
        # second writer fails at once with "database is locked" — as the deploy
        # hook's POST /catalog/build did while start_app's background reindex
        # ran (2026-10-16). With it, the second simply waits its turn.
        self._write_lock = threading.Lock()

    @property
    def _conn(self):
        """This thread's open connection, or None."""
        return self._conns.current() if self._conns else None

    def _get_conn(self):
        """Lazy per-thread SQLite connection with WAL mode and optimized settings.

        Per-thread because Flask serves requests on several threads and a shared
        connection intermittently returned None from fetchone() under load.
        """
        if self._conns is None:
            self._conns = ThreadLocalConnection(self.db_path, pragmas=(
                "journal_mode=WAL", "cache_size=-8192", "synchronous=NORMAL"))
        return self._conns.get()

    def is_available(self):
        """Check if database exists and has data."""
        if not os.path.exists(self.db_path):
            return False
        try:
            conn = self._get_conn()
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='media'"
            ).fetchone()
            if not row:
                return False
            count = conn.execute("SELECT COUNT(*) FROM media").fetchone()[0]
            return count > 0
        except sqlite3.Error:
            return False

    def init_schema(self):
        """Create tables, FTS5 virtual table, and sync triggers."""
        conn = self._get_conn()
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS media (
                id INTEGER PRIMARY KEY,
                path TEXT UNIQUE NOT NULL,
                filename TEXT NOT NULL,
                folder TEXT NOT NULL,
                disc_id TEXT,
                artist TEXT,
                title TEXT,
                format TEXT NOT NULL
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS media_fts USING fts5(
                artist, title, disc_id,
                content='media', content_rowid='id',
                tokenize='unicode61 remove_diacritics 2'
            );

            -- Standalone (NOT content='') trigram index over normalized
            -- "artist title" for substring/fuzzy candidate lookup. Standalone
            -- so plain "DELETE FROM media_trigram" works during rebuild.
            CREATE VIRTUAL TABLE IF NOT EXISTS media_trigram USING fts5(
                norm_text, tokenize='trigram'
            );

            CREATE TABLE IF NOT EXISTS catalog_meta (
                key TEXT PRIMARY KEY,
                value TEXT
            );

            -- WARNING: these triggers feed RAW artist/title to media_fts, but the
            -- index actually stores NORMALIZED tokens (see _flush_batch /
            -- rebuild_fts, which write text_normalize.index_text(...) output and
            -- bypass these triggers by dropping them during build). The triggers
            -- exist only so ad-hoc INSERTs stay roughly indexed. Do NOT add a
            -- production path that does individual DELETE/UPDATE on `media`: the
            -- 'delete' command here passes raw text that won't match the stored
            -- normalized postings, leaving orphans. If individual mutation is ever
            -- needed, normalize inside these triggers first.
            CREATE TRIGGER IF NOT EXISTS media_ai AFTER INSERT ON media BEGIN
                INSERT INTO media_fts(rowid, artist, title, disc_id)
                VALUES (new.id, new.artist, new.title, new.disc_id);
            END;

            CREATE TRIGGER IF NOT EXISTS media_ad AFTER DELETE ON media BEGIN
                INSERT INTO media_fts(media_fts, rowid, artist, title, disc_id)
                VALUES ('delete', old.id, old.artist, old.title, old.disc_id);
            END;

            CREATE TRIGGER IF NOT EXISTS media_au AFTER UPDATE ON media BEGIN
                INSERT INTO media_fts(media_fts, rowid, artist, title, disc_id)
                VALUES ('delete', old.id, old.artist, old.title, old.disc_id);
                INSERT INTO media_fts(rowid, artist, title, disc_id)
                VALUES (new.id, new.artist, new.title, new.disc_id);
            END;
        """)

    def build_from_file_list(self, path, mount_replace=None, callback=None,
                             skip_paths=None):
        """Parse a text file of paths and batch-insert into the catalog.

        Args:
            path: Path to text file with one file path per line.
            mount_replace: Tuple of (old_prefix, new_prefix) for path rewriting.
                          e.g. ('/Volumes/Nomad4TBOne/', '/mnt/Nomad4TBOne/')
            callback: Optional function called with (count,) after each batch.
            skip_paths: Optional set of (rewritten) file paths to leave out:
                        songs the KJ archived out of the library. The file list
                        is a static manifest, so without this a rebuild would
                        bring an archived song back. Compared in NFC.

        Returns:
            Number of entries inserted.

        The whole build runs as ONE transaction (no intermediate commits).
        The live catalog once sat truncated at exactly 240,000/398,446 rows
        because an auto-deploy service restart killed the in-app build
        mid-ingest and per-batch commits made the partial state durable —
        and invisible (a clean batch multiple looks complete). With a single
        transaction, a killed process (WAL rollback on next open) or a raised
        error (explicit rollback below) leaves the PREVIOUS catalog fully
        intact, and concurrent readers see the old data until the commit.
        """
        with self._write_lock:
            conn = self._get_conn()
            self.init_schema()
            try:
                total = self._build_all(conn, path, mount_replace, callback,
                                        skip_paths)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            return total

    def _build_all(self, conn, path, mount_replace, callback, skip_paths=None):
        """All mutating build steps; the caller owns the transaction."""
        skip = {unicodedata.normalize("NFC", p) for p in (skip_paths or ())}
        # Drop ALL sync triggers during build. We populate media_fts manually
        # with NORMALIZED text, but the triggers feed RAW text. For an
        # external-content FTS5 table the 'delete' command requires the text it
        # is given to tokenize to the SAME terms that were indexed; raw vs.
        # normalized diverge (apostrophes, '&'->'and', case) and corrupt the
        # index ("database disk image is malformed"). So we manage the index
        # ourselves here and recreate the triggers afterwards.
        conn.execute("DROP TRIGGER IF EXISTS media_ai")
        conn.execute("DROP TRIGGER IF EXISTS media_ad")
        conn.execute("DROP TRIGGER IF EXISTS media_au")

        # Clear existing data. media_fts is an external-content table, so
        # "DELETE FROM media_fts" is a silent no-op — use the special
        # 'delete-all' command to actually empty the inverted index.
        conn.execute("DELETE FROM media")
        conn.execute("INSERT INTO media_fts(media_fts) VALUES('delete-all')")
        # media_trigram is a STANDALONE fts5 table, so a plain DELETE works.
        conn.execute("DELETE FROM media_trigram")

        batch = []
        batch_size = 5000
        total = 0

        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue

                file_path = line
                if mount_replace:
                    old_prefix, new_prefix = mount_replace
                    if file_path.startswith(old_prefix):
                        file_path = new_prefix + file_path[len(old_prefix):]

                if skip and unicodedata.normalize("NFC", file_path) in skip:
                    continue  # archived out of the library by the KJ

                filename = os.path.basename(file_path)
                if not os.path.splitext(filename)[1]:
                    continue  # Skip directories and extensionless entries
                folder = os.path.dirname(file_path)
                fmt = _detect_format(filename)
                disc_id, artist, title = parse_karaoke_filename(filename)

                batch.append((file_path, filename, folder, disc_id, artist, title, fmt))

                if len(batch) >= batch_size:
                    self._flush_batch(conn, batch)
                    total += len(batch)
                    if callback:
                        callback(total)
                    batch = []

        if batch:
            self._flush_batch(conn, batch)
            total += len(batch)
            if callback:
                callback(total)

        # Recreate sync triggers for any future individual mutations.
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS media_ai AFTER INSERT ON media BEGIN
                INSERT INTO media_fts(rowid, artist, title, disc_id)
                VALUES (new.id, new.artist, new.title, new.disc_id);
            END
        """)
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS media_ad AFTER DELETE ON media BEGIN
                INSERT INTO media_fts(media_fts, rowid, artist, title, disc_id)
                VALUES ('delete', old.id, old.artist, old.title, old.disc_id);
            END
        """)
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS media_au AFTER UPDATE ON media BEGIN
                INSERT INTO media_fts(media_fts, rowid, artist, title, disc_id)
                VALUES ('delete', old.id, old.artist, old.title, old.disc_id);
                INSERT INTO media_fts(rowid, artist, title, disc_id)
                VALUES (new.id, new.artist, new.title, new.disc_id);
            END
        """)

        # Stamp the normalizer version the index was built with, so we can
        # later detect a stale index after a SEARCH_INDEX_VERSION bump.
        conn.execute(
            "INSERT OR REPLACE INTO catalog_meta(key, value) VALUES('normalizer_version', ?)",
            (SEARCH_INDEX_VERSION,),
        )
        return total

    def _flush_batch(self, conn, batch):
        """Insert batch into media table and normalized text into FTS index."""
        conn.executemany(
            "INSERT OR IGNORE INTO media (path, filename, folder, disc_id, artist, title, format) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            batch
        )
        # Get IDs and insert normalized text into FTS
        paths = [row[0] for row in batch]
        placeholders = ','.join('?' * len(paths))
        rows = conn.execute(
            f"SELECT id, artist, title, disc_id FROM media WHERE path IN ({placeholders})",
            paths
        ).fetchall()
        conn.executemany(
            "INSERT INTO media_fts(rowid, artist, title, disc_id) VALUES (?, ?, ?, ?)",
            # artist/title carry index_text (normalized + joined word pairs) so
            # "overthinking" finds "(Over)Thinking"; disc_id stays plain.
            [(r[0], _index_text(r[1] or ''), _index_text(r[2] or ''),
              _normalize_for_search(r[3] or '')) for r in rows]
        )
        # Populate the trigram candidate index over normalized "artist title"
        # so a fresh build is immediately fuzzy/substring-search ready.
        conn.executemany(
            "INSERT INTO media_trigram(rowid, norm_text) VALUES (?, ?)",
            [(r[0], _normalize_for_search(((r[1] or '') + ' ' + (r[2] or '')).strip()))
             for r in rows]
        )
        # No commit here — the caller (build_from_file_list) owns the
        # transaction so an interrupted build never persists a partial state.

    def get_by_path(self, path):
        """Row for an exact file path, tolerant of NFC/NFD unicode variants.

        Rotation rows and the catalog were built from the same file list, but
        macOS-era lists can carry NFD while runtime paths are NFC (or vice
        versa) — try the raw path first, then both normal forms.
        """
        if not path or not self.is_available():
            return None
        conn = self._get_conn()
        variants = [path]
        for form in ("NFC", "NFD"):
            v = unicodedata.normalize(form, path)
            if v not in variants:
                variants.append(v)
        for v in variants:
            try:
                row = conn.execute(
                    "SELECT path, filename, folder, disc_id, artist, title, format "
                    "FROM media WHERE path = ?", (v,)
                ).fetchone()
            except sqlite3.OperationalError:
                return None
            if row:
                return dict(row)
        return None

    def remove_path(self, path):
        """Remove one file's row from the catalog and both search indexes.

        Returns the removed row as a dict, or None when the path isn't indexed.

        A plain ``DELETE FROM media`` is NOT safe here: the ``media_ad`` trigger
        feeds RAW artist/title to the FTS 'delete' command, but the index holds
        NORMALIZED tokens, so it would leave orphan postings. Instead, in one
        transaction: drop the trigger, issue the 'delete' with the same
        normalized text the build indexed, delete the trigram row and the media
        row, then recreate the trigger from its saved SQL.
        """
        if not path:
            return None
        with self._write_lock:
            conn = self._get_conn()
            variants = [path]
            for form in ("NFC", "NFD"):
                v = unicodedata.normalize(form, path)
                if v not in variants:
                    variants.append(v)
            row = None
            for v in variants:
                row = conn.execute(
                    "SELECT id, path, filename, folder, disc_id, artist, title, format "
                    "FROM media WHERE path = ?", (v,)).fetchone()
                if row:
                    break
            if not row:
                return None
            trig = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='trigger' AND name='media_ad'"
            ).fetchone()
            if conn.in_transaction:
                conn.commit()
            try:
                # Explicit BEGIN: with Python's default isolation a leading DDL
                # statement autocommits, so a failure later would leave the
                # trigger dropped. Inside BEGIN the whole thing rolls back.
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DROP TRIGGER IF EXISTS media_ad")
                conn.execute(
                    "INSERT INTO media_fts(media_fts, rowid, artist, title, disc_id) "
                    "VALUES ('delete', ?, ?, ?, ?)",
                    (row["id"], _index_text(row["artist"] or ''),
                     _index_text(row["title"] or ''),
                     _normalize_for_search(row["disc_id"] or '')))
                conn.execute("DELETE FROM media_trigram WHERE rowid = ?", (row["id"],))
                conn.execute("DELETE FROM media WHERE id = ?", (row["id"],))
                if trig and trig[0]:
                    conn.execute(trig[0])
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            return dict(row)

    def search(self, query, limit=50, offset=0):
        """Full-text search using FTS5 MATCH with LIKE fallback.

        Returns list of dicts with path, filename, folder, disc_id, artist, title, format.
        FTS5 handles most queries fast; LIKE fallback catches punctuation
        mismatches (e.g. "Sheeps" vs "Sheep's").
        """
        normalized = _normalize_for_search(query)
        fts_query = _fts5_safe_query(normalized)
        if not fts_query:
            return []

        conn = self._get_conn()
        sql = ("SELECT m.path, m.filename, m.folder, m.disc_id, m.artist, m.title, m.format "
               "FROM media_fts f "
               "JOIN media m ON f.rowid = m.id "
               "WHERE media_fts MATCH ? "
               "ORDER BY rank "
               "LIMIT ? OFFSET ?")
        try:
            rows = [dict(r) for r in conn.execute(sql, (fts_query, limit, offset)).fetchall()]
        except sqlite3.OperationalError:
            rows = []
        # Other spellings of the title — vowel-dropped ("Thnks Fr Th Mmrs" for
        # "thanks for the memories") or joined ("Pawnshop" for "pawn shop") —
        # come AFTER the ordinary matches (first page only), so they can't
        # push those out of the limit.
        if offset == 0:
            seen = {r["path"] for r in rows}
            for match, dropped_only in _fts5_supplement_queries(normalized):
                added = 0
                try:
                    # Over-fetch: the title filter runs after the SQL LIMIT.
                    cands = conn.execute(sql, (match, max(limit * 5, _SUPPLEMENT_WINDOW), 0)).fetchall()
                except sqlite3.OperationalError:
                    continue
                for r in cands:
                    if added >= limit:
                        break
                    if r["path"] in seen or not _supplement_row_ok(
                            normalized, r["artist"], r["title"], dropped_only):
                        continue
                    seen.add(r["path"])
                    rows.append(dict(r))
                    added += 1
        if rows:
            return rows

        # LIKE fallback: strip punctuation from query terms and match against
        # artist/title with punctuation stripped. Handles cases like
        # "Sheeps" matching "Sheep's" where FTS5 tokenization diverges.
        like_rows = self._like_fallback(normalized, limit, offset)
        if like_rows:
            return like_rows
        return self._fuzzy_search(query, limit, offset)

    def _like_fallback(self, query, limit, offset):
        """Fallback search using LIKE with punctuation stripped."""
        terms = _query_tokens(query)
        if not terms:
            return []
        # Build WHERE clause: each term must appear in artist||title with
        # punctuation removed (using SQLite REPLACE for common punctuation)
        strip_expr = "LOWER(REPLACE(REPLACE(REPLACE(COALESCE(artist,'') || ' ' || COALESCE(title,''), '''', ''), '-', ' '), '.', ''))"
        conditions = []
        params = []
        for term in terms:
            conditions.append(f"{strip_expr} LIKE ?")
            params.append(f"%{term.lower()}%")
        params.extend([limit, offset])
        conn = self._get_conn()
        try:
            rows = conn.execute(
                "SELECT path, filename, folder, disc_id, artist, title, format "
                "FROM media "
                f"WHERE {' AND '.join(conditions)} "
                "LIMIT ? OFFSET ?",
                params,
            ).fetchall()
            return [dict(row) for row in rows]
        except sqlite3.OperationalError:
            return []

    def _fuzzy_search(self, query, limit, offset=0):
        """Fuzzy fallback using rapidfuzz WRatio over trigram candidates.

        Only called when both FTS5 MATCH and LIKE fallback return nothing.
        Uses the trigram index to retrieve candidates (typo-tolerant recall),
        then gates each on full token coverage via fuzzy_match.score.

        Precision gate: EVERY significant query token (len>=4) must be covered
        by the candidate text — verbatim/substring or within a small edit
        distance (fuzzy_match._token_covered). This prevents WRatio's
        partial_ratio component from producing false positives where query
        words are simply missing from the candidate.

        Ranking: overlap first (real-word agreement), then WRatio score.
        """
        norm_q = _normalize_for_search(query)
        if len(norm_q) < 3:
            return []
        q_sig = fuzzy_match.significant_tokens(norm_q)
        candidates = self._trigram_candidates(
            query, limit=max(200, (limit + offset) * 20))
        scored = []
        for c in candidates:
            hay = _normalize_for_search(
                ((c.get("artist") or "") + " " + (c.get("title") or "")).strip()
            )
            res = fuzzy_match.score(norm_q, hay, q_sig=q_sig)
            if res is None:
                continue
            overlap, wratio = res
            scored.append((overlap, wratio, c))
        # Rank by overlap first (real-word agreement), then fuzzy score.
        scored.sort(key=lambda s: (s[0], s[1]), reverse=True)
        return [c for _, _, c in scored[offset:offset + limit]]

    def normalizer_version(self):
        """Return the SEARCH_INDEX_VERSION string the index was built with
        (or None). Pre-``index_text`` builds stored a bare NORMALIZER_VERSION
        ("3"), which never equals the current "3.N" — so they read as stale."""
        conn = self._get_conn()
        try:
            row = conn.execute(
                "SELECT value FROM catalog_meta WHERE key='normalizer_version'"
            ).fetchone()
            return str(row[0]) if row else None
        except sqlite3.Error:
            return None

    def index_is_stale(self):
        """True when the FTS index was built with a different normalizer or
        index-text revision."""
        return self.normalizer_version() != SEARCH_INDEX_VERSION

    def rebuild_fts(self, callback=None, batch_size=5000, only_if_stale=False):
        """Rebuild media_fts + media_trigram from the media table using the
        current normalizer + index_text, then restamp SEARCH_INDEX_VERSION.

        Returns the number of media rows reindexed.

        Runs as ONE transaction (same rationale as build_from_file_list): an
        interrupted reindex must leave the previous FTS/trigram index intact,
        not a half-empty one.

        ``only_if_stale``: re-check staleness once the write lock is held and
        return None if a concurrent full build already brought the index up
        to date (avoids a redundant reindex right after one).
        """
        with self._write_lock:
            if only_if_stale and not self.index_is_stale():
                return None
            return self._rebuild_fts_locked(callback, batch_size)

    def _rebuild_fts_locked(self, callback, batch_size):
        conn = self._get_conn()
        try:
            # media_fts is external-content: "DELETE FROM media_fts" is a
            # silent no-op, so use the special 'delete-all' command to clear
            # the inverted index. media_trigram is standalone, so a plain
            # DELETE works there.
            conn.execute("INSERT INTO media_fts(media_fts) VALUES('delete-all')")
            conn.execute("DELETE FROM media_trigram")
            rows = conn.execute(
                "SELECT id, artist, title, disc_id FROM media"
            ).fetchall()
            total = len(rows)
            for start in range(0, total, batch_size):
                chunk = rows[start:start + batch_size]
                conn.executemany(
                    "INSERT INTO media_fts(rowid, artist, title, disc_id) VALUES (?,?,?,?)",
                    [(r[0], _index_text(r[1] or ''),
                      _index_text(r[2] or ''),
                      _normalize_for_search(r[3] or '')) for r in chunk],
                )
                conn.executemany(
                    "INSERT INTO media_trigram(rowid, norm_text) VALUES (?,?)",
                    [(r[0], _normalize_for_search(((r[1] or '') + ' ' + (r[2] or '')).strip()))
                     for r in chunk],
                )
                if callback:
                    callback(min(start + batch_size, total), total)
            conn.execute(
                "INSERT OR REPLACE INTO catalog_meta(key,value) VALUES('normalizer_version', ?)",
                (SEARCH_INDEX_VERSION,),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        return total

    def _trigram_candidates(self, query, limit=200):
        """Return candidate rows via the trigram index (substring/fuzzy-friendly).

        Builds the query's overlapping 3-grams and OR-matches them against the
        index. OR (rather than an exact phrase MATCH of the whole query) is what
        makes this typo-tolerant: a single transposition/insertion only breaks a
        couple of trigrams, but the rest still hit. This is a *candidate* set
        meant to be re-ranked downstream, so recall matters more than precision.
        """
        norm = _normalize_for_search(query)
        if len(norm) < 3:
            return []
        trigrams = {norm[i:i + 3] for i in range(len(norm) - 2)}
        # Quote each trigram so '"' / special chars can't break the MATCH syntax.
        match_expr = ' OR '.join('"' + t.replace('"', '""') + '"' for t in trigrams)
        conn = self._get_conn()
        try:
            # ORDER BY rank (bm25): with an OR-of-trigrams query against a 415K-row
            # index, an unordered LIMIT returns arbitrary rows and the true match
            # is often outside the cap (verified: a typo'd query missed its target
            # at LIMIT 200 unranked, hit it ranked). Ranking puts the densest
            # trigram-overlap rows first so a modest LIMIT stays effective.
            rows = conn.execute(
                "SELECT m.path, m.filename, m.folder, m.disc_id, m.artist, m.title, m.format "
                "FROM media_trigram t JOIN media m ON t.rowid = m.id "
                "WHERE t.norm_text MATCH ? ORDER BY rank LIMIT ?",
                (match_expr, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.OperationalError:
            return []

    def count(self):
        """Return total number of entries in the catalog."""
        conn = self._get_conn()
        return conn.execute("SELECT COUNT(*) FROM media").fetchone()[0]

    def stats(self):
        """Return catalog statistics: total count and breakdown by format."""
        conn = self._get_conn()
        total = conn.execute("SELECT COUNT(*) FROM media").fetchone()[0]
        rows = conn.execute(
            "SELECT format, COUNT(*) as cnt FROM media GROUP BY format ORDER BY cnt DESC"
        ).fetchall()
        by_format = {row['format']: row['cnt'] for row in rows}
        return {'total': total, 'by_format': by_format}

    def close(self):
        """Close every thread's database connection."""
        if self._conns:
            self._conns.reset()
