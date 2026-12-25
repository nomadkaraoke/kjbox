"""Flask Blueprint with all route handlers."""

import concurrent.futures
import release_replacements
import glob
import json
import logging
import os
import queue
import random
import re
import struct
import subprocess
import tempfile
import threading
import time
import unicodedata

from flask import Blueprint, Response, current_app, jsonify, render_template, request, send_file, send_from_directory

import divebar
import filler_library
import fuzzy_match
import karaoke_nerds
import library_archive
import library_media
import mediainfo
import local_grouping
import text_normalize
from text_normalize import normalize as _normalize_text, tokens as _tokens, group_key as _group_key, \
    result_group_key as _result_group_key
import variant_titles
import version_priority
import sing_resolve
import youtube_breaker
import youtube_health
import youtube_search
from external_media_monitor import ExternalMediaMonitor
from config import APP_DIR, RENDER_MODE_MPV, RENDER_MODES, load_config, save_config_value
from playback import RendererSwitchRejected
from sing import get_event_url, sync_event_url_overlays
from sleep_mode import SleepManager
from utils import log_message, build_divebar_filename, divebar_ext, existing_unicode_variant
from naming import youtube_id_from_url, media_id_for, classify_source, SOURCE_MASTER
from preview import parse_range

# --- Browser mode state ---
# Tracks whether the system is in Browser mode (Chromium) vs VLC mode (default).
# This is module-level so it survives across requests but resets on service restart.
_browser_mode = False

# Cap on typo-tolerant local media-index matches appended per search, so a loose
# query can't flood the picker with weak fuzzy hits (exact matches are uncapped).
LOCAL_FUZZY_LIMIT = 10

routes_bp = Blueprint('routes', __name__)


def _check_sleep_mode():
    """Return a 409 JSON response if sleep mode is active, else None."""
    sleep_mgr = getattr(current_app, 'sleep_manager', None)
    if sleep_mgr and sleep_mgr.is_sleeping():
        return jsonify({
            "error": "Sleep mode is active. Disable sleep mode first."
        }), 409
    return None


# --- Search-result grouping (for the singer-facing /sing/search) -----------
#
# Two results share a group key iff their normalized (artist, title) forms are
# byte-equal. No fuzzy matching in v1 — see
# docs/archive/2026-04-23-song-selection-ux-master-plan.md decision #1.

def _normalize_song_key(artist, title):
    """Deterministic (artist, title) → group key for collapsing search results.

    Delegates to the shared normalizer (``text_normalize.group_key``) so the
    singer-facing grouping uses the exact same canonical space as catalog
    indexing and FTS query building. The shared normalizer lowercases, folds
    diacritics/Latin specials, strips feat./ft./featuring qualifiers, expands
    ``&``/``+`` to "and", drops apostrophes, canonicalizes numbers, etc.

    Note (decision D4): bracketed qualifiers such as ``(Live)`` /
    ``[Radio Edit]`` are intentionally NOT stripped, so distinct versions stay
    distinguishable. Grouping is therefore more granular than the legacy key.

    None-safe — callers pass parsed filename fields that may be missing.
    """
    return _group_key(artist, title)


def _record_play_stat(validated_path, entry_id):
    """Best-effort: credit one play for the media_id at validated_path. Never raises."""
    try:
        stats = getattr(current_app, 'stats', None)
        ml = getattr(current_app, 'media_library', None)
        if not stats:
            return
        row = ml.get_by_path(validated_path) if ml else None
        media_id = (row or {}).get('media_id')
        artist = (row or {}).get('artist')
        title = (row or {}).get('title')
        if not media_id:
            from naming import extract_media_id
            media_id = extract_media_id(os.path.basename(validated_path))
        if not media_id and library_media.is_library_path(
                validated_path, getattr(current_app, 'kj_config', None)):
            # SSD/library file with no row yet: hash + materialize off-thread —
            # a cold multi-hundred-MB MP4 must never stall /play (design D3).
            library_media.run_async(
                _record_library_play, current_app._get_current_object(),
                validated_path, entry_id)
            return
        if not media_id:
            return
        singer = None
        rotation = getattr(current_app, 'rotation', None)
        if entry_id and rotation:
            entry = rotation.store.get_entry(entry_id)
            if entry:
                singer = entry.get('singer')
                if not (artist or title):
                    sa = (entry.get('song_artist') or '').strip()
                    if ' - ' in sa:
                        a, t = sa.split(' - ', 1)
                        artist, title = a.strip(), t.strip()
                    else:
                        title = sa or None
        song_key = _normalize_song_key(artist, title)
        stats.record_play(media_id, entry_id=entry_id, singer=singer,
                          artist=artist, title=title, song_key=song_key)
    except Exception as e:  # never let stats break playback
        try:
            log_message(f"stats: play record failed: {e}", current_app.kj_config)
        except Exception:
            pass


def _record_preview_stat(descriptor):
    """Best-effort: credit one preview for the descriptor's media_id. Never raises."""
    try:
        stats = getattr(current_app, 'stats', None)
        if not stats or not isinstance(descriptor, dict):
            return
        ml = getattr(current_app, 'media_library', None)
        source = descriptor.get('source')
        title = descriptor.get('title')
        artist = None
        media_id = None
        if source == 'local' and ml:
            row = ml.get_by_path(descriptor.get('file_path')) or {}
            media_id = row.get('media_id')
            artist = row.get('artist')
            title = title or row.get('title')
            if not media_id and library_media.is_library_path(
                    descriptor.get('file_path'),
                    getattr(current_app, 'kj_config', None)):
                library_media.run_async(
                    _record_library_preview, current_app._get_current_object(),
                    descriptor.get('file_path'))
                return
        elif source == 'youtube':
            vid = youtube_id_from_url(descriptor.get('youtube_url'))
            if vid:
                media_id = f"yt-{vid}"
        # divebar previews: identity is the Phase-2-dependent fuzzy case (spec §10);
        # skip counting rather than guess. Tighten once P2 lands file_id-based ids.
        if not media_id:
            return
        song_key = _normalize_song_key(artist, title)
        stats.record_preview(media_id, artist=artist, title=title, song_key=song_key)
    except Exception as e:
        try:
            log_message(f"stats: preview record failed: {e}", current_app.kj_config)
        except Exception:
            pass


def _record_library_play(app, validated_path, entry_id):
    """Thread target: materialize an SSD file's identity row, then record the play.

    Runs off the request thread (hashing can take seconds cold). The
    per-rotation-entry dedup index in StatsStore keeps a delayed insert
    idempotent. Never raises.
    """
    try:
        row = library_media.ensure_library_row_for_app(app, validated_path)
        if not row:
            return
        singer = None
        rotation = getattr(app, 'rotation', None)
        if entry_id and rotation:
            entry = rotation.store.get_entry(entry_id)
            if entry:
                singer = entry.get('singer')
        song_key = _normalize_song_key(row.get('artist'), row.get('title'))
        app.stats.record_play(row['media_id'], entry_id=entry_id, singer=singer,
                              artist=row.get('artist'), title=row.get('title'),
                              song_key=song_key)
    except Exception as e:
        try:
            log_message(f"stats: library play record failed: {e}", app.kj_config)
        except Exception:
            pass


def _record_library_preview(app, file_path):
    """Thread target: materialize an SSD file's identity row, then record the preview."""
    try:
        row = library_media.ensure_library_row_for_app(app, file_path)
        if not row:
            return
        song_key = _normalize_song_key(row.get('artist'), row.get('title'))
        app.stats.record_preview(row['media_id'], artist=row.get('artist'),
                                 title=row.get('title'), song_key=song_key)
    except Exception as e:
        try:
            log_message(f"stats: library preview record failed: {e}", app.kj_config)
        except Exception:
            pass


def resolve_row_media_id(row, kind, ml):
    """Best-effort media_id for a rotation-search row. Never raises. See design §10."""
    try:
        if kind == "local":
            r = (ml.get_by_path(row.get("path")) if ml else None) or {}
            mid = r.get("media_id")
            if mid:
                return mid
            from naming import extract_media_id
            return extract_media_id(os.path.basename(row.get("filename") or row.get("path") or ""))
        if kind == "kn":
            vid = youtube_id_from_url(row.get("youtube_url"))
            return media_id_for("youtube", vid) if vid else None
        if kind == "divebar":
            fid = row.get("file_id")
            if not fid:
                return None
            brand = row.get("brand") or row.get("brand_code") or "DB"
            return media_id_for("community", f"{brand}-{fid}")
    except Exception:
        return None
    return None


def _enrich_search_stats(result):
    """Attach `stats` + `media_id` to each local/KN-track/divebar row. Best-effort; never raises."""
    stats = getattr(current_app, "stats", None)
    ml = getattr(current_app, "media_library", None)
    if not stats:
        return
    try:
        pairs = []  # (row, media_id, song_key)
        for r in result.get("local", []):
            pairs.append((r, resolve_row_media_id(r, "local", ml),
                          _normalize_song_key(r.get("artist"), r.get("title"))))
        for song in result.get("karaoke_nerds", []):
            sk = _normalize_song_key(song.get("artist"), song.get("title"))
            for t in song.get("tracks") or []:
                pairs.append((t, resolve_row_media_id(t, "kn", ml), sk))
        for r in result.get("divebar", []):
            pairs.append((r, resolve_row_media_id(r, "divebar", ml),
                          _normalize_song_key(r.get("artist"), r.get("title"))))
        ids = [mid for _, mid, _ in pairs if mid]
        agg = stats.stats_for(ids)
        by_song = {}
        for _row, mid, sk in pairs:
            if mid:
                by_song.setdefault(sk, []).append(mid)
        usual = set()
        for mids in by_song.values():
            u = stats.usual_media_id(mids)
            if u:
                usual.add(u)
        for row, mid, _sk in pairs:
            if not mid:
                continue
            s = dict(agg.get(mid, {"plays": 0, "previews": 0, "last_played": None}))
            s["is_usual"] = mid in usual
            note = stats.get_note(mid)
            s["note"] = (note or {}).get("note")
            s["label"] = (note or {}).get("label")
            row["stats"] = s
            row["media_id"] = mid
    except Exception as e:
        try:
            log_message(f"stats: search enrichment failed: {e}", current_app.kj_config)
        except Exception:
            pass


def _kn_track_is_playable(track):
    """True when a KN track is approvable: it has a YouTube URL or a Divebar
    GCS-mirror file (the refs a singer submit / kj_pick can bind to)."""
    return bool(
        (track.get("youtube_url") or "").strip()
        or (track.get("divebar") or {}).get("file_id")
    )


def _version_is_playable(version):
    return version["source"] == "local" or _kn_track_is_playable(version["kn"])


_DISC_PREFIX_RE = re.compile(r"^([A-Za-z]+)")


def _version_brand_keys(version):
    """Brand identities a grouped version answers to: its canonical registry
    brand plus the raw code (KN ``brand_code`` / a local file's disc-id prefix,
    e.g. "ASK" from "ASK-036498") so unregistered brands still match."""
    keys = {version.get("priority_brand")}
    if version["source"] == "local":
        m = _DISC_PREFIX_RE.match((version["local"] or {}).get("disc_id") or "")
        if m:
            keys.add(m.group(1).upper())
    else:
        keys.add((version["kn"].get("brand_code") or "").upper())
    keys.discard(None)
    keys.discard("")
    return keys


def _version_title(v):
    """The title a grouped version was listed under (local file or KN song)."""
    if v.get("source") == "local":
        return (v.get("local") or {}).get("title")
    return (v.get("kn") or {}).get("song_title")


def _group_relevance(group, query_key):
    """Sort key for singer-facing groups — higher is better.

    Singers overwhelmingly want the well-known recording of the song they
    typed, and the strongest signal we have for "well-known" is how many
    karaoke versions exist (every brand made one). Grouping used to keep raw
    catalog order, which put Boyce Avenue's "Despacito" above Luis Fonsi's and
    buried Jeff Buckley's "Hallelujah" behind Rammstein's.

    Weights (in priority order): the title itself matching the query (rather
    than a "(Live)" / "Parody of …" variant), playable-now availability,
    version count (capped so one brand-farm song can't dominate), then
    alphabetical artist as a stable tie-break.
    """
    q = query_key or ""
    # A merged group (``_merge_spelling_variants``) is named after its best
    # version, which may be the stylised spelling ("Thnks Fr Th Mmrs"); score
    # every spelling it holds so "thanks for the memories" still counts exact.
    titles = {group.get("title")} | {_version_title(v) for v in group.get("versions") or ()}
    title_score = 0
    for t in titles:
        title_key = _normalize_song_key("", t) or ""
        if q and title_key == q:
            title_score = 2
            break
        if q and title_key and (title_key.startswith(q) or q.startswith(title_key)):
            title_score = 1
    return (
        title_score,
        1 if group.get("in_library") else 0,
        min(group.get("version_count", 0), 12),
        # Python sorts ascending; negate via reverse in the caller, so make the
        # alphabetical tie-break "smaller is better" by inverting it here.
    )


def _merge_spelling_variants(groups):
    """Fold groups that are one song under two spellings by the same artist.

    Catalogues disagree on how a title is written: "Pawn Shop Blues" vs
    "Pawnshop Blues", or Fall Out Boy's stylised "Thnks fr th Mmrs" vs
    "Thanks For The Memories". Left as separate groups, a singer picks one and
    gets only its versions — a bare instrumental, or the weakest brands —
    while the good versions sit in the other group. Two groups merge when the
    artist matches and the titles are equal ignoring spaces, or when one
    title is vowel-dropped and both reduce to the same consonants. The first
    group keeps its key; versions are re-ranked by the caller.
    """
    merged = {}     # key -> group, in first-seen order
    by_spaced = {}  # (artist, spaceless title) -> key
    by_skel = {}    # (artist, consonant skeleton) -> [(key, vowel_dropped)]
    for key, g in groups.items():
        artist_key, _, title_key = key.partition("|||")
        artist_key = artist_key.replace(" ", "")
        spaceless = title_key.replace(" ", "")
        skel = text_normalize.consonant_skeleton(spaceless)
        dropped = text_normalize.is_vowel_dropped(title_key)
        target = by_spaced.get((artist_key, spaceless))
        if target is None and skel:
            target = next(
                (k for k, other_dropped in by_skel.get((artist_key, skel), ())
                 if dropped or other_dropped), None)
        if target is not None:
            merged[target]["versions"].extend(g["versions"])
            continue
        merged[key] = g
        by_spaced[(artist_key, spaceless)] = key
        if skel:
            by_skel.setdefault((artist_key, skel), []).append((key, dropped))
    return merged


def _group_search_results(local_results, kn_results, query=None,
                          divebar_rows=None, include_disc_only=False):
    """Collapse local + KN results into one group per normalized (artist, title).

    Args:
        local_results: list of local-file search hits, shape matches what
            ``unified_search`` produces — ``{path, filename, artist, title, ...}``.
        kn_results: list of Karaoke Nerds songs, each with a ``tracks`` sub-list
            already (optionally) cross-referenced against Divebar.
        query: the singer's search text — when given, groups are ranked by
            ``_group_relevance`` (title match → availability → version count)
            instead of raw catalog order.
        divebar_rows: standalone GCS-mirror rows from
            ``_surface_divebar_versions`` (brands no KN row or local file
            covers). Each joins its song's group as a KN-shaped version with
            ``kn.divebar`` set and no YouTube URL — the shape every consumer
            already renders, previews and submits as ``source_type=divebar``.
        include_disc_only: keep KN tracks with neither a YouTube URL nor a
            mirror file (commercial disc releases). The singer flow strips
            them (unapprovable); the KJ's KN panel keeps them as information,
            minus brands the group already has a playable version of.

    Returns a list of group dicts:

        {
            "key":               normalized group key,
            "artist":            canonical display artist,
            "title":             canonical display title,
            "version_count":     len(versions),
            "in_library":        True iff any version is local or KN+divebar,
            "has_community_only": True iff every version is KN+is_community,
            "versions": [
                {"source": "local", "local": <full local result>},
                {"source": "kn",    "kn":    <full KN track, with parent
                                              song_artist/song_title folded in>},
                ...
            ],
        }

    Grouping rules:
        * Locals win display-name arbitration (inserted first into the group).
        * KN songs only set the display name if no local has claimed it.
        * Within a group, versions appear in insertion order: locals first,
          then KN tracks in the order the KN search returned them.
    """
    groups = {}  # key -> group dict (py3.7+ dict preserves insertion order)

    for r in local_results or []:
        key = _result_group_key(r.get("artist"), r.get("title"))
        g = groups.setdefault(key, {
            "key": key,
            "artist": r.get("artist") or "",
            "title": r.get("title") or "",
            "versions": [],
        })
        g["versions"].append({"source": "local", "local": r})

    for song in kn_results or []:
        song_artist = song.get("artist") or ""
        song_title = song.get("title") or ""
        for track in song.get("tracks") or []:
            if not include_disc_only and not _kn_track_is_playable(track):
                continue
            key = _result_group_key(song_artist, song_title)
            g = groups.setdefault(key, {
                "key": key,
                "artist": song_artist,
                "title": song_title,
                "versions": [],
            })
            g["versions"].append({
                "source": "kn",
                "kn": {**track, "song_artist": song_artist,
                       "song_title": song_title},
            })

    for row in divebar_rows or []:
        artist = row.get("artist") or ""
        title = row.get("title") or ""
        key = _result_group_key(artist, title)
        g = groups.setdefault(key, {
            "key": key,
            "artist": artist,
            "title": title,
            "versions": [],
        })
        g["versions"].append({
            "source": "kn",
            "kn": {
                "brand_code": row.get("brand_code"),
                "brand_name": row.get("brand_name"),
                "is_community": row.get("priority_class") == "community",
                "youtube_url": "",
                "mirror_only": True,
                "divebar": {
                    "file_id": row.get("file_id"),
                    "format": row.get("format"),
                    "file_size": row.get("file_size"),
                    "in_gcs": row.get("in_gcs"),
                    "brand": row.get("brand_name"),
                    "brand_code": row.get("brand_code"),
                },
                "song_artist": artist,
                "song_title": title,
            },
        })

    groups = _merge_spelling_variants(groups)

    try:
        cfg = current_app.kj_config
    except (RuntimeError, AttributeError):
        cfg = {}

    out = []
    for g in groups.values():
        versions = g["versions"]
        kn_versions = [v for v in versions if v["source"] == "kn"]
        g["version_count"] = len(versions)
        g["in_library"] = any(
            v["source"] == "local"
            or (v["source"] == "kn" and (v["kn"].get("divebar") or {}).get("file_id"))
            for v in versions
        )
        # "has_community_only" only makes sense when we have KN versions AND no
        # locals — a normie-facing hint for Phase B's UI copy. False when empty.
        g["has_community_only"] = (
            bool(kn_versions)
            and not any(v["source"] == "local" for v in versions)
            and all(v["kn"].get("is_community") for v in kn_versions)
        )
        # Annotate every version with priority_rank/brand/class, then sort
        # in-place so clients that ignore the rank field still see best-first.
        version_priority.annotate_versions(versions, cfg, shape="kj_pick")
        if include_disc_only:
            # A disc-only row for a brand we can already play is pure noise
            # ("SC — Disc only" under our own SC file); keep only the ones
            # that tell the KJ about a brand we don't have.
            playable_brands = set()
            for v in versions:
                if _version_is_playable(v):
                    playable_brands |= _version_brand_keys(v)
            versions[:] = [
                v for v in versions
                if _version_is_playable(v)
                or not (_version_brand_keys(v) & playable_brands)
            ]
            g["version_count"] = len(versions)
        # Playable versions first, then (KN panel only) disc-only info rows.
        # Variants (a Simlish download filed under the plain song) never lead:
        # they sort after the regular versions; priority_rank is unchanged.
        versions.sort(key=lambda v: (not _version_is_playable(v),
                                     bool(v.get("variant")),
                                     v.get("priority_rank", 9999)))
        # Locals win display-name arbitration, but which local was inserted
        # first is just catalog order — so name the song after the BEST local
        # version ("(Over)Thinking" MP4, not the "Over, Thinking" CD+G zip).
        best_local = next((v["local"] for v in versions if v["source"] == "local"), None)
        if best_local and (best_local.get("artist") or best_local.get("title")):
            g["artist"] = best_local.get("artist") or g["artist"]
            g["title"] = best_local.get("title") or g["title"]
        # Additive variant fields (ordering/badges only — never a group key).
        kinds = {v.get("variant") for v in versions}
        g["variant"] = kinds.pop() if len(kinds) == 1 else None
        # Same key space as grouping (file-quality tags like [HM] dropped), on
        # the variant-stripped title — so "Creep [HM]" and "Creep (Short
        # Version)" share a base. Ordering/folding only, never a group key.
        g["base_title_key"] = _result_group_key(
            g.get("artist"), variant_titles.base_title(g.get("title")))
        g["variant_kinds"] = sorted({k for v in versions for k in (v.get("variant_tags") or [])})
        out.append(g)

    if query:
        query_key = _normalize_song_key("", query) or ""
        # Stable sort: equal-relevance groups keep catalog order, then the
        # relevance tuple (all "bigger is better") is applied descending.
        out.sort(key=lambda g: _group_relevance(g, query_key), reverse=True)
        out = _variants_after_regular(out, query)

    return out


def _variants_after_regular(groups, query):
    """Move each variant group ("X (Short Version)") to just after the regular
    group of the same song (same artist + base title) unless the query names
    that variant ("x short"). Variants with no regular sibling stay put.
    Relative order is otherwise kept."""
    regular_keys = {g.get("base_title_key") for g in groups if not g.get("variant")}
    movable, kept = [], []
    for g in groups:
        kinds = set(g.get("variant_kinds") or ()) | {g["variant"]} if g.get("variant") else set()
        if (g.get("variant") and g.get("base_title_key") in regular_keys
                and not any(variant_titles.mentions_kind(query, k) for k in kinds)):
            movable.append(g)
        else:
            kept.append(g)
    if not movable:
        return groups
    for m in movable:
        m["foldable"] = True   # the singer page may fold it under its regular song
    out, placed = [], set()
    for g in kept:
        out.append(g)
        key = g.get("base_title_key")
        if not g.get("variant") and key not in placed:
            placed.add(key)
            out.extend(m for m in movable if m.get("base_title_key") == key)
    return out

# --- Debounced volume persistence ---
_volume_save_timer = None
_volume_save_lock = threading.Lock()


def _do_save_volumes(vlc):
    """Write both volume values to config.json (runs on timer thread)."""
    save_config_value('karaoke_volume', vlc.karaoke_volume)
    save_config_value('filler_volume', vlc.filler_volume)


def _debounced_save_volumes(vlc):
    """Schedule a config write 2s from now, cancelling any pending write."""
    global _volume_save_timer
    with _volume_save_lock:
        if _volume_save_timer is not None:
            _volume_save_timer.cancel()
        _volume_save_timer = threading.Timer(2.0, _do_save_volumes, args=[vlc])
        _volume_save_timer.daemon = True
        _volume_save_timer.start()


@routes_bp.route('/')
def index():
    """Serves the main remote control page."""
    cfg = current_app.kj_config
    return render_template(
        'index.html',
        latin_special_map=text_normalize.LATIN_SPECIAL_MAP,
        abbrev_map=text_normalize.ABBREV_MAP,
        number_words=text_normalize.NUMBER_WORDS,
        roman_map=text_normalize.ROMAN_NUMERALS,
        normalizer_version=text_normalize.NORMALIZER_VERSION,
        config=cfg,
        # Pass the app version explicitly: `config=cfg` above shadows Flask's
        # auto-injected app config (which holds APP_VERSION) with kj_config,
        # which doesn't — so the static-asset cache-bust query string was always
        # empty and frontend deploys never busted the browser cache.
        app_version=current_app.config.get('APP_VERSION', ''),
    )


@routes_bp.route('/download', methods=['POST'])
def handle_download():
    """Add a URL to the download queue (max 5). Poll /status for progress."""
    blocked = _check_sleep_mode()
    if blocked:
        return blocked
    url = request.json.get('url')
    if not url:
        return jsonify({"error": "URL is required"}), 400

    app = current_app._get_current_object()
    cfg = current_app.kj_config

    # Dedup-skip: if we already have this YouTube video on disk, don't re-download.
    existing = _existing_media_for(app, _prospective_media_id("youtube", youtube_url=url))
    if existing:
        log_message(f"Dedup-skip: already have {existing['media_id']}", cfg)
        return jsonify({"success": True, "deduped": True,
                        "file_path": existing["file_path"]})

    from uuid import uuid4
    with app._download_lock:
        items = app.download_queue['items']
        # Reject duplicate URL already queued or downloading
        active = [i for i in items if i['status'] in ('queued', 'downloading')]
        if any(i['url'] == url for i in active):
            return jsonify({"error": "This URL is already in the queue"}), 409
        if len(active) >= 5:
            return jsonify({"error": "Queue is full (max 5)"}), 409

        item = {
            'id': str(uuid4()),
            'url': url,
            'status': 'queued',
            'title': None,
            'error': None,
            'file_path': None,
            'added_at': time.time(),
            'completed_at': None,
        }
        items.append(item)
        log_message(f"Queued download: {url}", cfg)

        if not app.download_queue['worker_running']:
            app.download_queue['worker_running'] = True
            threading.Thread(target=_download_worker, args=[app], daemon=True).start()

    return jsonify({"success": True, "id": item['id']})


@routes_bp.route('/upload', methods=['POST'])
def handle_upload():
    """Upload a media file to the download folder."""
    blocked = _check_sleep_mode()
    if blocked:
        return blocked
    if 'file' not in request.files:
        return jsonify({"error": "No file provided"}), 400
    file = request.files['file']
    if not file.filename:
        return jsonify({"error": "No filename"}), 400

    from config import MEDIA_EXTENSIONS
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in MEDIA_EXTENSIONS:
        return jsonify({"error": f"Unsupported format: {ext}"}), 400

    cfg = current_app.kj_config
    download_folder = cfg.get('download_folder', os.path.expanduser('~/kjdata/videos'))
    os.makedirs(download_folder, exist_ok=True)

    # Save to a hidden staging file first, then route it through the SAME identity
    # pipeline as downloads: playability gate, then move+rename into
    # <download_folder>/upload/<slug [up-<hash>]> with a media_library row.
    # Previously uploads were saved loose in the download root with no token,
    # unlike every other ingestion path.
    #
    # The staging file KEEPS THE REAL EXTENSION (mirroring the generic-download
    # `.staging__` pattern): the playability gate classifies by extension
    # (playability.classify_kind), so a mismatched suffix like `.part` would
    # misclassify every non-video upload and falsely reject valid audio / CDG-zip
    # files. The leading dot keeps it out of the way; scan() rebuilds the whole
    # index on the next pass anyway, and import_upload triggers exactly that.
    fd, staging = tempfile.mkstemp(prefix='.upload_staging_', suffix=ext,
                                   dir=download_folder)
    os.close(fd)
    file.save(staging)
    log_message(f"Uploaded file: {file.filename} ({os.path.getsize(staging)} bytes)", cfg)

    try:
        gate = _playability_gate(staging)
        if not gate.verdict.get("overall_ok"):
            try:
                os.remove(staging)
            except OSError:
                pass
            reasons = "; ".join(gate.verdict.get("reasons") or ["file is not playable"])
            return jsonify({
                "error": f"Upload rejected — not playable: {reasons}",
                "verdict": gate.verdict,
            }), 422

        # Organize into upload/ with a content-addressed identity + index.
        result = current_app.media.import_upload(staging, raw_name=file.filename, ext=ext)
    except Exception as e:
        # Never leave a hidden staging file behind on an unexpected failure.
        try:
            if os.path.exists(staging):
                os.remove(staging)
        except OSError:
            pass
        log_message(f"Upload failed for {file.filename}: {e}", cfg)
        return jsonify({"error": f"Upload failed: {e}"}), 500

    return jsonify({
        "success": True,
        "filename": result["filename"],
        "path": result["path"],
        "media_id": result["media_id"],
    })


_QUEUE_TO_ROTATION_STATUS = {
    'queued': 'queued',
    'downloading': 'downloading',
    'error': 'failed',
}


def _sync_rotation_download(app, item):
    """Mirror a download queue item's status onto its linked rotation entry.

    Only touches the entry if its download_id still points at this queue item,
    so a retry (new download_id) is never overwritten by a late state change
    from a stale worker iteration.
    """
    rotation_entry_id = item.get('rotation_entry_id')
    if not rotation_entry_id:
        return
    rotation = getattr(app, 'rotation', None)
    if rotation is None:
        return
    new_status = _QUEUE_TO_ROTATION_STATUS.get(item.get('status'))
    if new_status is None:
        return  # 'completed' is handled by rotation.complete_download
    try:
        entry = rotation.store.get_entry(rotation_entry_id)
        if entry is None or entry.get('download_id') != item.get('id'):
            return
        rotation.set_download_status(
            rotation_entry_id, item.get('source'), new_status, item.get('id'))
    except Exception:
        pass  # Best-effort


def _clear_rotation_download_for_item(app, item):
    """Clear rotation entry's download fields when a queue item is removed.

    No-op unless the entry's download_id still matches this queue item's id,
    so dismissing a stale errored item never clobbers a fresh retry.
    """
    rotation_entry_id = item.get('rotation_entry_id')
    if not rotation_entry_id:
        return
    rotation = getattr(app, 'rotation', None)
    if rotation is None:
        return
    try:
        entry = rotation.store.get_entry(rotation_entry_id)
        if entry is None or entry.get('download_id') != item.get('id'):
            return
        rotation.set_download_status(rotation_entry_id, None, None, None)
    except Exception:
        pass  # Best-effort


def _prospective_media_id(source, *, youtube_url=None, file_id=None, brand_code=None):
    """Cheap pre-download media_id for dedup-skip, or None if not derivable."""
    if source == "youtube":
        vid = youtube_id_from_url(youtube_url)
        return media_id_for("youtube", vid) if vid else None
    if source == "divebar" and file_id:
        return media_id_for("community", f"{(brand_code or 'DB')}-{file_id}")
    return None


def _song_text_from_media(row):
    """Display label ("Title - Artist") for an already-downloaded media row.

    Used when a request with no artist/title (e.g. a singer-pasted YouTube
    link) is linked to a copy that's already on disk: the fresh-download path
    back-fills the title in RotationManager.complete_download, but the
    dedup-skip path never runs it, so the queue row showed no song at all.
    Falls back to the filename minus extension and its ``[yt-...]`` tag.
    """
    text = _format_song_text(row.get("artist"), row.get("title"))
    if text:
        return text
    base = os.path.splitext(os.path.basename(row.get("file_path") or ""))[0]
    return re.sub(r"\s*\[[^\]]*\]\s*$", "", base).strip()


def _existing_media_for(app, media_id):
    """Return the media_library row for media_id iff its file exists on disk."""
    if not media_id:
        return None
    store = getattr(app, "media_library", None)
    if store is None:
        return None
    try:
        row = store.get(media_id)
    except Exception:
        return None
    if row and row.get("file_path") and os.path.exists(row["file_path"]):
        return row
    return None


def _resolve_divebar_spec(file_id, artist, title, brand_code, fmt, cfg):
    """Resolve a divebar track into a download-queue spec, pairing a loose CDG
    with its sibling audio so a bare, silent .cdg is never queued.

    Some brands (e.g. Sandell Karaoke) store a CDG's graphics and audio as two
    separate Drive files rather than one cdg+mp3 zip, exposed by the index as
    independent track rows. The pairing decision is keyed off the *resolved*
    on-disk extension (``.cdg``) rather than the catalog ``fmt`` alone, so a CDG
    whose ``format`` is missing can never slip through to the single-file path
    and queue a silent, audioless ``.cdg``.

    Returns ``(spec, error)``. ``spec`` is a queue-item fragment to merge into
    the caller's item dict; ``error`` is ``None`` on success or a
    ``(message, http_status)`` tuple the caller maps to its own convention.
    """
    url = divebar.get_download_url(file_id, cfg)
    if not url:
        return None, ("Failed to get download URL from Divebar", 502)
    ext = divebar_ext(url, fmt)

    if ext == ".cdg":
        # A bare .cdg is graphics-only. Pair it with its sibling audio and ship a
        # cdg+mp3 zip, or fail closed — never queue a silent .cdg.
        mirror = getattr(current_app, "catalog_mirror", None)
        sibling = divebar.find_sibling_audio(
            file_id, artist, title, brand_code, cfg,
            search_fn=lambda q: _divebar_search_local_first(q, cfg, mirror))
        if not sibling:
            return None, ("This CDG has no audio track available in the mirror — "
                          "pick another version.", 422)
        mp3_url = divebar.get_download_url(sibling["file_id"], cfg)
        if not mp3_url:
            return None, ("Failed to get audio download URL from Divebar", 502)
        zip_title = build_divebar_filename(brand_code, artist, title, ext=".zip") \
            or f"divebar-{file_id}.zip"
        return {
            "pair": True,
            "cdg_url": url,
            "mp3_url": mp3_url,
            "title": zip_title,
            "source": "divebar",
            "source_detail": divebar.classify_download_url(url),
            "divebar_file_id": file_id,
            "brand_code": brand_code,
            "song_artist": artist,
            "song_title": title,
        }, None

    filename = build_divebar_filename(brand_code, artist, title, ext=ext) \
        or f"divebar-{file_id}{ext}"
    return {
        "pair": False,
        "url": url,
        "title": filename,
        "source": "divebar",
        "source_detail": divebar.classify_download_url(url),
        "divebar_file_id": file_id,
        "brand_code": brand_code,
        "song_artist": artist,
        "song_title": title,
    }, None


def _run_queue_download(app, item):
    """Fetch one download-queue item → ``(file_path, title)``; ``(None, None)`` on failure."""
    try:
        if item.get('source') == 'divebar':
            # Canonical community identity: db-<brand>-<fileid>. song_artist/
            # song_title carry the real song fields (item['title'] is the zip
            # filename, not the song title).
            fid = item.get('divebar_file_id')
            brand = item.get('brand_code') or ''
            ref = f"{brand or 'DB'}-{fid}" if fid else None
            song_artist = item.get('song_artist')
            song_title = item.get('song_title')
            if item.get('pair'):
                # Loose CDG: fetch the .cdg + its sibling .mp3 and package
                # them into a single playable cdg+mp3 zip.
                file_path, title = app.media.download_cdg_pair(
                    item['cdg_url'], item['mp3_url'],
                    filename=item.get('title'),
                    source="community", source_ref=ref,
                    artist=song_artist, title=song_title)
            else:
                file_path, title = app.media.download_from_url(
                    item['url'], filename=item.get('title'),
                    source="community", source_ref=ref,
                    artist=song_artist, title=song_title)
        else:
            file_path, title = app.media.download_video(item['url'])
            if file_path and _youtube_breaker(app) is not None:
                _youtube_breaker(app).record_success()
        return file_path, title
    except Exception:
        return None, None


def _download_worker(app):
    """Process queued downloads sequentially until queue is drained."""
    while True:
        with app._download_lock:
            next_item = next(
                (i for i in app.download_queue['items'] if i['status'] == 'queued'),
                None,
            )
            if not next_item:
                app.download_queue['worker_running'] = False
                return
            next_item['status'] = 'downloading'
        _sync_rotation_download(app, next_item)

        # YouTube is down tonight (breaker open) → don't spend a slow, doomed
        # yt-dlp attempt on a singer's pick that has a local/Divebar version.
        cross = None
        if (next_item.get('source') != 'divebar' and next_item.get('request_id')
                and _youtube_breaker_open(app)):
            cross = _attempt_cross_source_fallback(app, next_item)
            if cross == _REQUEUED:
                continue

        if cross:
            file_path, title = cross, next_item.get('title')
        else:
            file_path, title = _run_queue_download(app, next_item)

        # Sing-request fallback: a failed download for a singer's pick should
        # auto-advance to the next candidate version (or retry on a transient
        # blip) rather than dead-ending at a red ❌ the KJ must fix by hand.
        if not file_path and next_item.get('request_id'):
            if next_item.get('candidates') and _attempt_sing_fallback(app, next_item):
                continue  # re-queued (retry or next candidate); worker re-picks it
            # Out of YouTube options (or YouTube is down) → swap to the best
            # local / Divebar version of the same song.
            cross = _attempt_cross_source_fallback(app, next_item)
            if cross == _REQUEUED:
                continue
            if cross:
                file_path, title = cross, next_item.get('title')

        with app._download_lock:
            if file_path:
                next_item.update(status='completed', title=title,
                                 file_path=file_path, completed_at=time.time())
            else:
                next_item.update(status='error', error='Download failed',
                                 completed_at=time.time())

        if file_path:
            # Auto-link rotation entry if this was a rotation-linked download.
            # complete_download sets download_status='complete' and links the file.
            rotation_entry_id = next_item.get('rotation_entry_id')
            if rotation_entry_id and hasattr(app, 'rotation') and app.rotation:
                try:
                    download_id = next_item.get('id')
                    if download_id:
                        app.rotation.complete_download(
                            download_id, file_path,
                            title=next_item.get('title'),
                        )
                except Exception:
                    pass  # Best-effort; entry can be linked manually
            # Fell back to an alternate version → tell the singer which one landed.
            if next_item.get('request_id') and (next_item.get('candidate_index')
                                                or next_item.get('cross_source')):
                _notify_sing_outcome(app, next_item, 'resolved_alt')
        else:
            _sync_rotation_download(app, next_item)  # status='error' → entry 'failed'
            # Exhausted every candidate → let the singer know the KJ was flagged.
            if next_item.get('request_id'):
                _notify_sing_outcome(app, next_item, 'unavailable')


@routes_bp.route('/download/cancel', methods=['POST'])
def cancel_download():
    """Cancel a queued download by id. Cannot cancel an active download."""
    item_id = request.json.get('id')
    if not item_id:
        return jsonify({"error": "id is required"}), 400

    app = current_app._get_current_object()
    with app._download_lock:
        items = app.download_queue['items']
        item = next((i for i in items if i['id'] == item_id), None)
        if not item:
            return jsonify({"error": "Item not found"}), 404
        if item['status'] == 'downloading':
            return jsonify({"error": "Cannot cancel an active download"}), 409
        items.remove(item)
    _clear_rotation_download_for_item(app, item)
    return jsonify({"success": True})


@routes_bp.route('/download/ack', methods=['POST'])
def ack_download():
    """Dismiss completed/errored items. With id: specific item. Without: all finished."""
    app = current_app._get_current_object()
    item_id = request.json.get('id') if request.is_json else None

    removed = []
    with app._download_lock:
        items = app.download_queue['items']
        if item_id:
            item = next((i for i in items if i['id'] == item_id), None)
            if item and item['status'] in ('completed', 'error'):
                items.remove(item)
                removed.append(item)
        else:
            kept = []
            for i in items:
                if i['status'] in ('completed', 'error'):
                    removed.append(i)
                else:
                    kept.append(i)
            app.download_queue['items'] = kept

    # Clear stuck rotation state for any errored items we just dismissed.
    # Completed items already had their rotation state finalised by the worker.
    for item in removed:
        if item['status'] == 'error':
            _clear_rotation_download_for_item(app, item)
    return jsonify({"success": True})


def _resolve_vocals_guide(playing_path, cfg):
    """Resolve the original-vocals guide file for a NOMAD master, by brand code.

    Returns the padded-vocals path, or None when the file isn't a NOMAD master,
    no guide directory exists, or no guide is present for that brand. The guide
    directory is ``cfg['vocals_guide_dir']`` if set, else the 'NOMAD-vocals-padded'
    sibling of the playing master's directory (device: /opt/nomad/downloads/…).
    Matched by brand prefix (NOMAD-####) so guide/​master filename normalization
    differences don't matter — but gen recycles brand codes and the vocals sync is
    additive, so one code can hold guides for several songs (2026-10-08: NOMAD-1537
    had Alma Nocturna's guide beside Luvcat's, and the alphabetical first pick sang
    the wrong song). So among the brand's guides, prefer the same artist+title, then
    a corrected one (artist OR title matches); a guide matching neither is another
    song and is never returned."""
    try:
        import glob as _glob
        import naming as _naming
        base = os.path.basename(playing_path or "")
        m = _naming._MASTER_RE.match(base)
        if not m:
            return None
        guide_dir = cfg.get('vocals_guide_dir') or os.path.join(
            os.path.dirname(os.path.dirname(playing_path)), 'NOMAD-vocals-padded')
        if not guide_dir or not os.path.isdir(guide_dir):
            return None
        brand = f"NOMAD-{m.group(1)}"
        matches = sorted(_glob.glob(os.path.join(guide_dir, _glob.escape(brand) + " - *")))
        return _pick_guide_for_master(base, matches)
    except Exception:
        return None


def _pick_guide_for_master(master_name, guide_paths):
    """The guide in ``guide_paths`` (all sharing the master's brand code) that is the
    same song as ``master_name``, or None. See _resolve_vocals_guide."""
    import naming as _naming

    master = _naming.parse_identity(master_name)
    corrected = None
    for path in guide_paths:
        guide = _naming.parse_identity(os.path.basename(path))
        match = _naming.song_match(master["artist"], master["title"],
                                   guide["artist"], guide["title"])
        if match == "same":
            return path
        if match == "corrected" and corrected is None:
            corrected = path
    return corrected


def _library_drive_offline_response(file_path):
    """503 ``library_drive_offline`` if ``file_path`` lives on the external
    media mount and that drive is down; else None.

    The 4TB USB SSD's bridge can drop out mid-show ("Medium not present"). Every
    read then fails, and without this /play blames the FILE ("Invalid or
    inaccessible file path", "ZIP file does not contain a playable .mp3") — on
    2026-09-24 the KJ tried 4 perfectly good versions before realising.
    """
    cfg = current_app.kj_config or {}
    mount = (cfg.get('external_media_mount') or '').rstrip('/')
    if not mount or not file_path:
        return None
    roots = {mount, os.path.realpath(mount)}
    paths = {file_path, os.path.realpath(file_path)}
    if not any(p.startswith(r + os.sep) for p in paths for r in roots):
        return None
    monitor = getattr(current_app, 'external_media_monitor', None)
    alert = monitor.alert if monitor else None
    if not alert:
        healthy = (monitor or ExternalMediaMonitor(cfg)).probe_now()
        if healthy:
            return None
    label = os.path.basename(mount) or mount
    return jsonify({
        "error": "library_drive_offline",
        "message": (alert or {}).get('message')
        or f"Library drive ({label}) is offline — unplug and replug the SSD, then try again.",
        "alert": alert,
    }), 503


@routes_bp.route('/play', methods=['POST'])
def handle_play():
    """Plays a media file by path (supports local media, external media, and ZIP files)."""
    blocked = _check_sleep_mode()
    if blocked:
        return blocked
    file_path = request.json.get('file_path')
    if not file_path:
        return jsonify({"error": "file_path is required"}), 400

    media = current_app.media
    vlc = current_app.vlc
    cfg = current_app.kj_config

    # Try local media folders first
    validated = media.validate_path(file_path)

    # If not in local folders, check if it's under the external media mount
    if not validated:
        mount = cfg.get('external_media_mount', '')
        if mount:
            real_mount = os.path.realpath(mount)
            for form in ('NFC', 'NFD'):
                real = os.path.realpath(unicodedata.normalize(form, file_path))
                if real.startswith(real_mount + os.sep) and os.path.exists(real):
                    validated = real
                    break

    if not validated:
        return (_library_drive_offline_response(file_path)
                or (jsonify({"error": "Invalid or inaccessible file path"}), 400))

    if not vlc.enabled:
        return jsonify({"error": "VLC not available (running in local/dev mode)"}), 503

    # Handle ZIP files (CDG+MP3)
    actual_play_path = validated
    audio_file = None
    if validated.lower().endswith('.zip'):
        zip_playback = current_app.zip_playback
        mp3_path = zip_playback.extract_and_get_mp3(validated)
        if not mp3_path:
            return (_library_drive_offline_response(validated)
                    or (jsonify({"error": "ZIP file does not contain a playable .mp3 file"}), 400))
        actual_play_path = mp3_path
        # mpv renders the CDG graphics only when handed the .cdg directly, with
        # the .mp3 attached as an external audio track. VLC instead auto-
        # discovers the sibling .cdg from the .mp3, so it keeps the mp3.
        if getattr(vlc, 'render_mode', None) == RENDER_MODE_MPV:
            cdg_path = zip_playback.current_cdg_path()
            if cdg_path:
                actual_play_path = cdg_path
                audio_file = mp3_path
    elif validated.lower().endswith('.cdg'):
        # A bare .cdg is graphics-only — playing it alone is silent. Only allow it
        # when a same-stem audio file sits beside it (the un-zipped X.cdg/X.mp3 pair),
        # wired the same way as the .zip branch.
        from playability import sibling_cdg_audio
        audio_sibling = sibling_cdg_audio(validated)
        if not audio_sibling:
            return jsonify({"error": "This is a graphics-only .cdg with no audio track — "
                                     "use the CDG+MP3 zip version instead."}), 400
        if getattr(vlc, 'render_mode', None) == RENDER_MODE_MPV:
            # mpv renders the .cdg directly; a sanitized temp copy stands in
            # when the library file has packets mpv's probe rejects.
            actual_play_path = current_app.zip_playback.prepare_bare_cdg(validated)
            audio_file = audio_sibling
        else:
            actual_play_path = audio_sibling     # VLC auto-discovers the sibling .cdg

    # Auto-disable browser mode before playing — kill Chromium and reset PipeWire
    # so VLC has exclusive access to the audio device and display.
    # Check both the flag AND actual process state to catch orphans after restart.
    global _browser_mode
    chromium = getattr(current_app, 'chromium', None)
    if _browser_mode or (chromium and chromium.is_running()):
        if chromium:
            chromium.kill()
        _browser_mode = False
        log_message("Browser mode auto-disabled for VLC playback.", cfg)

    # Original-vocals guide: for a NOMAD master on mpv, resolve the isolated-vocals
    # file so it can be mixed UNDER the karaoke audio at the "Original Vocals"
    # slider level. Best-effort + mpv-only; CDG songs (audio_file set) get no guide.
    # Gated on supports_pitch: when audio processing is disabled the engine reports
    # supports_pitch=False, so no guide is resolved and only the raw track plays.
    vocals_file = None
    if (audio_file is None and getattr(vlc, 'render_mode', None) == RENDER_MODE_MPV
            and getattr(vlc, 'supports_pitch', False)):
        vocals_file = _resolve_vocals_guide(validated, cfg)

    log_message(f"Received play request for {os.path.basename(validated)}.", cfg)
    threading.Thread(target=vlc.play_video, args=(actual_play_path,),
                     kwargs={'display_path': validated,
                             'overlay_manager': current_app.overlay_manager,
                             'audio_file': audio_file,
                             'vocals_file': vocals_file}).start()
    _record_play_stat(validated, request.json.get('entry_id'))
    return jsonify({"success": True, "message": "Playback initiated."})


@routes_bp.route('/seek', methods=['POST'])
def handle_seek():
    """Handles seeking within the karaoke video."""
    seek_time = request.json.get('time')
    if seek_time is None:
        return jsonify({"error": "Time is required"}), 400

    vlc = current_app.vlc
    cfg = current_app.kj_config
    log_message(f"Received seek request to time: {int(seek_time)}s", cfg)
    vlc.seek_karaoke(int(seek_time))
    return jsonify({"success": True})


@routes_bp.route('/control', methods=['POST'])
def handle_control():
    """Handles playback controls like pause, resume, restart."""
    action = request.json.get('action')
    if not action:
        return jsonify({"error": "Action is required"}), 400

    vlc = current_app.vlc
    cfg = current_app.kj_config

    log_message(f"Received control action: {action}", cfg)
    overlay_mgr = current_app.overlay_manager
    if action == 'pause_resume':
        is_now_paused = vlc.pause_resume_karaoke()
        if is_now_paused:
            vlc.karaoke_active = False
            overlay_mgr.set_karaoke_playing(False)
            # Don't start filler — paused karaoke still holds the ALSA device
        else:
            vlc.karaoke_active = True
            overlay_mgr.set_karaoke_playing(True)
    elif action == 'restart':
        vlc.seek_karaoke(0)
    elif action == 'stop':
        vlc.stop_karaoke()
        vlc.ensure_karaoke_released()
        overlay_mgr.set_karaoke_playing(False)
        vlc.fade_in_filler()
    elif action == 'fadeout':
        # Coordinator drives the fade on the active player, restores volume,
        # clears overlay, and fades filler back in. Works for both renderers.
        # The KJ picks the fade length per use (3s / 10s / 20s / custom); default 3s
        # for back-compat, clamped to a sane range so a bad value can't stall the
        # fade thread for minutes or fire instantly.
        raw_duration = request.json.get('duration_s', 3.0)
        try:
            fade_duration = float(raw_duration)
        except (TypeError, ValueError):
            fade_duration = 3.0
        fade_duration = max(0.5, min(fade_duration, 60.0))
        vlc.fadeout(duration_s=fade_duration)

    return jsonify({"success": True, "message": f"Action '{action}' executed."})


@routes_bp.route('/volume', methods=['POST'])
def handle_volume():
    """Handles volume control for karaoke or filler music."""
    target = request.json.get('target')
    level_raw = request.json.get('level')
    if not target or level_raw is None:
        return jsonify({"error": "Target and level are required"}), 400
    try:
        level = int(level_raw)
    except (ValueError, TypeError):
        return jsonify({"error": "Level must be a number"}), 400

    vlc = current_app.vlc
    cfg = current_app.kj_config

    if target == 'karaoke':
        vlc.set_karaoke_volume_live(level)
    elif target == 'filler':
        port = cfg.get('filler_vlc_port', 8081)
        password = cfg.get('filler_vlc_password', 'filler')
        vlc.filler_volume = level
        vlc.send_command(port, password, f"volume&val={level}")
    elif target == 'vocals':
        # Original-vocals guide level (mpv only; no-op on VLC). Not persisted —
        # the guide resets to OFF for each new song (see MpvKaraokePlayer.play).
        vlc.set_vocals_volume_live(level)
    else:
        return jsonify({"error": "Invalid target"}), 400
    _debounced_save_volumes(vlc)
    log_message(f"Set volume for '{target}' to {level}", cfg)
    return jsonify({"success": True})


@routes_bp.route('/pitch', methods=['POST'])
def handle_pitch():
    """Set karaoke pitch offset in semitones (-6 to +6)."""
    semitones = request.json.get('semitones')
    if semitones is None:
        return jsonify({"error": "semitones is required"}), 400
    try:
        semitones = int(semitones)
    except (ValueError, TypeError):
        return jsonify({"error": "semitones must be an integer"}), 400

    vlc = current_app.vlc
    vlc.set_pitch(semitones)
    log_message(f"Pitch set to {vlc.pitch_semitones} semitones", current_app.kj_config)
    return jsonify({"success": True, "pitch_semitones": vlc.pitch_semitones})


@routes_bp.route('/renderer', methods=['GET'])
def get_renderer():
    """Return active karaoke renderer mode and its capabilities."""
    return jsonify(current_app.vlc.describe_renderer())


@routes_bp.route('/renderer', methods=['POST'])
def set_renderer():
    """Switch karaoke renderer. Rejected with 409 while karaoke is active."""
    mode = (request.json or {}).get('mode')
    if mode not in RENDER_MODES:
        return jsonify({
            "error": "invalid_mode",
            "message": f"mode must be one of {list(RENDER_MODES)}",
        }), 400

    vlc = current_app.vlc
    try:
        state = vlc.switch_renderer(mode)
    except RendererSwitchRejected as e:
        return jsonify({"error": "karaoke_active", "message": str(e)}), e.status_code

    log_message(f"Renderer switched to '{mode}' via API.", current_app.kj_config)
    return jsonify({"success": True, **state})


@routes_bp.route('/media')
def list_media():
    """Returns the media index with display info, sorted by mtime desc."""
    return jsonify(current_app.media.list_items())


@routes_bp.route('/media/metadata', methods=['POST'])
def set_media_metadata():
    """Set canonical Artist/Title for a media_library row (Available Songs edit).

    Marks the row user-confirmed (parse_method='manual', confidence cleared,
    needs_review=0) and recomputes the *_norm fields for search/dedup.
    """
    data = request.get_json(force=True) or {}
    media_id = (data.get('media_id') or '').strip()
    artist = (data.get('artist') or '').strip()
    title = (data.get('title') or '').strip()
    if not media_id:
        return jsonify({"error": "media_id is required"}), 400
    if not artist and not title:
        return jsonify({"error": "artist or title is required"}), 400
    store = getattr(current_app, 'media_library', None)
    if store is None:
        return jsonify({"error": "media library not configured"}), 503
    existing = store.get(media_id)
    if existing is None:
        return jsonify({"error": "media_id not found"}), 404
    # Preserve a field the caller left blank rather than wiping the existing value.
    store.set_metadata(media_id, artist or existing.get("artist", ""),
                       title or existing.get("title", ""))
    return jsonify({"success": True, "record": store.get(media_id)})


def _resolve_media_path(file_path):
    """Resolve a client-supplied path to a real, allowed on-disk path or None.

    Mirrors preview._resolve_local_path: a path is allowed if it validates
    against a configured media_folders root, OR it sits inside the external
    media mount (the 4TB catalog SSD). This lets /media/info probe both internal
    downloads and external catalog files with the same guard.
    """
    if not file_path:
        return None
    media = current_app.media
    real = media.validate_path(file_path)
    if not real:
        mount = (getattr(media, "config", None) or {}).get("external_media_mount")
        if mount:
            cand = os.path.realpath(existing_unicode_variant(file_path))
            real_mount = os.path.realpath(mount)
            if (cand == real_mount or cand.startswith(real_mount + os.sep)) and os.path.exists(cand):
                real = cand
    return real


@routes_bp.route('/media/info', methods=['POST'])
def media_info():
    """Technical details (container/codec/resolution/audio) for one media file.

    Powers the "click the format pill → technical details" modal. Accepts a
    file path, validates it against allowed roots (internal + external catalog),
    then runs a fast ffprobe metadata probe.
    """
    data = request.get_json(silent=True) or {}
    file_path = (data.get('file_path') or '').strip()
    if not file_path:
        return jsonify({"ok": False, "error": "file_path is required"}), 400
    real = _resolve_media_path(file_path)
    if not real:
        return jsonify({"ok": False, "error": "File not found or outside allowed folders"}), 404
    info = mediainfo.probe_media_info(real)
    info["filename"] = os.path.basename(real)
    return jsonify(info)


@routes_bp.route('/delete', methods=['POST'])
def delete_media():
    """Deletes a media file (only from download folder)."""
    file_path = request.json.get('file_path')
    if not file_path:
        return jsonify({"error": "file_path is required"}), 400

    media = current_app.media
    cfg = current_app.kj_config

    validated = media.validate_path(file_path)
    if not validated:
        return jsonify({"error": "Invalid file path"}), 400

    if not media.is_in_download_folder(validated):
        return jsonify({"error": "Can only delete files from the download folder"}), 403

    log_message(f"Received delete request for: {os.path.basename(validated)}", cfg)

    try:
        media.delete_file(validated)
    except Exception as e:
        log_message(f"Error deleting file: {e}", cfg)
        return jsonify({"error": f"Error deleting file: {e}"}), 500

    return jsonify({"success": True, "message": f"Deleted {os.path.basename(validated)}"})


@routes_bp.route('/library/archive', methods=['POST'])
def library_archive_song():
    """Remove a master-drive song from the library, keeping the file.

    Body: {file_path, reason}. Moves the file into the un-indexed archive
    folder, removes its catalog row and appends {reason, paths, ...} to the
    archive ledger. See library_archive.py.
    """
    data = request.get_json(silent=True) or {}
    file_path = (data.get('file_path') or '').strip()
    reason = data.get('reason') or ''
    cfg = current_app.kj_config
    try:
        record = library_archive.archive_song(
            file_path, reason, cfg, catalog=getattr(current_app, 'catalog', None))
    except library_archive.ArchiveError as e:
        return jsonify({"error": str(e)}), e.status
    log_message(f"Archived from library: {record['filename']} -> {record['archive_path']}"
                f" (reason: {record['reason']})", cfg)
    for w in record.get('warnings', []):
        log_message(f"Library archive warning for {record['filename']}: {w}", cfg)
    return jsonify({"success": True, "record": record})


@routes_bp.route('/catalog-mirror/reload', methods=['POST'])
def catalog_mirror_reload():
    """Reopen the catalog-mirror DB after the sync script's atomic swap."""
    mirror = getattr(current_app, "catalog_mirror", None)
    if mirror is None:
        return jsonify({"error": "catalog mirror not configured"}), 404
    mirror.reload()
    stats = mirror.stats()
    log_message(
        f"Catalog mirror reloaded: usable={stats.get('usable')} "
        f"sources={stats.get('sources')}", current_app.kj_config)
    return jsonify({"success": True, "stats": stats})


@routes_bp.route('/song-id/reload', methods=['POST'])
def song_id_reload():
    """Reopen song_id.db after nomad-catalog-sync's atomic swap (docs/SONG-IDENTIFICATION.md)."""
    ident = getattr(current_app, "song_identifier", None)
    if ident is None:
        return jsonify({"error": "song identifier not configured"}), 404
    ident.reload()
    stats = ident.stats()
    log_message(f"Song-id index reloaded: {stats.get('songs')} songs, run {stats.get('source_run')}",
                current_app.kj_config)
    return jsonify({"success": True, "stats": stats})


@routes_bp.route('/rescan', methods=['POST'])
def handle_rescan():
    """Reloads config and triggers a full media folder rescan."""
    cfg = load_config()
    current_app.kj_config = cfg
    media = current_app.media
    media.config = cfg
    current_app.vlc.config = cfg
    log_message("Rescan requested - reloading config...", cfg)
    media.scan()
    return jsonify({"success": True, "count": len(media.index)})


# Guards the lazy creation of app._master_sync_state so two simultaneous first
# requests can't each build a separate holder (one worker would then update a
# dict that /master-sync/status never reads).
_master_sync_state_init_lock = threading.Lock()


def _master_sync_state(app):
    """Lazily-created holder for the background "Sync Masters" run. One run at a
    time; the button polls /master-sync/status for the result."""
    with _master_sync_state_init_lock:
        st = getattr(app, "_master_sync_state", None)
        if st is None:
            st = {"lock": threading.Lock(), "running": False, "result": None}
            app._master_sync_state = st
        return st


@routes_bp.route('/master-sync/run', methods=['POST'])
def master_sync_run():
    """Trigger an immediate master-mirror GCS sync (the "Sync Masters" button).

    Pulls just-published NOMAD master tracks onto the box on demand instead of
    waiting for the periodic timer. Runs in a background thread so the request
    returns instantly; the button polls /master-sync/status. In-process (no
    sudo) — reuses the timer's flock so a manual run and the timer can't overlap.
    """
    app = current_app._get_current_object()
    state = _master_sync_state(app)
    with state["lock"]:
        if state["running"]:
            return jsonify({"started": False, "running": True})
        state["running"] = True
        state["result"] = None

    def _worker():
        from scripts.sync_masters import run_master_sync_now
        try:
            result = run_master_sync_now(app.kj_config)
        except Exception as exc:  # noqa: BLE001 - surface any failure to the button
            result = {"error": str(exc)}
        with state["lock"]:
            state["running"] = False
            state["result"] = result

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({"started": True, "running": True})


@routes_bp.route('/master-sync/status', methods=['GET'])
def master_sync_status():
    """Progress/result for the most recent "Sync Masters" run (button polls this)."""
    state = _master_sync_state(current_app._get_current_object())
    with state["lock"]:
        return jsonify({"running": state["running"], "result": state["result"]})


@routes_bp.route('/library/replacements', methods=['GET'])
def list_release_replacements():
    """Replaced Nomad releases (old brand code -> remake), from gen's manifest."""
    return jsonify({"replacements": release_replacements.load_map(current_app.kj_config)})


@routes_bp.route('/library/replacements/apply', methods=['POST'])
def apply_release_replacements():
    """Move not-yet-sung rotation entries off replaced releases (master sync pokes this)."""
    changes = release_replacements.relink_rotation(
        getattr(current_app, 'rotation', None), current_app.kj_config)
    if changes:
        log_message(f"Moved {len(changes)} rotation entr{'y' if len(changes) == 1 else 'ies'} "
                    f"onto remade releases", current_app.kj_config)
    return jsonify({"success": True, "changes": changes})


@routes_bp.route('/filler_music', methods=['GET'])
def list_filler_music():
    """Returns a list of available filler music files."""
    filler_dir = current_app.kj_config.get('filler_music_dir', '')
    if not filler_dir:
        return jsonify([])
    try:
        files = [
            f for f in os.listdir(filler_dir)
            if f.endswith(('.mp3', '.wav', '.ogg', '.flac'))
        ]
        return jsonify(files)
    except FileNotFoundError:
        return jsonify([])


@routes_bp.route('/filler_music', methods=['POST'])
def set_filler_music():
    """Sets the filler music track and starts playing it at a random time."""
    blocked = _check_sleep_mode()
    if blocked:
        return blocked
    track_name = request.json.get('track_name')
    if not track_name:
        return jsonify({"error": "Track name is required"}), 400

    vlc = current_app.vlc
    cfg = current_app.kj_config
    filler_dir = cfg.get('filler_music_dir', '')
    new_track_path = os.path.join(filler_dir, track_name)
    if not os.path.exists(new_track_path):
        return jsonify({"error": "Track not found"}), 404

    filler_port = cfg.get('filler_vlc_port', 8081)
    filler_pw = cfg.get('filler_vlc_password', 'filler')

    vlc.current_filler_track = track_name
    vlc._save_state()
    log_message(f"Changing filler music to: {track_name}", cfg)

    # Enqueue the new track (always — updates playlist for when filler resumes)
    vlc.send_command(filler_port, filler_pw, "pl_stop")
    time.sleep(0.1)
    vlc.send_command(filler_port, filler_pw, "pl_empty")
    time.sleep(0.1)
    vlc.send_command(filler_port, filler_pw, f"in_enqueue&input={new_track_path}", is_path=True)
    time.sleep(0.1)

    # Skip playback if karaoke is active — ALSA device is held by karaoke VLC.
    # The track will start when karaoke ends and fade_in_filler is called.
    if vlc.karaoke_active:
        log_message(f"Filler track queued (karaoke active, not starting playback).", cfg)
        return jsonify({"success": True})

    vlc.send_command(filler_port, filler_pw, "pl_play")

    time.sleep(0.5)

    status = vlc.send_command(filler_port, filler_pw, "")
    if status and 'length' in status and status['length'] > 0:
        duration = status['length']
        random_time = random.randint(0, max(0, int(duration) - 5))
        log_message(f"Seeking filler music to {random_time}s (duration: {duration}s)", cfg)
        vlc.send_command(filler_port, filler_pw, f"seek&val={random_time}")

    vlc.send_command(filler_port, filler_pw, f"volume&val={vlc.filler_volume}")

    return jsonify({"success": True})


# --- Filler music library (Manage filler music modal; see filler_library.py) ---

def _filler_error(e, status=400):
    return jsonify({"error": str(e)}), status


def _current_filler_track():
    return getattr(current_app.vlc, 'current_filler_track', None)


@routes_bp.route('/filler_music/library', methods=['GET'])
def filler_library_list():
    """Tracks with display labels, sizes and durations, plus free disk space."""
    cfg = current_app.kj_config
    directory = filler_library.filler_dir(cfg)
    current = _current_filler_track()
    return jsonify({
        "tracks": filler_library.list_tracks(cfg, current),
        "current": current,
        "free_bytes": filler_library.free_bytes(directory) if directory else None,
        "max_upload_bytes": filler_library.MAX_UPLOAD_BYTES,
        "default_clip_s": filler_library.DEFAULT_CLIP_S,
    })


@routes_bp.route('/filler_music/file/<path:name>', methods=['GET'])
def filler_music_file(name):
    """Serve a filler track so the modal can preview it in the browser (range-capable)."""
    directory = filler_library.filler_dir(current_app.kj_config)
    if not filler_library.track_path(directory, name):
        return jsonify({"error": "Track not found"}), 404
    return send_from_directory(directory, name, conditional=True)


@routes_bp.route('/filler_music/rename', methods=['POST'])
def filler_music_rename():
    """Change a track's display name (the file on disk keeps its name)."""
    data = request.get_json(silent=True) or {}
    cfg = current_app.kj_config
    directory = filler_library.filler_dir(cfg)
    name = data.get('name')
    if not filler_library.track_path(directory, name):
        return jsonify({"error": "Track not found"}), 404
    filler_library.set_label(directory, name, data.get('label'))
    return jsonify({"success": True})


@routes_bp.route('/filler_music/delete', methods=['POST'])
def filler_music_delete():
    data = request.get_json(silent=True) or {}
    try:
        filler_library.delete_track(current_app.kj_config, data.get('name'), _current_filler_track())
    except filler_library.FillerError as e:
        return _filler_error(e, 409 if 'playing now' in str(e) else 404)
    return jsonify({"success": True})


@routes_bp.route('/filler_music/youtube-info', methods=['POST'])
def filler_music_youtube_info():
    """Title/length of a pasted YouTube link, to pre-fill the add form."""
    url = (request.get_json(silent=True) or {}).get('url')
    try:
        return jsonify(filler_library.youtube_info(current_app.kj_config, url))
    except filler_library.FillerError as e:
        return _filler_error(e)


@routes_bp.route('/filler_music/import', methods=['POST'])
def filler_music_import():
    """Start a background YouTube -> MP3 import. Poll /filler_music/jobs/<id>."""
    data = request.get_json(silent=True) or {}
    try:
        job_id = filler_library.start_youtube_import(
            current_app.kj_config, data.get('url'), data.get('label'),
            data.get('start'), data.get('duration'), bool(data.get('normalize')),
            bool(data.get('smooth_loop')))
    except filler_library.FillerError as e:
        return _filler_error(e, 409 if 'still running' in str(e) else 400)
    return jsonify({"job_id": job_id})


@routes_bp.route('/filler_music/upload', methods=['POST'])
def filler_music_upload():
    """Upload an audio/video file; it is converted to MP3 (optionally clipped) in the background."""
    cfg = current_app.kj_config
    directory = filler_library.filler_dir(cfg)
    if not directory:
        return jsonify({"error": "No filler music folder is configured"}), 400
    if (request.content_length or 0) > filler_library.MAX_UPLOAD_BYTES + 1024 * 1024:
        mb = filler_library.MAX_UPLOAD_BYTES // (1024 * 1024)
        return jsonify({"error": f"File is too large (limit {mb} MB)"}), 413
    file = request.files.get('file')
    if not file or not file.filename:
        return jsonify({"error": "No file provided"}), 400
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=directory, prefix='.upload-')
    os.close(fd)
    try:
        file.save(tmp_path)
        job_id = filler_library.start_file_import(
            cfg, tmp_path, file.filename, request.form.get('label'),
            request.form.get('start'), request.form.get('duration'),
            request.form.get('normalize') in ('1', 'true', 'on'),
            request.form.get('smooth_loop') in ('1', 'true', 'on'))
    except Exception as e:
        # Includes disk-full mid-save; the job owns the file only once started.
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        if isinstance(e, filler_library.FillerError):
            return _filler_error(e, 409 if 'still running' in str(e) else 400)
        raise
    return jsonify({"job_id": job_id})


@routes_bp.route('/filler_music/smooth', methods=['POST'])
def filler_music_smooth():
    """Save a loop-smoothed copy of an existing track (end crossfaded into the start)."""
    name = (request.get_json(silent=True) or {}).get('name')
    try:
        job_id = filler_library.start_smooth_existing(current_app.kj_config, name)
    except filler_library.FillerError as e:
        return _filler_error(e, 409 if 'still running' in str(e) else 404 if 'not found' in str(e) else 400)
    return jsonify({"job_id": job_id})


@routes_bp.route('/filler_music/jobs/<job_id>', methods=['GET'])
def filler_music_job(job_id):
    job = filler_library.jobs.get(job_id)
    if not job:
        return jsonify({"error": "Unknown job"}), 404
    return jsonify(job)


@routes_bp.route('/status')
def get_status():
    """Gets the status of the karaoke player."""
    global _browser_mode
    vlc = current_app.vlc
    media = current_app.media

    status = vlc.get_karaoke_status()

    # Get display name for currently playing file
    current_playing = None
    cpp = vlc.current_playing_path
    if cpp and cpp in media.index:
        current_playing = media.index[cpp].get('display_name')
    elif cpp:
        current_playing = os.path.basename(cpp)

    dl_queue = current_app.download_queue['items']

    # Browser mode status (Chromium)
    # Sync _browser_mode flag with actual Chromium process state
    chromium = getattr(current_app, 'chromium', None)
    browser_status = chromium.get_status() if chromium else {'running': False, 'pid': None, 'url': None}
    if _browser_mode and not browser_status['running']:
        _browser_mode = False
    elif not _browser_mode and browser_status['running']:
        _browser_mode = True
    browser_status['enabled'] = _browser_mode

    # Build rotation download status map
    rotation_downloads = {}
    if hasattr(current_app, 'rotation') and current_app.rotation:
        with current_app._get_current_object()._download_lock:
            for item in current_app.download_queue['items']:
                rot_id = item.get('rotation_entry_id')
                if rot_id:
                    rotation_downloads[str(rot_id)] = {
                        "status": item.get('status', 'unknown'),
                        "progress": item.get('progress', 0),
                        "file_path": item.get('file_path'),
                        "source": item.get('source'),
                        "source_detail": item.get('source_detail'),
                    }

    response_payload = {
        "state": status.get('state', 'stopped'),
        "current_playing": current_playing,
        "current_playing_path": cpp,
        "current_filler_track": vlc.current_filler_track,
        "time": status.get('time', 0),
        "length": status.get('length', 0),
        "audio_device": vlc.audio_device,
        "vlc_enabled": vlc.enabled,
        "audio_error": vlc.audio_error,
        "download_queue": dl_queue,
        "karaoke_volume": vlc.karaoke_volume,
        "filler_volume": vlc.filler_volume,
        "browser_mode": browser_status,
        "rotation_downloads": rotation_downloads,
        "pitch_semitones": vlc.pitch_semitones,
        # Original-vocals guide: current guide level + whether the currently
        # playing master has a resolvable guide (computed statelessly from the
        # playing path, so it's correct during filler/stopped too). mpv only.
        "original_vocals_volume": getattr(vlc, 'vocals_volume', 0),
        # False when audio processing is disabled (supports_pitch=False) so the
        # frontend hides the Original Vocals slider — nothing to mix.
        "has_vocals_track": (
            getattr(vlc, 'render_mode', None) == RENDER_MODE_MPV
            and getattr(vlc, 'supports_pitch', False)
            and _resolve_vocals_guide(cpp, current_app.kj_config) is not None
        ),
        "renderer": vlc.describe_renderer(),
        "player_alert": vlc.player_alert,
        "player_health_events": vlc.player_health_events,
        "external_media_alert": (
            current_app.external_media_monitor.alert
            if getattr(current_app, 'external_media_monitor', None) else None
        ),
        "ssd_power": _ssd_power_status(),
    }
    try:
        response_payload["simple_mode"] = current_app.sing_store.is_simple_mode()
    except Exception:
        response_payload["simple_mode"] = False
    return jsonify(response_payload)


@routes_bp.route('/fix_audio', methods=['POST'])
def fix_audio():
    """Emergency recovery: restarts both VLC instances to fix audio device conflicts."""
    vlc = current_app.vlc
    cfg = current_app.kj_config
    log_message("Fix audio requested - restarting playback instances...", cfg)
    vlc.audio_error = False
    vlc.restart_instances()
    return jsonify({"success": True, "message": "Playback instances restarted."})


@routes_bp.route('/player-crash/ack', methods=['POST'])
def player_crash_ack():
    """Operator dismissed the video-player crash banner — acknowledge events up
    to the given id so /status stops surfacing them."""
    data = request.get_json(silent=True) or {}
    current_app.vlc.ack_player_alerts(data.get('id', 0))
    return jsonify({"success": True})


@routes_bp.route('/audio_device', methods=['GET'])
def get_audio_device():
    """Returns the current audio device and available devices."""
    return jsonify({
        "current": current_app.vlc.audio_device,
        "available": current_app.kj_config.get('audio_devices', {}),
    })


@routes_bp.route('/search')
def search_catalog():
    """Full-text search across the external media catalog."""
    catalog = current_app.catalog
    if not catalog.is_available():
        return jsonify({"error": "Catalog not available. Build it first via POST /catalog/build"}), 503

    query = request.args.get('q', '').strip()
    if not query:
        return jsonify([])

    try:
        limit = min(int(request.args.get('limit', 50)), 200)
    except (ValueError, TypeError):
        limit = 50
    try:
        offset = max(int(request.args.get('offset', 0)), 0)
    except (ValueError, TypeError):
        offset = 0

    results = catalog.search(query, limit=limit, offset=offset)
    return jsonify(results)


@routes_bp.route('/library/search')
def library_search():
    """Typo-tolerant search over the local library only (media index + external
    catalog), via the SAME engine as rotation search — ``unified_search`` with
    ``local_only=True`` (text_normalize + FTS5 + trigram + fuzzy_match). Backs
    the Library panel's filter so "boks" finds "Books from Boxes" there exactly
    as it does in rotation search. Rows are annotated + ranked; external-catalog
    rows carry ``folder``, media-index rows carry ``duration``.
    """
    query = request.args.get('q', '').strip()
    if len(query) < 2:
        return jsonify({"error": "Query must be at least 2 characters"}), 400
    try:
        limit = int(request.args.get('limit', 50))
    except (ValueError, TypeError):
        limit = 50
    limit = max(1, min(limit, 200))

    result = unified_search(
        query, current_app._get_current_object(),
        local_only=True, catalog_limit=limit)
    rows = result["local"]
    if len(rows) > limit:
        # unified_search puts external-catalog rows first and media-index rows
        # (incl. the typo-tolerant fuzzy hits this endpoint exists for) after
        # them — a plain [:limit] would cut exactly those local files whenever
        # the 415K-row catalog alone fills the budget. Keep media rows
        # (bounded: exact matches + LOCAL_FUZZY_LIMIT) in preference to
        # catalog overflow. Media rows have no ``folder`` column.
        media_rows = [r for r in rows if "folder" not in r]
        catalog_rows = [r for r in rows if "folder" in r]
        rows = (media_rows[:limit]
                + catalog_rows[:max(0, limit - len(media_rows))])
    return jsonify({"results": rows})


@routes_bp.route('/catalog/stats')
def catalog_stats():
    """Return catalog statistics."""
    catalog = current_app.catalog
    available = catalog.is_available()
    if available:
        stats = catalog.stats()
        return jsonify({"available": True, **stats})
    return jsonify({"available": False, "total": 0, "by_format": {}})


@routes_bp.route('/catalog/build', methods=['POST'])
def catalog_build():
    """Build or rebuild the external media catalog from a file list."""
    catalog = current_app.catalog
    cfg = current_app.kj_config

    # Accept path from request body or fall back to config
    data = request.get_json(silent=True) or {}
    file_list_path = data.get('file_list_path') or cfg.get('external_file_list', '')

    if not file_list_path:
        return jsonify({"error": "No file_list_path provided and external_file_list not configured"}), 400
    if not os.path.isfile(file_list_path):
        return jsonify({"error": f"File list not found: {file_list_path}"}), 404

    # Auto-detect mount prefix rewriting
    mount_replace = None
    mount = cfg.get('external_media_mount', '').rstrip('/')
    if mount:
        # Common pattern: Mac uses /Volumes/X, Pi uses /mnt/X
        volume_name = os.path.basename(mount)
        if volume_name:
            mac_prefix = f'/Volumes/{volume_name}/'
            pi_prefix = mount + '/'
            mount_replace = (mac_prefix, pi_prefix)

    # Songs the KJ archived out of the library are still in the static
    # manifest; skip them or every rebuild would bring them back.
    skip = library_archive.archived_paths(cfg)
    log_message(f"Building external catalog from {file_list_path}"
                f" (skipping {len(skip)} archived)...", cfg)
    count = catalog.build_from_file_list(file_list_path, mount_replace=mount_replace,
                                         skip_paths=skip)
    log_message(f"External catalog built: {count} entries.", cfg)
    return jsonify({"success": True, "count": count})


@routes_bp.route('/audio_device', methods=['POST'])
def set_audio_device():
    """Switches the audio output device by restarting VLC instances."""
    vlc = current_app.vlc
    cfg = current_app.kj_config
    device = request.json.get('device')
    available = cfg.get('audio_devices', {})
    if not device:
        return jsonify({"error": "Device is required"}), 400
    if device not in available:
        return jsonify({"error": f"Unknown device '{device}'. Available: {list(available.keys())}"}), 400
    if device == vlc.audio_device:
        return jsonify({"success": True, "message": "Already using that device."})

    log_message(f"Switching audio device from '{vlc.audio_device}' to '{device}'...", cfg)
    vlc.audio_device = device
    threading.Thread(target=vlc.restart_instances).start()
    return jsonify({"success": True, "message": f"Switching to {available[device]}. VLC restarting..."})


@routes_bp.route('/audio/scan', methods=['POST'])
def scan_hdmi_audio():
    """Scans ALSA for HDMI audio devices and their jack connection state."""
    cfg = current_app.kj_config
    devices = {}

    # Parse aplay -l for HDMI device names (e.g. "card 0: ... device 3: HDMI 0 ...")
    try:
        aplay_out = subprocess.run(
            ['aplay', '-l'], capture_output=True, text=True, timeout=5,
        ).stdout
    except (subprocess.TimeoutExpired, FileNotFoundError):
        aplay_out = ''

    hdmi_pcms = {}  # dev_num -> name, e.g. {3: "HDMI 0", 7: "HDMI 1"}
    for m in re.finditer(
        r'card 0: .+device (\d+): (.+?) \[', aplay_out,
    ):
        dev_num, dev_name = m.group(1), m.group(2).strip()
        if 'HDMI' in dev_name.upper():
            hdmi_pcms[dev_num] = dev_name

    if not hdmi_pcms:
        # Fallback: assume standard Intel HDA HDMI devices
        for num, name in [('3', 'HDMI 0'), ('7', 'HDMI 1'),
                          ('8', 'HDMI 2'), ('9', 'HDMI 3')]:
            hdmi_pcms[num] = name

    # Parse amixer -c 0 contents for jack state
    try:
        amixer_out = subprocess.run(
            ['amixer', '-c', '0', 'contents'], capture_output=True, text=True, timeout=5,
        ).stdout
    except (subprocess.TimeoutExpired, FileNotFoundError):
        amixer_out = ''

    for dev_num, dev_name in hdmi_pcms.items():
        hw_id = f'hw:0,{dev_num}'
        # Check jack state: look for "HDMI/DP,pcm=N Jack" then "values=on/off"
        pattern = rf'HDMI/DP,pcm={dev_num} Jack.*?values=(on|off)'
        match = re.search(pattern, amixer_out, re.DOTALL)
        connected = match.group(1) == 'on' if match else False
        devices[hw_id] = {'name': dev_name, 'connected': connected}

    # Parse current hw device from /etc/asound.conf
    current_hw = None
    try:
        asound_conf = open('/etc/asound.conf').read()
        hw_match = re.search(r'"(hw:\d+,\d+)"', asound_conf)
        if hw_match:
            current_hw = hw_match.group(1)
    except FileNotFoundError:
        pass

    log_message(f"HDMI scan: {devices}", cfg)
    return jsonify({
        'devices': devices,
        'current': current_app.vlc.audio_device,
        'current_hw': current_hw,
    })


@routes_bp.route('/audio/switch-hdmi', methods=['POST'])
def switch_hdmi_audio():
    """Switches the HDMI audio output by rewriting /etc/asound.conf and restarting VLC."""
    device = (request.json or {}).get('device', '').strip()
    if not re.match(r'^hw:\d+,\d+$', device):
        return jsonify({'error': f'Invalid device format: {device}'}), 400

    cfg = current_app.kj_config
    vlc = current_app.vlc

    asound_conf = f"""# HDMI audio output — configured from web UI
# Active device: {device}
pcm.hdmiout {{
    type plug
    slave {{
        pcm "{device}"
    }}
}}

ctl.hdmiout {{
    type hw
    card 0
}}
"""

    log_message(f"Switching HDMI audio to {device}...", cfg)
    result = subprocess.run(
        ['sudo', 'tee', '/etc/asound.conf'],
        input=asound_conf, capture_output=True, text=True, timeout=5,
    )
    if result.returncode != 0:
        return jsonify({'error': f'Failed to write asound.conf: {result.stderr}'}), 500

    # Ensure VLC uses hdmiout (the ALSA alias we just updated)
    if vlc.audio_device != 'hdmiout':
        vlc.audio_device = 'hdmiout'

    threading.Thread(target=vlc.restart_instances).start()
    return jsonify({'success': True, 'message': f'Switched HDMI to {device}. VLC restarting...'})


# --- Overlay Management ---

@routes_bp.route('/overlays', methods=['GET'])
def list_overlays():
    """Returns all configured overlays."""
    return jsonify(current_app.overlay_manager.list_overlays())


@routes_bp.route('/overlays/import', methods=['POST'])
def import_overlays():
    """Replaces all overlays with imported config."""
    data = request.get_json(silent=True)
    if data is None or not isinstance(data, list):
        return jsonify({"error": "Expected a JSON array of overlays"}), 400
    try:
        imported = current_app.overlay_manager.import_overlays(data)
        _sync_follow_event_url()
        return jsonify({"success": True, "count": len(imported), "overlays": imported})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/overlays', methods=['POST'])
def create_overlay():
    """Creates a new overlay."""
    data = request.get_json(silent=True)
    if not data or 'type' not in data:
        return jsonify({"error": "type is required"}), 400
    try:
        overlay = current_app.overlay_manager.create_overlay(data)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    _sync_follow_event_url()
    overlay = current_app.overlay_manager.get_overlay(overlay['id'])
    return jsonify(overlay), 201


@routes_bp.route('/overlays/presets/<preset_name>', methods=['POST'])
def create_overlay_preset(preset_name):
    """Create a new overlay from a named preset."""
    try:
        overlay = current_app.overlay_manager.create_preset(preset_name)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    _sync_follow_event_url()
    overlay = current_app.overlay_manager.get_overlay(overlay['id'])
    return jsonify(overlay), 201


def _sync_follow_event_url():
    """Fill the current event URL into any follow-event-url QR overlay right
    away, rather than leaving it blank/stale until the next token change."""
    try:
        sync_event_url_overlays(current_app.overlay_manager, _scan_to_sing_url())
    except Exception:
        import logging
        logging.getLogger(__name__).exception("event-url overlay sync failed")


def _scan_to_sing_url():
    """Compose the current public sing URL for the active token."""
    cfg = current_app.kj_config or {}
    token = current_app.sing_store.get_token()
    return get_event_url(cfg, token, scope='public')




@routes_bp.route('/overlays/<overlay_id>', methods=['GET'])
def get_overlay(overlay_id):
    """Returns a single overlay by ID."""
    overlay = current_app.overlay_manager.get_overlay(overlay_id)
    if not overlay:
        return jsonify({"error": "Overlay not found"}), 404
    return jsonify(overlay)


@routes_bp.route('/overlays/<overlay_id>', methods=['PUT'])
def update_overlay(overlay_id):
    """Updates an existing overlay."""
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "Request body required"}), 400
    overlay = current_app.overlay_manager.update_overlay(overlay_id, data)
    if not overlay:
        return jsonify({"error": "Overlay not found"}), 404

    _sync_follow_event_url()
    overlay = current_app.overlay_manager.get_overlay(overlay_id)
    return jsonify(overlay)


@routes_bp.route('/overlays/<overlay_id>', methods=['DELETE'])
def delete_overlay(overlay_id):
    """Deletes an overlay."""
    if current_app.overlay_manager.delete_overlay(overlay_id):
        return jsonify({"success": True})
    return jsonify({"error": "Overlay not found"}), 404


@routes_bp.route('/overlays/<overlay_id>/toggle', methods=['POST'])
def toggle_overlay(overlay_id):
    """Toggles the enabled state of an overlay."""
    overlay = current_app.overlay_manager.toggle_enabled(overlay_id)
    if not overlay:
        return jsonify({"error": "Overlay not found"}), 404
    return jsonify(overlay)


@routes_bp.route('/overlays/<overlay_id>/toggle-video', methods=['POST'])
def toggle_overlay_video(overlay_id):
    """Toggles the show_over_video state of an overlay."""
    overlay = current_app.overlay_manager.toggle_show_over_video(overlay_id)
    if not overlay:
        return jsonify({"error": "Overlay not found"}), 404
    return jsonify(overlay)


# --- Wallpaper ---

@routes_bp.route('/wallpaper', methods=['GET'])
def get_wallpaper():
    """Serve the current desktop wallpaper image as a thumbnail."""
    kjdata_dir = os.path.expanduser('~/kjdata')
    desktop_dir = os.path.join(APP_DIR, '..', 'desktop')
    # Prefer custom wallpaper in ~/kjdata/, fall back to git-tracked default
    for path in [
        os.path.join(kjdata_dir, 'wallpaper.jpg'),
        os.path.join(kjdata_dir, 'rotation-bg.png'),
        os.path.join(desktop_dir, 'rotation-bg.png'),
    ]:
        if os.path.exists(path):
            from flask import send_file
            return send_file(os.path.abspath(path), mimetype='image/jpeg')
    return jsonify({"error": "No wallpaper found"}), 404


@routes_bp.route('/wallpaper', methods=['POST'])
def upload_wallpaper():
    """Upload a new desktop wallpaper image.

    Saves the original, generates a 1080p rotation-bg.png for conky,
    and sets the XFCE desktop wallpaper on all monitors.
    """
    if 'file' not in request.files:
        return jsonify({"error": "No file provided"}), 400
    file = request.files['file']
    if not file.filename:
        return jsonify({"error": "No filename"}), 400

    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in {'.jpg', '.jpeg', '.png', '.webp'}:
        return jsonify({"error": f"Unsupported image format: {ext}"}), 400

    # Store wallpapers in ~/kjdata/ (survives git pull/reset) and also write
    # rotation-bg.png to the desktop dir for conky (gitignored)
    kjdata_dir = os.path.expanduser('~/kjdata')
    os.makedirs(kjdata_dir, exist_ok=True)
    desktop_dir = os.path.abspath(os.path.join(APP_DIR, '..', 'desktop'))
    wallpaper_path = os.path.join(kjdata_dir, 'wallpaper.jpg')
    rotation_bg_path = os.path.join(desktop_dir, 'rotation-bg.png')

    try:
        from PIL import Image
        # Save original upload as wallpaper.jpg
        img = Image.open(file.stream)
        img = img.convert('RGB')
        img.save(wallpaper_path, 'JPEG', quality=95)
        cfg = current_app.kj_config
        log_message(f"Wallpaper uploaded: {file.filename} ({img.size[0]}x{img.size[1]})", cfg)

        # Generate 1080p rotation background for conky + backup in ~/kjdata/
        bg = img.resize((1920, 1080), Image.LANCZOS)
        bg.save(rotation_bg_path, 'PNG')
        bg.save(os.path.join(kjdata_dir, 'rotation-bg.png'), 'PNG')
        log_message("Generated rotation-bg.png (1920x1080)", cfg)

        # Set XFCE desktop wallpaper on all monitors
        _set_xfce_wallpaper(wallpaper_path)

    except Exception as e:
        return jsonify({"error": f"Failed to process image: {e}"}), 500

    return jsonify({"success": True, "size": list(img.size)})


def _set_xfce_wallpaper(image_path):
    """Set the XFCE desktop wallpaper on all monitors via xfconf-query."""
    try:
        uid_result = subprocess.run(
            ['id', '-u', 'nomad'], capture_output=True, text=True, timeout=5,
        )
        uid = uid_result.stdout.strip()
        env = os.environ.copy()
        env['DISPLAY'] = ':0'
        env['DBUS_SESSION_BUS_ADDRESS'] = f'unix:path=/run/user/{uid}/bus'

        # List all wallpaper properties
        result = subprocess.run(
            ['sudo', '-u', 'nomad', 'xfconf-query', '-c', 'xfce4-desktop', '-l'],
            capture_output=True, text=True, timeout=10, env=env,
        )
        props = [line.strip() for line in result.stdout.splitlines() if 'last-image' in line]

        for prop in props:
            subprocess.run(
                ['sudo', '-u', 'nomad', 'xfconf-query', '-c', 'xfce4-desktop',
                 '-p', prop, '-s', image_path],
                capture_output=True, text=True, timeout=5, env=env,
            )
    except Exception:
        pass  # Best-effort; wallpaper via conky still works


# --- Karaoke Nerds Search ---

@routes_bp.route('/karaoke-nerds/search', methods=['POST'])
def kn_search():
    """Search the KaraokeNerds catalogs, composed server-side via unified_search.

    Backed by our own catalog copies (local mirror first, Divebar Cloud
    Function fallback — never a live scrape of karaokenerds.com). Returns the
    same song-grouped shape as singer search, ``{songs, karaoke_nerds_timeout}``:
    one group per normalized (artist, title) holding local files, KN tracks
    (with ``local_path`` / Divebar mirror cross-ref) and standalone GCS-mirror
    files, ranked best-first — so the panel and the singer UI can never
    disagree about which versions a song has. Unlike the singer flow, disc-only
    KN tracks are kept (for brands we don't already have) as information.

    The KJ panel's "Sort:" dropdown re-orders this list client-side
    (``sortKNGroups`` in app.js); this order is its "Best match" mode.
    """
    data = request.get_json(silent=True) or {}
    query = data.get('query', '').strip()
    if not query or len(query) < 2:
        return jsonify({"error": "Query must be at least 2 characters"}), 400

    cfg = current_app.kj_config
    log_message(f"Karaoke Nerds search: {query}", cfg)
    # Same local-catalog cap as singer search (sing_search_catalog_limit):
    # the picker's default 10 truncates popular songs' library versions.
    return jsonify(unified_search(
        query, current_app._get_current_object(), grouped=True,
        include_disc_only=True,
        catalog_limit=_kn_panel_catalog_limit(current_app.kj_config)))


def _kn_panel_catalog_limit(cfg):
    try:
        return max(1, min(int(cfg.get("sing_search_catalog_limit") or 60), 200))
    except (TypeError, ValueError):
        return 60


@routes_bp.route('/karaoke-nerds/config', methods=['GET'])
def kn_get_config():
    """Returns the brand-priority config: two ranked lists + alias hints.

    Design spec: docs/archive/2026-05-22-choose-best-version-design.md § 3b.
    """
    cfg = current_app.kj_config

    def _list_or_default(key, default):
        v = cfg.get(key)
        if not v:
            return list(default)
        return [str(c).upper().strip() for c in v if str(c).strip()]

    aliases = {}
    for canonical, alias_list, _display in version_priority.COMMUNITY_BRANDS:
        aliases[canonical] = list(alias_list)
    for canonical, alias_list, _display in version_priority.COMMERCIAL_BRANDS:
        aliases[canonical] = list(alias_list)

    return jsonify({
        "priority_community": _list_or_default(
            "kn_priority_community", version_priority.COMMUNITY_DEFAULTS),
        "priority_commercial": _list_or_default(
            "kn_priority_commercial", version_priority.COMMERCIAL_DEFAULTS),
        "aliases": aliases,
    })


@routes_bp.route('/karaoke-nerds/config', methods=['POST'])
def kn_set_config():
    """Updates brand-priority config (two lists of canonical codes)."""
    data = request.get_json(silent=True) or {}
    community = data.get("priority_community")
    commercial = data.get("priority_commercial")

    if not isinstance(community, list) or not isinstance(commercial, list):
        return jsonify({
            "error": "priority_community and priority_commercial must be lists"
        }), 400

    community = [str(c).upper().strip() for c in community if str(c).strip()]
    commercial = [str(c).upper().strip() for c in commercial if str(c).strip()]

    valid_community = {c for (c, _, _) in version_priority.COMMUNITY_BRANDS}
    valid_commercial = {c for (c, _, _) in version_priority.COMMERCIAL_BRANDS}

    bad_community = [c for c in community if c not in valid_community]
    bad_commercial = [c for c in commercial if c not in valid_commercial]
    if bad_community or bad_commercial:
        problems = []
        if bad_community:
            problems.append(
                f"Unknown community codes: {bad_community}. "
                f"Valid: {sorted(valid_community)}")
        if bad_commercial:
            problems.append(
                f"Unknown commercial codes: {bad_commercial}. "
                f"Valid: {sorted(valid_commercial)}")
        return jsonify({"error": " | ".join(problems)}), 400

    current_app.kj_config['kn_priority_community'] = community
    current_app.kj_config['kn_priority_commercial'] = commercial
    save_config_value('kn_priority_community', community)
    save_config_value('kn_priority_commercial', commercial)
    log_message(
        f"Updated brand priorities: community={community}, commercial={commercial}",
        current_app.kj_config,
    )
    return jsonify({
        "priority_community": community,
        "priority_commercial": commercial,
    })


# --- YouTube Search ---

@routes_bp.route('/youtube/search', methods=['POST'])
def yt_search():
    """Searches YouTube for videos matching the query."""
    data = request.get_json(silent=True) or {}
    query = (data.get('query') or '').strip()
    if len(query) < 2:
        return jsonify({"error": "Query must be at least 2 characters"}), 400

    results = youtube_search.search(query, current_app.kj_config)
    return jsonify(results)


@routes_bp.route('/youtube/status', methods=['GET'])
def youtube_status():
    """Returns YouTube download engine health: yt-dlp, EJS, Deno, cookies, breaker."""
    cfg = current_app.kj_config
    status = youtube_health.get_youtube_status(cfg)
    breaker = _youtube_breaker(current_app)
    if breaker is not None:
        status["breaker"] = breaker.status()
    return jsonify(status)


@routes_bp.route('/youtube/breaker/probe', methods=['POST'])
def youtube_breaker_probe():
    """KJ "Retry now": try the breaker's probe download immediately."""
    breaker = _youtube_breaker(current_app)
    if breaker is None or not breaker.is_open():
        return jsonify({"ok": True, "open": False})
    ok = breaker.probe(current_app.media)
    return jsonify({"ok": ok, "open": breaker.is_open()})


@routes_bp.route('/youtube/cookies', methods=['POST'])
def youtube_upload_cookies():
    """Validates and saves YouTube cookies in Netscape format."""
    data = request.get_json(silent=True) or {}
    content = data.get('content', '')
    if not content:
        return jsonify({'error': 'Cookie content is required'}), 400

    valid, msg = youtube_health.validate_cookies_format(content)
    if not valid:
        return jsonify({'error': msg}), 400

    cfg = current_app.kj_config
    cookies_path = cfg.get('youtube_cookies_file', '')
    if not cookies_path:
        return jsonify({'error': 'youtube_cookies_file not configured'}), 500

    ok, write_msg = youtube_health.write_cookies_file(content, cookies_path)
    if not ok:
        return jsonify({'error': write_msg}), 500

    log_message(f"YouTube cookies uploaded ({msg})", cfg)
    return jsonify({'success': True, 'message': msg})


@routes_bp.route('/youtube/cookies', methods=['DELETE'])
def youtube_delete_cookies():
    """Deletes the YouTube cookies file."""
    cfg = current_app.kj_config
    cookies_path = cfg.get('youtube_cookies_file', '')
    if not cookies_path:
        return jsonify({'error': 'youtube_cookies_file not configured'}), 500

    if os.path.exists(cookies_path):
        os.remove(cookies_path)
        log_message("YouTube cookies deleted.", cfg)
        return jsonify({'success': True, 'message': 'Cookies deleted'})

    return jsonify({'success': True, 'message': 'No cookies file to delete'})


@routes_bp.route('/youtube/upgrade-ytdlp', methods=['POST'])
def youtube_upgrade_ytdlp():
    """Upgrades yt-dlp to the latest version and restarts the service."""
    cfg = current_app.kj_config
    log_message("YouTube: yt-dlp upgrade requested from web UI.", cfg)

    ok, msg = youtube_health.upgrade_ytdlp()
    if not ok:
        log_message(f"YouTube: yt-dlp upgrade failed: {msg}", cfg)
        return jsonify({'error': msg}), 500

    log_message(f"YouTube: {msg}, restarting service...", cfg)

    def do_restart():
        time.sleep(1)
        subprocess.run(['sudo', 'systemctl', 'restart', 'kj-controller'])

    threading.Thread(target=do_restart, daemon=True).start()
    return jsonify({'success': True, 'message': msg, 'restarting': True})


# --- Divebar Search ---

@routes_bp.route('/divebar/search', methods=['POST'])
def divebar_search():
    """Search the Divebar karaoke catalog for community tracks."""
    data = request.get_json(silent=True) or {}
    query = data.get('query', '').strip()
    if not query or len(query) < 2:
        return jsonify({"error": "Query must be at least 2 characters"}), 400

    cfg = current_app.kj_config
    if not cfg.get('divebar_api_url'):
        return jsonify({"error": "Divebar not configured"}), 503

    log_message(f"Divebar search: {query}", cfg)
    results = divebar.search(query, config=cfg)
    return jsonify(results)


@routes_bp.route('/divebar/kn-lookup', methods=['POST'])
def divebar_kn_lookup():
    """Look up which KN song IDs have Divebar versions."""
    data = request.get_json(silent=True) or {}
    kn_ids = data.get('kn_ids', [])
    if not kn_ids or not isinstance(kn_ids, list):
        return jsonify({"error": "kn_ids list required"}), 400

    cfg = current_app.kj_config
    if not cfg.get('divebar_api_url'):
        return jsonify({})

    matches = divebar.lookup_kn_ids(kn_ids, config=cfg)
    return jsonify(matches)


@routes_bp.route('/divebar/status', methods=['GET'])
def divebar_status():
    """Get Divebar catalog status: sync progress, file counts, pipeline health."""
    cfg = current_app.kj_config
    if not cfg.get('divebar_api_url'):
        return jsonify({"error": "Divebar not configured", "configured": False}), 503

    stats = divebar.get_stats(config=cfg)
    if stats:
        stats["configured"] = True
        return jsonify(stats)
    return jsonify({"error": "Could not fetch Divebar status", "configured": True}), 502


@routes_bp.route('/divebar/refresh', methods=['POST'])
def divebar_refresh():
    """Trigger an on-demand refresh of the Divebar pipeline.

    Force-runs the Drive→BigQuery index, Drive→GCS file sync, and xref-rebuild
    scheduler jobs so a track just published to the Nomad Drive (e.g. via
    gen.nomadkaraoke.com) shows up in the catalog without waiting for the
    nightly 2/3/6 AM runs.
    """
    cfg = current_app.kj_config
    if not cfg.get('divebar_api_url'):
        return jsonify({"error": "Divebar not configured"}), 503
    if not cfg.get('divebar_refresh_token'):
        return jsonify({"error": "Divebar refresh token not configured"}), 503

    log_message("Divebar refresh triggered", cfg)
    result = divebar.refresh(config=cfg)
    if result.get("status") == "ok":
        return jsonify(result)
    return jsonify({"error": result.get("message", "Refresh failed")}), 502


@routes_bp.route('/divebar/download', methods=['POST'])
def divebar_download():
    """Download a Divebar track by file_id. Queues it like a YouTube download.

    Body: ``{file_id (required), artist, title, brand_code}``. Filename is
    built server-side via ``build_divebar_filename`` so all enqueue paths
    produce consistent on-disk names.
    """
    data = request.get_json(silent=True) or {}
    file_id = data.get('file_id', '').strip()
    if not file_id:
        return jsonify({"error": "file_id is required"}), 400

    artist = (data.get('artist') or '').strip()
    title = (data.get('title') or '').strip()
    brand_code = (data.get('brand_code') or '').strip()
    fmt = (data.get('format') or '').strip()

    cfg = current_app.kj_config
    app = current_app._get_current_object()

    # Dedup-skip: if we already have this community file on disk, don't re-download.
    existing = _existing_media_for(app, _prospective_media_id(
        "divebar", file_id=file_id, brand_code=brand_code))
    if existing:
        return jsonify({"success": True, "deduped": True,
                        "file_path": existing["file_path"]})

    # Resolve the download spec — pairing a loose CDG with its sibling audio so a
    # bare, silent .cdg is never queued. divebar_ext keeps CDG/zip files off .mp4.
    spec, err = _resolve_divebar_spec(file_id, artist, title, brand_code, fmt, cfg)
    if err:
        msg, status = err
        return jsonify({"error": msg}), status

    # Reuse the existing download queue with the Drive/GCS URL(s)
    from uuid import uuid4
    with app._download_lock:
        items = app.download_queue['items']
        active = [i for i in items if i['status'] in ('queued', 'downloading')]
        if len(active) >= 5:
            return jsonify({"error": "Queue is full (max 5)"}), 409

        item = {
            'id': str(uuid4()),
            'status': 'queued',
            'error': None,
            'file_path': None,
            'added_at': time.time(),
            'completed_at': None,
            **spec,
        }
        items.append(item)
        log_message(f"Queued Divebar download: {item['title']}", cfg)

        if not app.download_queue['worker_running']:
            app.download_queue['worker_running'] = True
            threading.Thread(target=_download_worker, args=[app], daemon=True).start()

    return jsonify({"success": True, "id": item['id']})


# --- Display Resolution ---

def _query_xrandr():
    """Parse xrandr output for connected output, available modes, and current mode."""
    try:
        result = subprocess.run(
            ['xrandr'], capture_output=True, text=True, timeout=5,
            env={**os.environ, 'DISPLAY': ':0'},
        )
        output = result.stdout
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None

    connected_output = None
    modes = []
    current = None

    for line in output.splitlines():
        # Match connected output line, e.g. "HDMI-1 connected primary 1920x1080+0+0 ..."
        if ' connected' in line and not ' disconnected' in line:
            connected_output = line.split()[0]
        # Match mode lines, e.g. "   1920x1080     60.00*+  50.00  ..."
        elif connected_output and line.startswith('   '):
            parts = line.split()
            if parts and re.match(r'^\d+x\d+$', parts[0]):
                mode = parts[0]
                if mode not in modes:
                    modes.append(mode)
                if '*' in line and current is None:
                    current = mode

    if not connected_output:
        return None

    return {'output': connected_output, 'modes': modes, 'current': current}


@routes_bp.route('/display/resolution', methods=['GET'])
def get_display_resolution():
    """Returns the current display resolution and available modes."""
    info = _query_xrandr()
    if not info:
        return jsonify({'current': '', 'available': [], 'output': '', 'error': 'xrandr not available'})
    return jsonify({
        'current': info['current'] or '',
        'available': info['modes'],
        'output': info['output'],
    })


@routes_bp.route('/display/resolution', methods=['POST'])
def set_display_resolution():
    """Sets the display resolution via xrandr (temporary — not persisted to config)."""
    resolution = (request.json or {}).get('resolution', '').strip()
    if not resolution:
        return jsonify({'error': 'Resolution is required'}), 400

    info = _query_xrandr()
    if not info:
        return jsonify({'error': 'xrandr not available'}), 503

    if resolution not in info['modes']:
        return jsonify({'error': f"Resolution '{resolution}' not available. Options: {info['modes']}"}), 400

    cfg = current_app.kj_config
    log_message(f"Setting display resolution to {resolution} on {info['output']}...", cfg)

    result = subprocess.run(
        ['xrandr', '--output', info['output'], '--mode', resolution],
        capture_output=True, text=True, timeout=10,
        env={**os.environ, 'DISPLAY': ':0'},
    )
    if result.returncode != 0:
        return jsonify({'error': f'xrandr failed: {result.stderr.strip()}'}), 500

    return jsonify({'success': True, 'message': f'Resolution set to {resolution}'})


# --- AV Status Helpers ---

def _get_edid_monitor_name(connector):
    """Read EDID binary from sysfs and extract the monitor name descriptor (tag 0xFC)."""
    # Map xrandr connector names to DRM sysfs names
    drm_name = connector.replace('HDMI-', 'HDMI-A-')  # HDMI-1 -> HDMI-A-1, DP-1 stays DP-1
    paths = glob.glob(f'/sys/class/drm/card*-{drm_name}/edid')
    if not paths:
        return None
    try:
        with open(paths[0], 'rb') as f:
            edid = f.read()
        if len(edid) < 128:
            return None
        # Verify EDID header: 00 FF FF FF FF FF FF 00
        if edid[:8] != b'\x00\xff\xff\xff\xff\xff\xff\x00':
            return None
        # Parse four 18-byte descriptor blocks starting at byte 54
        for i in range(4):
            offset = 54 + i * 18
            block = edid[offset:offset + 18]
            if len(block) < 18:
                break
            # Monitor Name descriptor: first two bytes 0x00 0x00, byte 3 = 0xFC
            if block[0] == 0 and block[1] == 0 and block[2] == 0 and block[3] == 0xFC:
                name = block[5:18].decode('ascii', errors='replace')
                return name.replace('\n', '').strip()
    except Exception:
        pass
    return None


def _get_eld_info():
    """Read all valid ELD (EDID-Like Data) entries from /proc/asound for audio capabilities."""
    results = []
    try:
        for eld_path in sorted(glob.glob('/proc/asound/card*/eld#*')):
            try:
                with open(eld_path) as f:
                    content = f.read()
                info = {'path': eld_path}
                for line in content.splitlines():
                    # ELD files use tab-separated key/value
                    if '\t' in line:
                        k, v = line.split('\t', 1)
                        info[k.strip()] = v.strip()
                if info.get('monitor_present') == '1':
                    results.append(info)
            except Exception:
                pass
    except Exception:
        pass
    return results


def _get_pipewire_profile():
    """Get the active PipeWire card profile for the Intel PCH audio card."""
    try:
        result = subprocess.run(
            ['sudo', '-u', 'nomad', 'env', 'XDG_RUNTIME_DIR=/run/user/1000',
             'pactl', 'list', 'cards'],
            capture_output=True, text=True, timeout=5,
        )
        output = result.stdout
        # Find the Intel PCH card section and extract Active Profile
        # The card name contains 'pci-0000_00_1f' for Intel PCH
        in_target_card = False
        for line in output.splitlines():
            if 'pci-0000_00_1f' in line or 'alsa_card' in line.lower():
                in_target_card = True
            if in_target_card and 'Active Profile:' in line:
                return line.split('Active Profile:', 1)[1].strip()
    except Exception:
        pass
    return None


def _get_av_video_status():
    """Get comprehensive video output status from xrandr."""
    try:
        result = subprocess.run(
            ['xrandr'], capture_output=True, text=True, timeout=5,
            env={**os.environ, 'DISPLAY': ':0'},
        )
        output = result.stdout
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return {'connectors': {}, 'active_output': None}

    connectors = {}
    current_connector = None
    current_connected = False

    for line in output.splitlines():
        # Connector status line: "HDMI-1 connected 1920x1080+0+0 ..."
        # or "HDMI-2 disconnected" or "HDMI-1 connected primary 1920x1080+0+0 ..."
        conn_match = re.match(r'^(\S+)\s+(connected|disconnected)', line)
        if conn_match:
            name = conn_match.group(1)
            connected = conn_match.group(2) == 'connected'
            current_connector = name
            current_connected = connected
            connectors[name] = {
                'connected': connected,
                'current_resolution': None,
                'current_refresh': None,
                'available_modes': [],
                'edid_name': None,
            }
        elif current_connector and current_connected and line.startswith('   '):
            # Mode line: "   1920x1080     60.00*+  50.00 ..."
            parts = line.split()
            if parts and re.match(r'^\d+x\d+$', parts[0]):
                mode = parts[0]
                if mode not in connectors[current_connector]['available_modes']:
                    connectors[current_connector]['available_modes'].append(mode)
                if '*' in line and connectors[current_connector]['current_resolution'] is None:
                    for part in parts[1:]:
                        if '*' in part:
                            refresh = part.replace('*', '').replace('+', '')
                            connectors[current_connector]['current_resolution'] = mode
                            connectors[current_connector]['current_refresh'] = refresh
                            break

    # Get EDID monitor names for connected outputs
    for conn_name, conn_info in connectors.items():
        if conn_info['connected']:
            conn_info['edid_name'] = _get_edid_monitor_name(conn_name)

    # Active output: first connected one with a current resolution
    active_output = None
    for conn_name, conn_info in connectors.items():
        if conn_info['connected'] and conn_info['current_resolution']:
            active_output = conn_name
            break

    return {'connectors': connectors, 'active_output': active_output}


def _get_av_audio_status(vlc_device):
    """Get comprehensive audio output status from ALSA, ELD, and PipeWire."""
    # Get HDMI PCM device names from aplay
    try:
        aplay_out = subprocess.run(
            ['aplay', '-l'], capture_output=True, text=True, timeout=5,
        ).stdout
    except (subprocess.TimeoutExpired, FileNotFoundError):
        aplay_out = ''

    hdmi_pcms = {}
    for m in re.finditer(r'card 0: .+device (\d+): (.+?) \[', aplay_out):
        dev_num, dev_name = m.group(1), m.group(2).strip()
        if 'HDMI' in dev_name.upper():
            hdmi_pcms[dev_num] = dev_name

    if not hdmi_pcms:
        for num, name in [('3', 'HDMI 0'), ('7', 'HDMI 1'), ('8', 'HDMI 2'), ('9', 'HDMI 3')]:
            hdmi_pcms[num] = name

    # Get jack states and IEC958 switch states from amixer
    try:
        amixer_out = subprocess.run(
            ['amixer', '-c', '0', 'contents'], capture_output=True, text=True, timeout=5,
        ).stdout
    except (subprocess.TimeoutExpired, FileNotFoundError):
        amixer_out = ''

    # Parse IEC958 Playback Switch states (indexed 0-3).
    # Note: amixer omits ",index=0" for the first entry — treat no-index as 0.
    iec958_states = {}
    for m in re.finditer(
        r"iface=MIXER,name='IEC958 Playback Switch'(?:,index=(\d+))?.*?values=(on|off)",
        amixer_out, re.DOTALL,
    ):
        idx = int(m.group(1)) if m.group(1) is not None else 0
        iec958_states[idx] = m.group(2) == 'on'

    # Build per-PCM-device info
    hdmi_pcm_info = {}
    iec958_idx = 0
    for dev_num in sorted(hdmi_pcms.keys(), key=int):
        dev_name = hdmi_pcms[dev_num]
        hw_id = f'hw:0,{dev_num}'

        jack_pattern = rf'HDMI/DP,pcm={dev_num} Jack.*?values=(on|off)'
        jack_match = re.search(jack_pattern, amixer_out, re.DOTALL)
        connected = jack_match.group(1) == 'on' if jack_match else False

        hdmi_pcm_info[hw_id] = {
            'name': dev_name,
            'connected': connected,
            'iec958': iec958_states.get(iec958_idx, False),
        }
        iec958_idx += 1

    # Get ELD info (monitor names from connected HDMI audio)
    eld_entries = _get_eld_info()
    eld_names = [e.get('monitor_name', '') for e in eld_entries if e.get('eld_valid') == '1']

    # Parse current hw device from /etc/asound.conf
    asound_hw = None
    try:
        with open('/etc/asound.conf') as f:
            asound_conf = f.read()
        hw_match = re.search(r'"(hw:\d+,\d+)"', asound_conf)
        if hw_match:
            asound_hw = hw_match.group(1)
    except FileNotFoundError:
        pass

    pipewire_profile = _get_pipewire_profile()
    pipewire_ok = pipewire_profile is not None and 'analog-stereo' in pipewire_profile

    return {
        'vlc_device': vlc_device,
        'asound_hw': asound_hw,
        'hdmi_pcms': hdmi_pcm_info,
        'eld_names': eld_names,
        'analog_device': 'hw:0,0',
        'pipewire_profile': pipewire_profile,
        'pipewire_ok': pipewire_ok,
        'iec958_states': iec958_states,
    }


# --- AV Output Routes ---

@routes_bp.route('/av/status', methods=['GET'])
def av_status():
    """Returns comprehensive AV output status: video connectors, audio devices, health."""
    cfg = current_app.kj_config
    vlc = current_app.vlc
    video = _get_av_video_status()
    audio = _get_av_audio_status(vlc.audio_device)

    # Health checks
    active_pcm = audio.get('asound_hw')
    active_pcm_info = audio['hdmi_pcms'].get(active_pcm, {}) if active_pcm else {}
    any_iec958_on = any(audio['iec958_states'].values()) if audio['iec958_states'] else False

    health = {
        'video_ok': video['active_output'] is not None,
        'audio_ok': bool(active_pcm_info.get('connected') and active_pcm_info.get('iec958')),
        'asound_matches_active_jack': bool(active_pcm_info.get('connected')),
        'pipewire_profile_ok': audio['pipewire_ok'],
        'iec958_ok': any_iec958_on,
    }

    # Browser audio config
    browser_audio = cfg.get('browser_audio_device', 'same')
    from chromium import PW_PROFILES, ALSA_TO_PW_PROFILE, PW_PROFILE_ANALOG
    if browser_audio == 'same':
        # Resolve what "same as VLC" actually means in PipeWire terms
        resolved = ALSA_TO_PW_PROFILE.get(vlc.audio_device, PW_PROFILE_ANALOG)
    else:
        resolved = browser_audio

    audio['browser_audio'] = {
        'setting': browser_audio,
        'resolved_profile': resolved,
        'available_profiles': PW_PROFILES,
    }

    audio_monitor = {}
    if hasattr(current_app, 'audio_monitor'):
        audio_monitor = current_app.audio_monitor.status()

    return jsonify({'video': video, 'audio': audio, 'health': health, 'audio_monitor': audio_monitor})


@routes_bp.route('/av/browser-audio', methods=['POST'])
def av_set_browser_audio():
    """Set the browser audio output device (PipeWire profile or 'same' to follow VLC)."""
    cfg = current_app.kj_config
    device = (request.json or {}).get('device', '').strip()
    if not device:
        return jsonify({"error": "Device is required"}), 400

    from chromium import PW_PROFILES
    valid = {'same'} | set(PW_PROFILES.keys()) | set(PW_PROFILES.values())
    if device not in valid:
        return jsonify({"error": f"Unknown browser audio device '{device}'"}), 400

    # Normalize: if a profile key like 'hdmi' was given, store the full profile string
    if device in PW_PROFILES:
        device = PW_PROFILES[device]

    save_config_value('browser_audio_device', device)
    cfg['browser_audio_device'] = device
    log_message(f"Browser audio device set to '{device}'.", cfg)
    return jsonify({"success": True, "device": device})


@routes_bp.route('/av/reset', methods=['POST'])
def av_reset():
    """Runs fix-hdmi-audio.sh to restore the full known-good AV state.

    Resets: ALSA hdmiout alias, IEC958 switches, PipeWire profile, display resolution.
    Then resets VLC audio device to 'hdmiout' and restarts VLC instances.
    No state is persisted to config.json.
    """
    cfg = current_app.kj_config
    vlc = current_app.vlc

    # Stop audio monitor if active (must happen before ALSA reset)
    if hasattr(current_app, 'audio_monitor') and current_app.audio_monitor.active:
        log_message("AV reset: stopping audio monitor first...", cfg)
        current_app.audio_monitor.stop()

    script_path = os.path.join(APP_DIR, 'fix-hdmi-audio.sh')
    log_message("AV reset requested — running fix-hdmi-audio.sh...", cfg)

    try:
        result = subprocess.run(
            ['sudo', script_path],  # must run as root to write /etc/asound.conf
            capture_output=True, text=True, timeout=30,
        )
        script_output = result.stdout + result.stderr
        log_message(f"fix-hdmi-audio.sh output: {script_output.strip()}", cfg)

        if result.returncode != 0:
            return jsonify({'error': f'fix-hdmi-audio.sh failed (exit {result.returncode}): {script_output.strip()}'}), 500
    except Exception as e:
        return jsonify({'error': f'Could not run fix-hdmi-audio.sh: {e}'}), 500

    # Reset VLC to use hdmiout (not persisted to config)
    vlc.audio_device = 'hdmiout'
    threading.Thread(target=vlc.restart_instances).start()

    log_message("AV reset complete — VLC restarting with hdmiout.", cfg)
    return jsonify({'success': True, 'message': 'AV reset complete. VLC restarting...'})


@routes_bp.route('/av/vlc-device', methods=['POST'])
def av_set_vlc_device():
    """Sets the ALSA audio output device for both karaoke player and filler.

    Accepts any valid ALSA device string (hw:X,Y format) or named device
    from the audio_devices config. Persists to config.default_audio_device
    and restarts both playback instances so the new device takes effect.
    """
    vlc = current_app.vlc
    cfg = current_app.kj_config
    device = (request.json or {}).get('device', '').strip()

    if not device:
        return jsonify({'error': 'device is required'}), 400

    # Accept hw:X,Y format directly, or named devices from config
    if not re.match(r'^hw:\d+,\d+$', device):
        available = cfg.get('audio_devices', {})
        if device not in available:
            return jsonify({'error': f"Unknown device '{device}'. Use hw:X,Y format or a configured device name."}), 400

    if device == vlc.audio_device and cfg.get('default_audio_device') == device:
        return jsonify({'success': True, 'message': 'Already using that device.'})

    log_message(f"AV: setting playback audio device to '{device}' (persisted)...", cfg)
    save_config_value('default_audio_device', device)
    cfg['default_audio_device'] = device
    vlc.audio_device = device
    threading.Thread(target=vlc.restart_instances).start()
    return jsonify({'success': True, 'message': f'Switching playback to {device}. Restarting...'})


# --- Audio Monitor Routes ---

@routes_bp.route('/audio-monitor/status', methods=['GET'])
def audio_monitor_status():
    """Returns audio monitor state."""
    return jsonify(current_app.audio_monitor.status())


@routes_bp.route('/audio-monitor/start', methods=['POST'])
def audio_monitor_start():
    """Enable audio monitor: switch to PipeWire, start capture stream."""
    monitor = current_app.audio_monitor
    if monitor.active:
        return jsonify({'success': True, 'stream_url': '/audio-monitor/stream', 'message': 'Already running.'})
    threading.Thread(target=monitor.start).start()
    return jsonify({'success': True, 'stream_url': '/audio-monitor/stream'})


@routes_bp.route('/audio-monitor/stop', methods=['POST'])
def audio_monitor_stop():
    """Disable audio monitor: stop capture, restore ALSA."""
    monitor = current_app.audio_monitor
    if not monitor.active:
        return jsonify({'success': True, 'message': 'Already stopped.'})
    threading.Thread(target=monitor.stop).start()
    return jsonify({'success': True})


@routes_bp.route('/audio-monitor/stream', methods=['GET'])
def audio_monitor_stream():
    """Chunked HTTP audio stream (audio/mpeg). Single client only."""
    monitor = current_app.audio_monitor
    if not monitor.active or not monitor._ffmpeg_proc:
        return jsonify({'error': 'Audio monitor not active'}), 404
    if monitor._client_connected:
        return jsonify({'error': 'Another client is already connected'}), 409
    return Response(monitor.stream_generator(), mimetype='audio/mpeg')


# --- System Control ---

@routes_bp.route('/system/restart-app', methods=['POST'])
def restart_app():
    """Restarts the kj-controller service via systemctl."""
    cfg = current_app.kj_config
    log_message("System: restart-app requested from web UI.", cfg)

    def do_restart():
        time.sleep(1)
        subprocess.run(['sudo', 'systemctl', 'restart', 'kj-controller'])

    threading.Thread(target=do_restart, daemon=True).start()
    return jsonify({"success": True, "message": "Restarting KJ Controller..."})


@routes_bp.route('/system/update', methods=['POST'])
def system_update():
    """Pulls latest code from GitHub and restarts the service."""
    cfg = current_app.kj_config
    log_message("System: update requested from web UI.", cfg)

    repo_dir = os.path.dirname(APP_DIR)  # kjbox/ (parent of kj-controller/)

    # Run git pull synchronously so we can report the result
    result = subprocess.run(
        ['git', 'pull', 'origin', 'main'],
        cwd=repo_dir, capture_output=True, text=True, timeout=30,
    )

    if result.returncode != 0:
        log_message(f"System: git pull failed: {result.stderr}", cfg)
        return jsonify({"error": f"git pull failed: {result.stderr.strip()}"}), 500

    pull_output = result.stdout.strip()
    log_message(f"System: git pull result: {pull_output}", cfg)

    def do_restart():
        time.sleep(1)
        subprocess.run(['sudo', 'systemctl', 'restart', 'kj-controller'])

    threading.Thread(target=do_restart, daemon=True).start()
    return jsonify({
        "success": True,
        "message": pull_output,
        "restarting": True,
    })


@routes_bp.route('/system/autodeploy', methods=['GET'])
def autodeploy_status():
    """Returns whether kj-autodeploy service is active."""
    result = subprocess.run(
        ['systemctl', 'is-active', 'kj-autodeploy'],
        capture_output=True, text=True,
    )
    active = result.stdout.strip() == 'active'
    return jsonify({"active": active})


@routes_bp.route('/system/autodeploy', methods=['POST'])
def autodeploy_toggle():
    """Starts/stops and enables/disables the kj-autodeploy service."""
    cfg = current_app.kj_config
    data = request.get_json() or {}
    enable = data.get('active', False)
    log_message(f"System: autodeploy {'enable' if enable else 'disable'} requested from web UI.", cfg)
    if enable:
        subprocess.run(['sudo', 'systemctl', 'enable', '--now', 'kj-autodeploy'])
    else:
        subprocess.run(['sudo', 'systemctl', 'disable', '--now', 'kj-autodeploy'])
    # Verify actual state
    result = subprocess.run(
        ['systemctl', 'is-active', 'kj-autodeploy'],
        capture_output=True, text=True,
    )
    active = result.stdout.strip() == 'active'
    return jsonify({"active": active})


# --- Sleep Mode ---

@routes_bp.route('/system/sleep-mode', methods=['GET'])
def sleep_mode_status():
    """Returns current sleep mode status."""
    sleep_mgr = current_app.sleep_manager
    return jsonify(sleep_mgr.get_status())


@routes_bp.route('/system/sleep-mode', methods=['POST'])
def sleep_mode_toggle():
    """Enter or exit sleep mode."""
    cfg = current_app.kj_config
    sleep_mgr = current_app.sleep_manager
    data = request.get_json() or {}
    active = data.get('active', False)

    sing_store = getattr(current_app, 'sing_store', None)
    if active:
        # Close public requests *before* the device goes quiet so no one
        # submits into a dead queue. We do NOT re-enable on exit — the KJ
        # must flip it back manually to prevent a surprise re-opening.
        if sing_store is not None:
            try:
                sing_store.set_enabled(False)
            except Exception:
                pass
        result = sleep_mgr.enter_sleep(cfg, vlc=current_app.vlc)
    else:
        result = sleep_mgr.exit_sleep(cfg, vlc=current_app.vlc)

    return jsonify(result)


def _ssd_power_cycler():
    monitor = getattr(current_app, 'external_media_monitor', None)
    return getattr(monitor, 'power_cycler', None) if monitor else None


def _ssd_power_status():
    """Library SSD power-cycle state for the KJ UI, or None if this box has no
    power-switching hub set up."""
    cycler = _ssd_power_cycler()
    if cycler is None or not cycler.available:
        return None
    st = cycler.status()
    return {
        'state': st['state'],
        'manual': st['manual'],
        'last_finished': st['last_finished'],
        'last_ok': st['last_ok'],
        'last_result': st['last_result'],
    }


@routes_bp.route('/system/ssd-restart', methods=['POST'])
def system_ssd_restart():
    """KJ's "Restart SSD": power-cycle the library SSD through its USB hub
    port and remount it (about 30 s). For a hung drive the automatic recovery
    didn't fix."""
    sleep_mgr = getattr(current_app, 'sleep_manager', None)
    if sleep_mgr and sleep_mgr.ssd_away_on_purpose():
        # Includes entering/exiting, while the sleep scripts switch it off/on.
        return jsonify({"started": False, "error": "sleep_mode"}), 409
    cycler = _ssd_power_cycler()
    if cycler is None:
        return jsonify({"started": False, "error": "unavailable"}), 409
    started, reason = cycler.manual_start()
    if not started:
        return jsonify({"started": False, "error": reason}), 409
    return jsonify({"started": True, "ssd_power": _ssd_power_status()})


@routes_bp.route('/system/reboot', methods=['POST'])
def system_reboot():
    """Reboots the entire system."""
    cfg = current_app.kj_config
    log_message("System: reboot requested from web UI.", cfg)

    def do_reboot():
        time.sleep(1)
        subprocess.run(['sudo', 'reboot'])

    threading.Thread(target=do_reboot, daemon=True).start()
    return jsonify({"success": True, "message": "Rebooting system..."})


@routes_bp.route('/system/shutdown', methods=['POST'])
def system_shutdown():
    """Shuts down the entire system."""
    cfg = current_app.kj_config
    log_message("System: shutdown requested from web UI.", cfg)

    def do_shutdown():
        time.sleep(1)
        subprocess.run(['sudo', 'shutdown', '-h', 'now'])

    threading.Thread(target=do_shutdown, daemon=True).start()
    return jsonify({"success": True, "message": "Shutting down system..."})


# --- System Stats ---

# The mini PC lives in a room that can get very hot (AC off for days, ambient
# outdoor 100F+). This helper exposes the motherboard ACPI "ambient" zone (a
# room-temperature proxy) that the CPU sensor alone can't tell us about.
#
# The 4TB USB SSD's temperature was also polled here (v0.94.0, via smartctl's
# `sntasmedia` NVMe passthrough) but that was removed in v0.95.0: the
# passthrough admin commands hung the SanDisk's internal ASMedia bridge
# firmware mid-show (drive dropped to "medium not present" / 0 capacity and
# needed a physical replug — see docs/TROUBLESHOOTING.md). Do not reintroduce
# smartctl polling against that drive.

def _read_ambient_temp_c():
    """ACPI motherboard/ambient thermal zone in Celsius, or None.

    psutil exposes acpitz as several sensors; on this board one is a -273C
    invalid sentinel and the other tracks room/board temperature. Return the
    lowest physically-plausible reading (the CPU-independent ambient one).
    """
    try:
        import psutil
        temps = psutil.sensors_temperatures()
    except Exception:
        return None
    candidates = []
    for entry in temps.get('acpitz', []) or []:
        cur = getattr(entry, 'current', None)
        if cur is not None and -40 < cur < 150:
            candidates.append(cur)
    if not candidates:
        return None
    return round(min(candidates), 1)


@routes_bp.route('/system/stats', methods=['GET'])
def system_stats():
    """Returns CPU, memory, disk usage and temperatures for the stats widget."""
    try:
        import psutil
        cpu = psutil.cpu_percent(interval=0)
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage('/')
        payload = {
            "cpu_percent": cpu,
            "mem_percent": mem.percent,
            "mem_used_gb": round(mem.used / (1024**3), 1),
            "mem_total_gb": round(mem.total / (1024**3), 1),
            "disk_percent": disk.percent,
            "disk_used_gb": round(disk.used / (1024**3), 1),
            "disk_total_gb": round(disk.total / (1024**3), 1),
        }
        # Temperature (best-effort — never let a missing sensor break stats).
        ambient = _read_ambient_temp_c()
        if ambient is not None:
            payload["ambient_temp_c"] = ambient
        # Catalog-mirror freshness (best-effort) so the KJ can see at a glance
        # whether searches are served locally or via the Cloud Function.
        mirror = getattr(current_app, "catalog_mirror", None)
        if mirror is not None:
            try:
                payload["catalog_mirror"] = mirror.stats()
            except Exception:
                pass
        return jsonify(payload)
    except ImportError:
        return jsonify({"error": "psutil not installed"}), 501
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# --- Performance monitor ---

_PERF_CONTROLS = ('overlay', 'compositor', 'gpu-clock')


@routes_bp.route('/perf/stream', methods=['GET'])
def perf_stream():
    """Return the perf ring buffer (latest sample + ~5 min history).

    Polled ~1 Hz by the Performance panel, and only while it is open.
    """
    sampler = getattr(current_app, 'perf_sampler', None)
    if sampler is None:
        return jsonify({"error": "perf monitor unavailable"}), 501
    return jsonify(sampler.snapshot())


@routes_bp.route('/perf/toggle/<control>', methods=['POST'])
def perf_toggle(control):
    """A/B control: start/stop overlay, toggle compositor, pin/unpin GPU clock."""
    if control not in _PERF_CONTROLS:
        return jsonify({"error": f"unknown control: {control}"}), 400
    sampler = getattr(current_app, 'perf_sampler', None)
    if sampler is None:
        return jsonify({"error": "perf monitor unavailable"}), 501
    raw_on = (request.get_json(silent=True) or {}).get('on', True)
    # Accept a real JSON bool; tolerate string/number payloads from curl without
    # treating the string "false"/"0" as truthy.
    on = raw_on if isinstance(raw_on, bool) else str(raw_on).strip().lower() not in ('false', '0', '', 'none')
    ok, state, msg = sampler.toggle(control, on)
    return jsonify({"success": ok, "on": state, "message": msg}), (200 if ok else 500)


def _perf_recorder_or_501():
    sampler = getattr(current_app, 'perf_sampler', None)
    if sampler is None:
        return None, (jsonify({"error": "perf monitor unavailable"}), 501)
    return sampler.recorder, None


@routes_bp.route('/perf/record/start', methods=['POST'])
def perf_record_start():
    """Begin a labeled recording session (each 1 Hz sample appended to disk)."""
    rec, err = _perf_recorder_or_501()
    if err:
        return err
    label = (request.get_json(silent=True) or {}).get('label', 'session')
    return jsonify(rec.start(label))


@routes_bp.route('/perf/record/stop', methods=['POST'])
def perf_record_stop():
    """Stop the active recording session."""
    rec, err = _perf_recorder_or_501()
    if err:
        return err
    return jsonify(rec.stop())


@routes_bp.route('/perf/record/list', methods=['GET'])
def perf_record_list():
    """Current recording status + the list of saved sessions."""
    rec, err = _perf_recorder_or_501()
    if err:
        return err
    return jsonify({"status": rec.status(), "recordings": rec.list()})


@routes_bp.route('/perf/record/<session_id>/summary', methods=['GET'])
def perf_record_summary(session_id):
    """Aggregate stats over a saved session (fps vs target, real vs benign drops…)."""
    rec, err = _perf_recorder_or_501()
    if err:
        return err
    summ = rec.summary(session_id)
    if summ is None:
        return jsonify({"error": "not found"}), 404
    return jsonify(summ)


@routes_bp.route('/perf/record/<session_id>/download', methods=['GET'])
def perf_record_download(session_id):
    """Download a session as newline-delimited JSON."""
    rec, err = _perf_recorder_or_501()
    if err:
        return err
    path = rec.path_for(session_id)
    if not path:
        return jsonify({"error": "not found"}), 404
    try:
        with open(path) as f:
            data = f.read()
    except OSError:
        return jsonify({"error": "read failed"}), 500
    from flask import Response
    return Response(data, mimetype='application/x-ndjson',
                    headers={'Content-Disposition': f'attachment; filename="{session_id}.jsonl"'})


# --- Rotation ---


def _add_songs_sung(entries, rotation):
    """Add songs_sung field to each entry.

    For multi-singer entries (singers_json not null), uses the minimum count
    across all singers in the group.
    For legacy entries, matches on the singer display string.
    """
    import json as _json
    counts = rotation.store.get_songs_sung_counts()
    for entry in entries:
        singers_json = entry.get("singers_json")
        if singers_json:
            try:
                names = _json.loads(singers_json)
            except (ValueError, TypeError):
                names = None
            if isinstance(names, list) and names:
                individual_counts = [counts.get(n.strip().lower(), 0) for n in names]
                entry["songs_sung"] = min(individual_counts)
                continue
        entry["songs_sung"] = counts.get(entry["singer"].lower(), 0)


def _add_wait_pills(entries, rotation):
    """Add the two fields the rotation UI renders as the singer "happiness"
    pills (alongside ``songs_sung``, added separately):

    - ``last_sang_minutes``: whole minutes since the singer most recently
      finished a song tonight, or ``None`` if they have not sung yet. Kept for
      tooltip wording ("last sang X ago").
    - ``wait_minutes``: how long the singer has been waiting for their next
      turn — minutes since they last sang, or, for a singer who has NOT sung,
      minutes since their first song was entered into the rotation. ``None``
      only when no timestamp exists at all (rendered as ∞ / red). Drives the
      wait pill's value and colour.

    For multi-singer entries we surface the LONGEST wait across the group (max
    minutes) so both figures track the most under-served member — consistent
    with ``songs_sung`` showing the least-sung member's count.
    """
    import json as _json
    last_sang = rotation.store.get_last_sang_times()
    first_entered = rotation.store.get_first_entered_times()
    for entry in entries:
        singers_json = entry.get("singers_json")
        names = None
        if singers_json:
            try:
                parsed = _json.loads(singers_json)
            except (ValueError, TypeError):
                parsed = None
            if isinstance(parsed, list) and parsed:
                names = parsed
        if names is None:
            names = [entry["singer"]]
        keys = [n.strip().lower() for n in names]
        sang = [last_sang[k] for k in keys if k in last_sang]
        entry["last_sang_minutes"] = max(sang) if sang else None
        # Per singer: minutes since they last sang, else since they first
        # entered. Group wait = the longest (most under-served member).
        waits = []
        for k in keys:
            if k in last_sang:
                waits.append(last_sang[k])
            elif k in first_entered:
                waits.append(first_entered[k])
        entry["wait_minutes"] = max(waits) if waits else None
        # Minutes since the longest-present member first put a song in tonight —
        # Auto Order judges songs sung against time here (arrival-relative fairness).
        here = [first_entered[k] for k in keys if k in first_entered]
        entry["here_minutes"] = max(here) if here else None


def _add_last_sang_to_singer_stats(singer_stats, rotation):
    """Add last_sang_minutes field to each singer stat entry.

    Mirrors the last_sang half of _add_wait_pills() for rotation entries but
    operates on the consolidated per-singer dicts returned by get_singer_stats().
    """
    times = rotation.store.get_last_sang_times()
    for singer in singer_stats:
        key = singer["name"].strip().lower()
        mins = times.get(key)
        singer["last_sang_minutes"] = mins


def _add_singer_session_info(singer_stats, app=None):
    """Attach ``session`` provenance to each singer stat dict.

    Answers "how did this singer come to exist?" so the KJ can tell a real
    singer-UI device session apart from a duet-partner label or a KJ-hand-added
    entry — and pick the right keeper when merging. Best-effort: any failure
    leaves ``session`` absent rather than breaking the rotation poll.

    Classification per singer (matching their rotation-entry ids to linked
    ``sing_requests``, night-scoped):
      - ``singer_ui``    — owns >=1 linked request whose ``singer_name`` is theirs
                           -> ``has_device`` True; carries device/phone details.
      - ``duet_partner`` — only appears in another request's ``additional_singers``.
      - ``kj_added``     — has entries but no linked request (KJ typed them in).
    """
    from ua_parse import parse_user_agent

    app = app or current_app._get_current_object()
    sing_store = getattr(app, "sing_store", None)
    if sing_store is None:
        return
    try:
        night_started = sing_store.get_night_started_at()
        all_ids = []
        for s in singer_stats:
            for e in (s.get("entries") or []):
                if e.get("id") is not None:
                    all_ids.append(e["id"])
        reqs = sing_store.get_requests_for_entries(all_ids, night_started)
    except Exception:
        return

    # entry_id -> linked requests (query already returns newest id first).
    by_entry = {}
    for r in reqs:
        by_entry.setdefault(r["linked_entry_id"], []).append(r)

    for singer in singer_stats:
        try:
            name_lower = singer["name"].strip().lower()
            own = []
            is_duet_partner = False
            for e in (singer.get("entries") or []):
                for r in by_entry.get(e.get("id"), []):
                    if (r.get("singer_name") or "").strip().lower() == name_lower:
                        own.append(r)
                    else:
                        for p in (r.get("additional_singers") or []):
                            if isinstance(p, dict) and (p.get("name") or "").strip().lower() == name_lower:
                                is_duet_partner = True

            if own:
                own.sort(key=lambda r: r.get("id") or 0, reverse=True)
                newest = own[0]
                # Prefer the newest non-empty phone (singers sometimes drop the
                # number on later submits after giving it the first time).
                phone = ""
                for r in own:
                    if (r.get("phone") or "").strip():
                        phone = r["phone"].strip()
                        break
                singer["session"] = {
                    "origin": "singer_ui",
                    "has_device": True,
                    "phone": phone,
                    "device": parse_user_agent(newest.get("user_agent")),
                    "request_count": len(own),
                    "first_request_at": min(r.get("created_at") or "" for r in own) or None,
                    "sources": sorted({r.get("source_type") for r in own if r.get("source_type")}),
                }
            else:
                singer["session"] = {
                    "origin": "duet_partner" if is_duet_partner else "kj_added",
                    "has_device": False,
                    "phone": "",
                    "device": parse_user_agent(""),
                    "request_count": 0,
                    "first_request_at": None,
                    "sources": [],
                }
        except Exception:
            continue


def _kj_consent_value(rec):
    """A ``get_photo_consents`` record as the KJ UI shows it: "private" (film
    them, don't post) is its own answer there, not just a "no"."""
    if not rec:
        return None
    return "private" if rec.get("private") else rec["consent"]


def _add_singer_photo_consent(singer_stats, app=None):
    """Attach tonight's ``photo_consent`` ("yes"|"no"|"private"|None) to each singer stat.

    Lets the Singers panel show and change it for singers with nothing left in
    the queue, who have no rotation row to carry the marker. Best-effort.
    """
    app = app or current_app._get_current_object()
    store = getattr(app, "sing_store", None)
    if store is None:
        return
    try:
        consents = store.get_photo_consents()
    except Exception:
        return
    for s in singer_stats:
        rec = consents.get(store.photo_consent_key(s.get("name")))
        s["photo_consent"] = _kj_consent_value(rec)


def _decorated_singer_stats(rotation, app=None):
    """Singer stats with everything the KJ's Singers panel draws on each row."""
    singer_stats = rotation.get_singer_stats()
    _add_last_sang_to_singer_stats(singer_stats, rotation)
    _add_singer_session_info(singer_stats, app)
    _add_singer_photo_consent(singer_stats, app)
    return singer_stats


def _singer_action_response(rotation):
    """Build standard response for singer action routes."""
    entries = rotation.get_rotation()
    _decorate_rotation_entries(entries, rotation)
    singer_stats = _decorated_singer_stats(rotation)
    return jsonify({"success": True, "entries": entries, "singer_stats": singer_stats})


def _parse_singer_fields(data):
    """Parse singer/singers/song_artist fields from a request body.

    Accepts either ``singer`` (legacy single string) or ``singers`` (list of
    strings). When ``singers`` is provided, a display ``singer`` string is
    derived as ``" & ".join(...)`` unless one was already supplied.

    Returns ``(singer, singers, song_artist, err)`` where ``err`` is ``None``
    on success or a ``(flask Response, status_code)`` tuple on validation
    failure. On success, ``singer`` is non-empty and ``singers`` is either
    ``None`` or a list of trimmed non-empty strings.
    """
    singers = data.get('singers')
    singer_raw = data.get('singer', '')
    singer = singer_raw.strip() if isinstance(singer_raw, str) else ''
    song_artist = data.get('song_artist', '').strip()

    if singers is not None:
        if not isinstance(singers, list) or not all(isinstance(s, str) for s in singers):
            return None, None, None, (jsonify({"error": "singers must be a list of strings"}), 400)
        singers = [s.strip() for s in singers if s.strip()] or None
        if singers and not singer:
            singer = " & ".join(singers)

    if not singer:
        return None, None, None, (jsonify({"error": "singer or singers is required"}), 400)

    return singer, singers, song_artist, None


def _resolve_or_create_rotation_entry_id(data, rotation, song_artist_fallback=None):
    """Return ``(entry_id, err)`` for routes that act on an existing entry or
    create a new one.

    If ``data['id']`` is provided, validates it as an int and returns it.
    Otherwise creates a new rotation entry using singer/singers/song_artist
    fields, with ``song_artist_fallback`` used when no ``song_artist`` was
    supplied. On validation failure, ``err`` is a ``(Response, status)`` tuple
    suitable for returning directly from a Flask route.
    """
    if data.get('id') is not None:
        try:
            return int(data['id']), None
        except (TypeError, ValueError):
            return None, (jsonify({"error": "id must be an integer"}), 400)

    if not data.get('singers') and not (isinstance(data.get('singer'), str) and data['singer'].strip()):
        return None, (jsonify({"error": "id or singer is required"}), 400)

    singer, singers, song_artist, err = _parse_singer_fields(data)
    if err:
        return None, err

    if not song_artist and song_artist_fallback:
        song_artist = song_artist_fallback

    entry = rotation.add_entry(singer, song_artist, singers=singers)
    return entry["id"], None


def _add_sms_status(entries, app=None):
    """Attach an ``sms`` block to each rotation entry.

    Shape per entry:
        sms = {
            "configured": bool,       # SMS feature is globally configured at all
            "available": bool,        # SMS is globally configured AND row has a phone
            "last_sent_at": str|null, # timestamp of most recent send
            "last_status": str|null,  # "sent"/"failed" at send time, then the
                                      # Telnyx DLR overwrites with "delivered"/
                                      # "delivery_failed" once the receipt lands
            "last_error": str|null,   # failure reason from the last send/DLR
        }

    The frontend shows the SMS button on every row when ``configured`` is
    true (greyed-out/disabled when ``available`` is false, so rotation rows
    stay the same width) and hides it entirely when ``configured`` is false.

    "Available" requires BOTH (a) Telnyx env vars set so /sms/send won't
    503, AND (b) linked_entry_id resolving to a sing_request with a
    non-empty phone. KJ-added rows have no link and thus no SMS button.
    The bulk lookup is one tiny SQL query so this is cheap even for long
    rotations.
    """
    app = app or current_app._get_current_object()
    sing_store = getattr(app, "sing_store", None)
    sms_store = getattr(app, "sms_store", None)
    sms_cfg = getattr(app, "sms_config", None) or {}
    sms_enabled = bool(sms_cfg.get("api_key") and sms_cfg.get("from_number"))

    if sing_store is None or sms_store is None or not sms_enabled:
        # Feature disabled: every row reports unavailable so the frontend
        # hides the button entirely (rather than offering a button that
        # would 503 on click).
        for e in entries:
            e["sms"] = {"configured": False, "available": False, "last_sent_at": None, "last_status": None}
        return

    entry_ids = [e["id"] for e in entries if e.get("id") is not None]
    if not entry_ids:
        return

    # Map rotation_entry_id → newest sing_request's phone for that entry.
    #
    # Multiple sing_requests can link to one rotation_entry_id (duplicate
    # approval, cross-event ID reuse after restore_from_sheet, etc.). The
    # SEND path (_resolve_sms_target) deterministically picks the NEWEST
    # via ORDER BY id DESC LIMIT 1; we mirror that here so the button's
    # visibility matches what /sms/send would actually do. Without ORDER BY,
    # sqlite returned rows in implementation-defined order and the button
    # flickered between polls on the 2026-05-28 show.
    #
    # Scope to the current night (created_at >= night_started_at): a New
    # Rotation resets rotation_entries' autoincrement, so a recycled entry id
    # would otherwise phantom-match a PRIOR night's request and attach the
    # wrong singer's phone. _resolve_sms_target applies the same guard so the
    # button's visibility matches what /sms/send would actually do.
    # Fails CLOSED if night_started is unset (created_at >= NULL → no rows);
    # ensure_night_started() guarantees it's present on boot.
    conn = sing_store._get_conn()
    night_started = sing_store.get_night_started_at()
    placeholders = ",".join("?" * len(entry_ids))
    phone_rows = conn.execute(
        f"""
        SELECT linked_entry_id, phone, id
        FROM sing_requests
        WHERE linked_entry_id IN ({placeholders})
          AND created_at >= ?
        ORDER BY id DESC
        """,
        tuple(list(entry_ids) + [night_started]),
    ).fetchall()
    phone_by_entry = {}
    for row in phone_rows:
        eid = row["linked_entry_id"]
        if eid not in phone_by_entry:  # first occurrence wins → newest
            phone_by_entry[eid] = row["phone"] or ""

    latest_by_entry = sms_store.get_latest_for_entries(entry_ids)

    for entry in entries:
        eid = entry.get("id")
        phone = phone_by_entry.get(eid, "")
        latest = latest_by_entry.get(eid)
        entry["sms"] = {
            "configured": True,
            "available": bool(phone.strip()),
            "last_sent_at": latest["sent_at"] if latest else None,
            "last_status": latest["status"] if latest else None,
            # Surfaced so the row's ✗ marker tooltip can explain WHY a send
            # bounced (e.g. "40010 Not 10DLC registered", opted-out, carrier
            # reject). Only meaningful for failure states; None otherwise.
            "last_error": latest["error"] if latest else None,
        }


def _add_time_estimates(entries):
    """Add estimated_time field to each entry based on cumulative durations."""
    from datetime import datetime, timedelta
    default_duration = 240  # 4 minutes
    now = datetime.now()
    cumulative = 0
    for entry in entries:
        if entry.get("status", "").lower() in ("now singing", "singing now"):
            entry["estimated_time"] = "Now"
            continue
        est = now + timedelta(seconds=cumulative)
        entry["estimated_time"] = est.strftime("%I:%M %p").lstrip("0").lower()
        cumulative += entry.get("duration") or default_duration


def _add_media_meta(entries):
    """Attach canonical ``media_meta = {artist, title}`` to linked entries.

    media_library first (covers downloads + touched SSD rows, incl. manual ✎
    edits), external catalog fallback (untouched SSD files). Display-only and
    best-effort — a store/catalog error just leaves the key absent.
    """
    ml = getattr(current_app, 'media_library', None)
    catalog = getattr(current_app, 'catalog', None)
    for e in entries:
        fp = e.get('file_path')
        if not fp:
            continue
        try:
            row = ml.get_by_path(fp) if ml else None
            if not row and catalog is not None:
                row = catalog.get_by_path(fp)
            if row and ((row.get('artist') or '').strip()
                        or (row.get('title') or '').strip()):
                e['media_meta'] = {'artist': row.get('artist') or '',
                                   'title': row.get('title') or ''}
        except Exception:
            continue


def _add_photo_consent(entries, app=None):
    """Attach ``photo_consent = {singer_name: "yes"|"no"|"private"|None}`` to each entry.

    One map entry per singer on the row (duet rows list every partner) so the
    KJ UI can put a 📷 / struck-through 📷 marker beside each name. Tonight-
    scoped choices from the singer UI or the KJ. ``None`` (never answered) is
    shown to the KJ as NO consent. Best-effort: a store error leaves Nones.
    """
    app = app or current_app._get_current_object()
    store = getattr(app, "sing_store", None)
    consents = {}
    if store is not None:
        try:
            consents = store.get_photo_consents()
        except Exception:
            consents = {}
    overrides, singer_overrides = {}, {}
    if store is not None:
        try:
            overrides = store.get_song_media_consents()
            singer_overrides = store.get_request_media_consents_by_entry()
        except Exception:
            overrides, singer_overrides = {}, {}
    for e in entries:
        names = None
        if e.get("singers_json"):
            try:
                parsed = json.loads(e["singers_json"])
                if isinstance(parsed, list):
                    names = [n for n in parsed if isinstance(n, str)]
            except (TypeError, ValueError):
                names = None
        if not names:
            names = [e.get("singer") or ""]
        out = {}
        for n in names:
            rec = consents.get(" ".join(n.split()).casefold()) if n else None
            out[n] = _kj_consent_value(rec)
        e["photo_consent"] = out
        # Per-song overrides for THIS performance (KJ's, plus the singer's own
        # "don't post this one"): {name|'*': 'yes'|'no'}; 'no' wins a clash.
        song = dict(overrides.get((e.get("id"), e.get("created_at") or "")) or {})
        for k, v in (singer_overrides.get(e.get("id")) or {}).items():
            song[k] = "no" if "no" in (v, song.get(k)) else v
        e["song_consent"] = {("*" if k == "*" else next(
            (n for n in names if " ".join(n.split()).casefold() == k), k)): v
            for k, v in song.items()}


def _add_quick_versions(entries, rotation):
    """Attach ``quick = {state, lyrics_tier}`` to make-it entries whose gen job
    has a quick (draft) version on the box (see GenPoller). Best-effort."""
    job_ids = [e.get("gen_job_id") for e in entries if e.get("gen_job_id")]
    if not job_ids or rotation is None:
        return
    try:
        quick = rotation.store.get_quick_versions(job_ids)
    except Exception:
        return
    for e in entries:
        rec = quick.get(e.get("gen_job_id"))
        if not rec or rec.get("status") not in ("ready", "chosen", "upgraded") or not rec.get("file_path"):
            continue
        # By what's actually linked (the KJ may link/unlink the draft by hand).
        linked = e.get("file_path")
        if linked and linked == rec["file_path"]:
            state = "chosen"
        elif not linked:
            state = "ready"
        elif rec["status"] in ("chosen", "upgraded"):
            state = "upgraded"
        else:
            continue
        e["quick"] = {"state": state, "lyrics_tier": rec.get("lyrics_tier")}


def _decorate_rotation_entries(entries, rotation):
    """Attach every frontend-facing computed field to rotation entries.

    Single source of truth for the three decorators so that EVERY endpoint
    returning ``entries`` decorates them identically. The frontend sets
    ``rotationData = data.entries`` from any rotation response (not just the
    ``/rotation`` poll) and re-renders, so an endpoint that forgot one of
    these made the corresponding UI element flicker.

    Regression that motivated this helper (2026-06-11): the mutation endpoints
    called ``_add_time_estimates`` + ``_add_songs_sung`` but skipped
    ``_add_sms_status``. After any rotation action (move/edit/status/…) the
    re-render saw entries with no ``sms`` block, so the whole SMS button column
    disappeared until the next 2s ``/rotation`` poll re-added it — making it
    unpredictable which button the KJ would click.
    """
    _add_time_estimates(entries)
    _add_songs_sung(entries, rotation)
    _add_wait_pills(entries, rotation)
    _add_sms_status(entries)
    _add_media_meta(entries)
    _add_photo_consent(entries)
    _add_quick_versions(entries, rotation)


@routes_bp.route('/rotation', methods=['GET'])
def get_rotation():
    """Returns the current singer rotation queue (non-done entries)."""
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    try:
        entries = rotation.get_rotation()
        _decorate_rotation_entries(entries, rotation)
        singer_stats = _decorated_singer_stats(rotation)
        payload = {
            "entries": entries,
            "singer_stats": singer_stats,
            "rev": rotation.store.get_rev(),
            "history": rotation.history_status(),
        }
        # Opt-in (KJ "Done" toggle): tonight's completed entries, in rotation
        # order, kept separate so `entries` stays the live queue everywhere.
        if request.args.get('include_done') in ('1', 'true'):
            done_entries = rotation.store.get_completed_entries()
            _add_media_meta(done_entries)
            payload["done_entries"] = done_entries
        return jsonify(payload)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/status', methods=['POST'])
def update_rotation_status():
    """Update a rotation entry's status."""
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)

    # Batch path: apply several status changes as one undoable action (e.g. the
    # Play button sets current → Now Singing and next → Up Next in one step).
    if isinstance(data.get('updates'), list):
        try:
            pairs = []
            for u in data['updates']:
                pairs.append((int(u['id']), u.get('status', '')))
        except (TypeError, ValueError, KeyError):
            return jsonify({"error": "each update needs an integer id and status"}), 400
        try:
            rotation.update_statuses(pairs)
            entries = rotation.get_rotation()
            _decorate_rotation_entries(entries, rotation)
            return jsonify({"success": True, "entries": entries})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    raw_id = data.get('id')
    status = data.get('status', '')
    if raw_id is None:
        return jsonify({"error": "id is required"}), 400
    try:
        entry_id = int(raw_id)
    except (TypeError, ValueError):
        return jsonify({"error": "id must be an integer"}), 400
    if entry_id < 1:
        return jsonify({"error": "id must be >= 1"}), 400

    try:
        if status.lower() in ('now singing', 'singing now', 'singing'):
            rotation.mark_singing(entry_id)
        elif status.lower() in ('up next', 'next'):
            rotation.mark_up_next(entry_id)
        else:
            rotation.update_status(entry_id, status)
        entries = rotation.get_rotation()
        _decorate_rotation_entries(entries, rotation)
        return jsonify({"success": True, "entries": entries})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/edit', methods=['POST'])
def edit_rotation_entry():
    """Edit a rotation entry's singer name and/or song."""
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    raw_id = data.get('id')
    if raw_id is None:
        return jsonify({"error": "id is required"}), 400
    try:
        entry_id = int(raw_id)
    except (TypeError, ValueError):
        return jsonify({"error": "id must be an integer"}), 400
    if entry_id < 1:
        return jsonify({"error": "id must be >= 1"}), 400

    singer = data.get('singer')
    song_artist = data.get('song_artist')
    singers = data.get('singers')
    if singer is not None:
        singer = singer.strip()
    if song_artist is not None:
        song_artist = song_artist.strip()
    if singers is not None:
        if not isinstance(singers, list) or not all(isinstance(s, str) for s in singers):
            return jsonify({"error": "singers must be a list of strings"}), 400

    try:
        rotation.update_entry(entry_id, singer=singer, song_artist=song_artist, singers=singers)
        entries = rotation.get_rotation()
        _decorate_rotation_entries(entries, rotation)
        return jsonify({"success": True, "entries": entries})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/delete', methods=['POST'])
def delete_rotation_entry():
    """Delete a rotation entry entirely."""
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    raw_id = data.get('id')
    if raw_id is None:
        return jsonify({"error": "id is required"}), 400
    try:
        entry_id = int(raw_id)
    except (TypeError, ValueError):
        return jsonify({"error": "id must be an integer"}), 400
    if entry_id < 1:
        return jsonify({"error": "id must be >= 1"}), 400

    try:
        rotation.delete_entry(entry_id)
        entries = rotation.get_rotation()
        _decorate_rotation_entries(entries, rotation)
        return jsonify({"success": True, "entries": entries})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/add', methods=['POST'])
def add_rotation_entry():
    """Add a new singer to the rotation."""
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    singer, singers, song_artist, err = _parse_singer_fields(data)
    if err:
        return err
    notes = data.get('notes', '').strip()
    file_path = data.get('file_path', '').strip() or None
    url_fallback = data.get('url_fallback', '').strip() or None

    try:
        entry = rotation.add_entry(singer, song_artist, notes, file_path=file_path, singers=singers)
        if url_fallback:
            rotation.set_url_fallback(entry["id"], url_fallback)
            entry = rotation.store.get_entry(entry["id"])
        # Auto-reorder if enabled (best-effort; never fail the add).
        maybe_auto_reorder(current_app._get_current_object())
        entries = rotation.get_rotation()
        _decorate_rotation_entries(entries, rotation)
        return jsonify({"success": True, "entry": entry, "entries": entries})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/singers/known', methods=['GET'])
def known_rotation_singers():
    """Tonight's singers for the KJ add/edit singer picker.

    Picking a listed singer (rather than retyping the name) keeps the exact
    spelling, which is what links a KJ-added song to the singer's phone — My
    songs matches entries to a phone by the names it has submitted under.
    ``on_phone`` marks singers with such a phone (they can self-serve).
    """
    from sing import _fold_name, _known_singer_names

    app = current_app._get_current_object()
    names = _known_singer_names(app)
    on_phone = set()
    store = getattr(app, 'sing_store', None)
    if store is not None:
        try:
            on_phone = {
                _fold_name(n) for n in
                store.singer_names_with_devices(store.get_night_started_at())
            }
        except Exception:
            current_app.logger.exception("known singers: device lookup failed")
    return jsonify({"singers": [
        {"name": n, "on_phone": _fold_name(n) in on_phone} for n in names
    ]})


@routes_bp.route('/rotation/move', methods=['POST'])
def move_rotation_entry():
    """Move a rotation entry to a new position."""
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    raw_id = data.get('id')
    raw_pos = data.get('new_position')
    if raw_id is None or raw_pos is None:
        return jsonify({"error": "id and new_position are required"}), 400
    try:
        entry_id = int(raw_id)
        new_position = int(raw_pos)
    except (TypeError, ValueError):
        return jsonify({"error": "id and new_position must be integers"}), 400
    if entry_id < 1 or new_position < 1:
        return jsonify({"error": "id and new_position must be >= 1"}), 400

    try:
        rotation.move_entry(entry_id, new_position)
        entries = rotation.get_rotation()
        _decorate_rotation_entries(entries, rotation)
        return jsonify({"success": True, "entries": entries})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def run_auto_order(app, label="Auto Order", checkpoint=True):
    """Re-run the visible rotation through Auto Order and apply it.

    Pure algorithm in ``auto_order.py``; this glue decorates the current queue
    (so it carries songs_sung / wait_minutes / duration), builds the entry views,
    computes the new order, and applies it as one undoable step. Returns the
    ``AutoOrderResult`` (or ``None`` if rotation isn't configured). Applying is a
    no-op — and skipped — when the queue is already in order.

    ``checkpoint=False`` re-weaves without its own undo checkpoint — used by the
    priority-bump path, which checkpoints the pre-bump state itself so the bias set
    + re-weave collapse into a single Undo.

    Shared by the on-demand ``/rotation/auto-order`` button and the automatic
    on-new-entry trigger. Best-effort for the auto path: the caller wraps it so a
    reorder failure never blocks the underlying add/approve.
    """
    from auto_order import build_entry_views, compute_auto_order

    rotation = getattr(app, 'rotation', None)
    if rotation is None:
        return None
    entries = rotation.get_rotation()
    _decorate_rotation_entries(entries, rotation)
    views = build_entry_views(entries)
    result = compute_auto_order(views, recent_first=_auto_order_history(rotation))
    rotation.reorder_by_ids(result.ordered_ids, label=label, checkpoint=checkpoint)
    return result


def _auto_order_history(rotation):
    """First-song flags for the songs performed just before the queue, so Auto
    Order's newcomer weave counts across the queue boundary. Best-effort: any
    failure just means no history (the weave still works within the queue)."""
    from auto_order import AutoOrderConfig
    try:
        n = max(0, AutoOrderConfig().newcomer_window - 1)
        return tuple(rotation.store.get_recent_first_song_flags(n))
    except Exception:
        logging.getLogger(__name__).exception("auto-order history lookup failed")
        return ()


def maybe_auto_reorder(app):
    """If the KJ has enabled auto-reorder, re-run Auto Order after a new entry.

    Best-effort: never let a reordering error break the request approval / add
    that triggered it. Called from the new-entry paths (sing-request approval and
    the KJ manual add route).
    """
    store = getattr(app, 'sing_store', None)
    if store is None:
        return
    try:
        if not store.is_auto_reorder():
            return
        run_auto_order(app, label="Auto Order (new entry)")
    except Exception:
        app.logger.exception("auto-reorder after new entry failed")


def _auto_order_response(app, checkpoint=True):
    """Re-run Auto Order and build the standard rotation response payload.

    Shared by the on-demand Auto Order button and the bump-priority endpoints,
    which all want the same thing: re-weave the visible queue (one undoable step)
    and return the freshly decorated entries + singer stats + rev + history so the
    UI re-renders identically. Returns a JSON-ready dict.

    ``checkpoint=False`` re-weaves without adding its own undo entry — the priority
    endpoints already checkpointed the pre-bump state, so the bias set + re-weave
    are a single Undo.
    """
    result = run_auto_order(app, checkpoint=checkpoint)
    rotation = app.rotation
    entries = rotation.get_rotation()
    _decorate_rotation_entries(entries, rotation)
    singer_stats = _decorated_singer_stats(rotation, app)
    return {
        "success": True,
        "changed": bool(result and result.changed),
        "entries": entries,
        "singer_stats": singer_stats,
        "rev": rotation.store.get_rev(),
        "history": rotation.history_status(),
    }


@routes_bp.route('/rotation/auto-order/explain', methods=['GET'])
def auto_order_explain():
    """Data for the KJ "How Auto Order works" modal (System section).

    Read-only: curated example rotations run live through the real algorithm
    (``auto_order_explain.SCENARIOS``) with per-slot score breakdowns, plus —
    when a rotation is configured — a DRY RUN of Auto Order on the current
    queue so the KJ can see what it would do right now and why. Nothing is
    applied or checkpointed.
    """
    from auto_order import build_entry_views
    from auto_order_explain import build_explainer, explain_entries

    payload = build_explainer()
    payload["live"] = None
    rotation = getattr(current_app, 'rotation', None)
    if rotation is not None:
        try:
            entries = rotation.get_rotation()
            _decorate_rotation_entries(entries, rotation)
            live, _res = explain_entries(build_entry_views(entries),
                                         recent_first=_auto_order_history(rotation))
            payload["live"] = live
        except Exception:
            current_app.logger.exception("auto-order explain: live dry run failed")
    return jsonify(payload)


@routes_bp.route('/rotation/auto-order', methods=['POST'])
def auto_order_rotation():
    """On-demand Auto Order: reorder the visible queue for fairness + spacing.

    Triggered by the rotation-header "Auto Order" button. Applies immediately
    (one undoable step) and returns the decorated entries so the UI re-renders.
    """
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    try:
        return jsonify(_auto_order_response(current_app._get_current_object()))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/archive', methods=['POST'])
def archive_rotation():
    """Archive all rotation entries and clear the rotation.

    Re-enables public requests in case they were paused during the previous
    event. The event token is intentionally NOT regenerated here — KJs print
    a QR for the night and expect it to keep working across archive cycles.
    Use the modal's "Regenerate token" or "Set custom token" controls when a
    fresh code is actually wanted.
    """
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503

    try:
        count = rotation.archive_rotation()
        entries = rotation.get_rotation()
        sing_store = getattr(current_app, 'sing_store', None)
        if sing_store is not None:
            sing_store.set_enabled(True)
        if getattr(current_app, 'night_capture_enabled', False):
            from night_capture_launcher import start_night_capture_async
            cfg = current_app.kj_config
            start_night_capture_async(cfg, log=lambda m: log_message(m, cfg))
        return jsonify({"success": True, "archived": count, "entries": entries})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _playability_gate(file_path):
    """Fast inline playability check (integrity + sampled decode, no render).
    Returns the PlayabilityResult; verdict.overall_ok is False for truncated,
    audio-only, or undecodable files."""
    from playability import PlayabilityChecker
    checker = PlayabilityChecker(config=current_app.kj_config)
    return checker.check(file_path, renderers=(), depth="quick")


# ---------------------------------------------------------------------------
# Tier-2: async render verification
#
# The inline gate (tier-1) hard-blocks on integrity + sampled decode but skips
# the expensive render proof. Tier-2 runs that proof against the *active*
# renderer off the request path after a file is linked, and stamps a
# playability_warning on the entry if the live renderer can't actually render
# it — so the KJ sees a ⚠️ before hitting play. A single worker thread drains
# the queue, so at most one off-screen Xvfb render runs at a time.
# ---------------------------------------------------------------------------

_tier2_queue = queue.Queue()
_tier2_worker_started = False
_tier2_worker_lock = threading.Lock()


def _run_tier2_check(app, entry_id, file_path, checker=None):
    """Render-verify a just-linked file against the active renderer.

    Stamps a playability_warning when the active renderer can't render it,
    clears a stale one when it can. Best-effort — never raises (a tier-2
    failure must not affect the already-successful link)."""
    try:
        from playability import PlayabilityChecker, classify_kind
        if classify_kind(file_path) == "audio":
            return  # nothing to render-verify for pure audio
        renderer = getattr(app.vlc, "render_mode", "vlc")
        chk = checker or PlayabilityChecker(config=app.kj_config)
        res = chk.check(file_path, renderers=(renderer,), depth="deep")
        store = app.rotation.store
        if not res.verdict.get("overall_ok"):
            reasons = "; ".join(res.verdict.get("reasons") or ["not playable"])
            store.set_playability_warning(entry_id, reasons)
            log_message(
                f"Tier-2: entry {entry_id} can't render in {renderer} — {reasons}",
                app.kj_config,
            )
        else:
            store.set_playability_warning(entry_id, None)
    except Exception as e:  # pragma: no cover - defensive, best-effort
        try:
            log_message(f"Tier-2 render check error (entry {entry_id}): {e}",
                        app.kj_config)
        except Exception:
            pass


def _tier2_worker():
    while True:
        app, entry_id, file_path = _tier2_queue.get()
        try:
            _run_tier2_check(app, entry_id, file_path)
        finally:
            _tier2_queue.task_done()


def _enqueue_tier2(app, entry_id, file_path):
    """Queue a background tier-2 render check (skips pure-audio files).

    The app object is threaded through each queue item rather than captured at
    worker-thread start, so warnings always land in the right store even if
    multiple app instances exist. Best-effort: any failure here is swallowed so
    it can never break the link flow that just succeeded."""
    try:
        from playability import classify_kind
        if classify_kind(file_path) == "audio":
            return
        global _tier2_worker_started
        with _tier2_worker_lock:
            if not _tier2_worker_started:
                _tier2_worker_started = True
                threading.Thread(target=_tier2_worker, daemon=True).start()
        _tier2_queue.put((app, entry_id, file_path))
    except Exception:  # pragma: no cover - defensive
        pass


@routes_bp.route('/rotation/link', methods=['POST'])
def link_rotation_file():
    """Link a media file to a rotation entry — or create one and link it.

    Two-mode body: pass ``id`` to link an existing entry, OR
    ``singers``/``song_artist`` to create a new entry and link in one call.
    Mirrors /rotation/download-and-link and /rotation/make so the frontend
    can build a single body shape for any add-with-source flow.
    """
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    file_path = data.get('file_path')
    if not file_path:
        return jsonify({"error": "file_path is required"}), 400
    # Index paths can be NFD while the drive is NFC (or vice versa): link the
    # spelling that exists so the gate, playback and Night Log all agree.
    file_path = existing_unicode_variant(file_path)
    # Linking a copy of a replaced release links the remake instead.
    file_path = release_replacements.resolve(file_path, getattr(current_app, 'kj_config', None))

    entry_id, err = _resolve_or_create_rotation_entry_id(data, rotation)
    if err:
        return err
    if entry_id < 1:
        return jsonify({"error": "id must be >= 1"}), 400

    try:
        gate = _playability_gate(file_path)
        if not gate.verdict.get("overall_ok"):
            reasons = "; ".join(gate.verdict.get("reasons") or ["file is not playable"])
            return jsonify({
                "error": f"Playability check failed — not linked: {reasons}",
                "verdict": gate.verdict,
            }), 422
        rotation.link_file(entry_id, file_path)
        try:
            if library_media.is_library_path(
                    file_path, getattr(current_app, 'kj_config', None)):
                # Materialize the identity row now so canonical display + the
                # note editor work before the first play (design D3.3).
                library_media.run_async(
                    library_media.ensure_library_row_for_app,
                    current_app._get_current_object(), file_path)
        except Exception:
            pass  # best-effort — the link above already succeeded
        # Tier-1 (gate above) confirmed integrity+decode; tier-2 now render-
        # verifies against the active renderer in the background and flags the
        # entry if the live renderer can't actually render it.
        _enqueue_tier2(current_app._get_current_object(), entry_id, file_path)
        entries = rotation.get_rotation()
        _decorate_rotation_entries(entries, rotation)
        entry = next((e for e in entries if e.get('id') == entry_id), None)
        return jsonify({"success": True, "entry": entry, "entries": entries})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/use-quick', methods=['POST'])
def use_quick_version():
    """KJ: link a make-it entry's quick (draft) version so it can be sung now.

    The full NOMAD version still replaces it automatically if it lands before
    the singer is up (RotationManager.complete_gen_job)."""
    rotation = getattr(current_app, 'rotation', None)
    if rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(silent=True) or {}
    entry_id = data.get('id')
    if not isinstance(entry_id, int) or isinstance(entry_id, bool) or entry_id < 1:
        return jsonify({"error": "id must be a positive integer"}), 400
    try:
        entry = rotation.use_quick_version(entry_id, label="Use quick version (KJ)")
    except LookupError as e:
        return jsonify({"error": str(e)}), 409
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
    entries = rotation.get_rotation()
    _decorate_rotation_entries(entries, rotation)
    return jsonify({"success": True, "entry": entry, "entries": entries})


def _quick_lyrics_target(rotation, entry_id):
    """(entry, quick_record) for an entry whose gen quick version is on the box.

    Raises ValueError with a KJ-readable message otherwise."""
    if not isinstance(entry_id, int) or isinstance(entry_id, bool) or entry_id < 1:
        raise ValueError("id must be a positive integer")
    entry = rotation.store.get_entry(entry_id)
    if entry is None:
        raise ValueError(f"Entry {entry_id} not found")
    rec = rotation.store.get_quick_version(entry.get("gen_job_id")) if entry.get("gen_job_id") else None
    path = (rec or {}).get("file_path")
    if not rec or rec.get("status") not in ("ready", "chosen") or not path:
        raise ValueError("This entry has no quick version on the box")
    if not os.path.isfile(path):
        raise ValueError("Quick version file is missing")
    return entry, rec


@routes_bp.route('/rotation/quick-lyrics/search', methods=['GET'])
def quick_lyrics_search():
    """KJ: search LRCLIB for lyrics to put on a quick version gen made without any.

    ``?id=<entry>`` (required) and optional ``q`` (defaults to the entry's artist
    + title with "(Live ...)"-style decorations stripped). Also returns the
    video's duration so the UI can warn when a synced result's timing is from a
    different-length recording."""
    import quick_lyrics
    rotation = getattr(current_app, 'rotation', None)
    if rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    try:
        entry, rec = _quick_lyrics_target(rotation, request.args.get('id', type=int))
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
    artist, title = quick_lyrics.artist_title_from_path(rec["file_path"])
    query = (request.args.get('q') or '').strip()[:200] or quick_lyrics.default_query(artist, title)
    try:
        duration = round(quick_lyrics.probe_duration(rec["file_path"]), 1)
    except Exception:
        duration = None
    try:
        results = quick_lyrics.search_lrclib(query)
        error = None
    except Exception as e:
        logging.getLogger(__name__).warning("LRCLIB search failed for %r: %s", query, e)
        results, error = [], "Couldn't reach the lyrics search (LRCLIB). You can still paste lyrics."
    return jsonify({"query": query, "artist": artist, "title": title,
                    "video_duration": duration, "lyrics_tier": rec.get("lyrics_tier"),
                    "file_path": rec["file_path"], "results": results, "error": error})


@routes_bp.route('/rotation/quick-lyrics', methods=['POST'])
def quick_lyrics_apply():
    """KJ: re-render an entry's quick version with lyrics they found or pasted.

    Body ``{id, lyrics, use_timing}``. Only the video track is re-rendered (the
    audio is copied), and the file is replaced in place. A player that already
    has the old file open keeps playing it — the KJ re-plays to see the lyrics."""
    import quick_lyrics
    rotation = getattr(current_app, 'rotation', None)
    if rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(silent=True) or {}
    try:
        entry, rec = _quick_lyrics_target(rotation, data.get('id'))
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
    try:
        lyrics = quick_lyrics.parse_lyrics(data.get('lyrics') if isinstance(data.get('lyrics'), str) else '')
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    artist, title = quick_lyrics.artist_title_from_path(rec["file_path"])
    try:
        result = quick_lyrics.rerender_quick_video(
            rec["file_path"], lyrics, artist, title,
            use_timing=bool(data.get('use_timing', True)))
    except quick_lyrics.RenderBusy as e:
        return jsonify({"error": str(e)}), 409
    except Exception as e:
        logging.getLogger(__name__).error("Quick lyrics re-render failed for entry %s: %s", entry["id"], e)
        return jsonify({"error": f"Re-render failed: {e}"}), 500
    rotation.store.upsert_quick_version(entry["gen_job_id"], lyrics_tier=result["lyrics_tier"])
    log_message(f"Quick version lyrics added ({result['lyrics_tier']}, {result['line_count']} lines): "
                f"{os.path.basename(rec['file_path'])}", current_app.kj_config)
    try:
        rotation.notify_changed()
    except Exception as e:
        logging.getLogger(__name__).warning("Rotation refresh after quick lyrics failed: %s", e)
    entries = rotation.get_rotation()
    _decorate_rotation_entries(entries, rotation)
    return jsonify({"success": True, **result, "file_path": rec["file_path"],
                    "entry_id": entry["id"], "entries": entries})


@routes_bp.route('/rotation/unlink', methods=['POST'])
def unlink_rotation_file():
    """Remove a file link from a rotation entry."""
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    raw_id = data.get('id')
    if raw_id is None:
        return jsonify({"error": "id is required"}), 400
    try:
        entry_id = int(raw_id)
    except (TypeError, ValueError):
        return jsonify({"error": "id must be an integer"}), 400
    if entry_id < 1:
        return jsonify({"error": "id must be >= 1"}), 400

    try:
        rotation.unlink_file(entry_id)
        entries = rotation.get_rotation()
        _decorate_rotation_entries(entries, rotation)
        entry = next((e for e in entries if e.get('id') == entry_id), None)
        return jsonify({"success": True, "entry": entry, "entries": entries})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# SMS notifications — manual "you're up" texts from the rotation row
# ---------------------------------------------------------------------------

def _resolve_sms_target(entry_id):
    """Look up the rotation entry + its linked sing_request + a normalized phone.

    Returns ``(payload_or_None, err_or_None)`` where err is a ready-to-return
    ``(jsonify, status)`` tuple. payload has keys: entry, sing_request,
    phone_e164, first_name, song, artist.
    """
    import sms as sms_mod

    rotation = current_app.rotation
    sing_store = getattr(current_app, "sing_store", None)
    sms_cfg = getattr(current_app, "sms_config", None) or {}

    if rotation is None or sing_store is None:
        return None, (jsonify({"error": "Rotation not configured"}), 503)
    if not sms_cfg.get("api_key") or not sms_cfg.get("from_number"):
        return None, (jsonify({"error": "SMS not configured"}), 503)

    entry = rotation.store.get_entry(entry_id)
    if entry is None:
        return None, (jsonify({"error": "entry not found"}), 404)

    # Find the most recent sing_request that produced this rotation entry.
    #
    # Scope to the current night (created_at >= night_started_at). A New
    # Rotation resets rotation_entries' autoincrement counter, so without this
    # guard a recycled entry id phantom-matches a PRIOR night's request and we
    # would text the WRONG singer. _add_sms_status applies the same guard.
    # Fails CLOSED if the marker is unset (created_at >= NULL → no rows);
    # ensure_night_started() guarantees it's present on boot.
    conn = sing_store._get_conn()
    night_started = sing_store.get_night_started_at()
    req_row = conn.execute(
        """
        SELECT id, singer_name, phone, song_artist, song_title
        FROM sing_requests
        WHERE linked_entry_id = ? AND created_at >= ?
        ORDER BY id DESC LIMIT 1
        """,
        (entry_id, night_started),
    ).fetchone()
    if req_row is None or not (req_row["phone"] or "").strip():
        return None, (
            jsonify({"error": "no phone on file for this entry"}), 400,
        )

    default_region = sing_store.get_sms_default_region() or "US"
    try:
        phone_e164 = sms_mod.normalize_phone(req_row["phone"], default_region=default_region)
    except sms_mod.PhoneNormalizationError as exc:
        return None, (jsonify({"error": f"invalid phone: {exc}"}), 400)

    # Split "Andrew B." → "Andrew" for the {first_name} variable.
    first_name = (req_row["singer_name"] or "").split()[0] if req_row["singer_name"] else ""

    # Prefer the sing_request's structured song/title. Fall back to the rotation
    # entry if the request didn't carry structured fields. Rotation song_artist is
    # "Artist - Title" (P3 flip).
    song = (req_row["song_title"] or "").strip()
    artist = (req_row["song_artist"] or "").strip()
    if (not song or not artist) and entry.get("song_artist"):
        parts = entry["song_artist"].split(" - ", 1)
        if len(parts) > 1:
            if not artist:
                artist = parts[0].strip()
            if not song:
                song = parts[1].strip()
        elif not song:
            # No separator — treat the whole string as the song title.
            song = parts[0].strip()

    return {
        "entry": entry,
        "sing_request": dict(req_row),
        "phone_e164": phone_e164,
        "first_name": first_name,
        "song": song,
        "artist": artist,
    }, None


@routes_bp.route('/rotation/sms/preview', methods=['POST'])
def sms_preview():
    """Render the current SMS template for a row so the preview panel can
    populate without re-implementing rendering in JS (single source of truth)."""
    import sms as sms_mod

    data = request.get_json(force=True, silent=True) or {}
    raw_id = data.get('entry_id')
    if raw_id is None:
        return jsonify({"error": "entry_id is required"}), 400
    try:
        entry_id = int(raw_id)
    except (TypeError, ValueError):
        return jsonify({"error": "entry_id must be an integer"}), 400

    target, err = _resolve_sms_target(entry_id)
    if err:
        return err

    sing_store = current_app.sing_store
    template = sing_store.get_sms_template() or sms_mod.DEFAULT_TEMPLATE
    body = sms_mod.render_template(
        template,
        {
            "first_name": target["first_name"],
            "song": target["song"],
            "artist": target["artist"],
        },
    )

    return jsonify({
        "phone_e164": target["phone_e164"],
        "first_name": target["first_name"],
        "song": target["song"],
        "artist": target["artist"],
        "body": body,
        "length": len(body),
        "segments": sms_mod.segment_count(body),
    })


@routes_bp.route('/rotation/sms/detail', methods=['POST'])
def sms_detail():
    """Return the last SMS send's full detail for a row so the KJ can open a
    modal with the exact message body + delivery info (status, error, Telnyx id).

    Read-only: keyed on rotation_entry_id, which is globally unique (sqlite
    sequence is never reset — see the cross-night id-reuse fix), so the newest
    log row for an id belongs to this entry and no other. 404 when nothing has
    been sent for the row yet.
    """
    data = request.get_json(force=True, silent=True) or {}
    raw_id = data.get('entry_id')
    if raw_id is None:
        return jsonify({"error": "entry_id is required"}), 400
    try:
        entry_id = int(raw_id)
    except (TypeError, ValueError):
        return jsonify({"error": "entry_id must be an integer"}), 400

    latest = current_app.sms_store.get_latest_for_entry(entry_id)
    if not latest:
        return jsonify({"error": "no SMS has been sent for this row"}), 404

    return jsonify({
        "body": latest.get("body"),
        "phone_e164": latest.get("phone_e164"),
        "sent_at": latest.get("sent_at"),
        "status": latest.get("status"),
        "error": latest.get("error"),
        "telnyx_message_id": latest.get("telnyx_message_id"),
        "kj_user_agent": latest.get("kj_user_agent"),
    })


def _perform_sms_send(entry_id, target, body, user_agent):
    """Send ``body`` to the resolved ``target``, log the attempt, and return a
    ``(response_dict, status_code)`` pair.

    Shared by the manual /rotation/sms/send route and the automatic
    /rotation/sms/auto-send route so both honour opt-outs, log every attempt to
    sms_log, and surface Telnyx failures identically.
    """
    import sms as sms_mod

    sms_cfg = current_app.sms_config
    sms_store = current_app.sms_store

    # Respect opt-outs recorded from inbound STOP webhooks. Telnyx would reject
    # the send carrier-side anyway, but blocking here keeps us honest and gives
    # the KJ a clear reason instead of a cryptic Telnyx error.
    if sms_store.is_opted_out(target["phone_e164"]):
        log_row = sms_store.record_send(
            rotation_entry_id=entry_id,
            sing_request_id=target["sing_request"]["id"],
            phone_e164=target["phone_e164"],
            body=body,
            status="failed",
            telnyx_message_id=None,
            error="recipient opted out (replied STOP)",
            kj_user_agent=user_agent,
        )
        return {
            "success": False,
            "error": "Recipient has opted out (replied STOP); not sent.",
            "sms_log_id": log_row["id"],
        }, 403

    try:
        message_id = sms_mod.send(
            api_key=sms_cfg["api_key"],
            from_number=sms_cfg["from_number"],
            to_e164=target["phone_e164"],
            body=body,
        )
    except sms_mod.TelnyxError as exc:
        log_row = sms_store.record_send(
            rotation_entry_id=entry_id,
            sing_request_id=target["sing_request"]["id"],
            phone_e164=target["phone_e164"],
            body=body,
            status="failed",
            telnyx_message_id=None,
            error=str(exc),
            kj_user_agent=user_agent,
        )
        return {
            "success": False,
            "error": str(exc),
            "sms_log_id": log_row["id"],
        }, 502

    log_row = sms_store.record_send(
        rotation_entry_id=entry_id,
        sing_request_id=target["sing_request"]["id"],
        phone_e164=target["phone_e164"],
        body=body,
        status="sent",
        telnyx_message_id=message_id,
        error=None,
        kj_user_agent=user_agent,
    )
    return {
        "success": True,
        "sms_log_id": log_row["id"],
        "sent_at": log_row["sent_at"],
        "telnyx_message_id": message_id,
    }, 200


@routes_bp.route('/rotation/sms/send', methods=['POST'])
def sms_send():
    """Send the SMS body the KJ approved in the preview panel.

    The body is sent verbatim (no server-side re-templating) so per-singer
    edits in the preview are preserved exactly. Every attempt — success or
    failure — is logged to sms_log for the audit trail.
    """
    import sms as sms_mod

    data = request.get_json(force=True, silent=True) or {}
    raw_id = data.get('entry_id')
    body = (data.get('body') or '').strip()

    if raw_id is None:
        return jsonify({"error": "entry_id is required"}), 400
    try:
        entry_id = int(raw_id)
    except (TypeError, ValueError):
        return jsonify({"error": "entry_id must be an integer"}), 400
    if not body:
        return jsonify({"error": "body is required"}), 400
    if len(body) > sms_mod.MAX_BODY_LEN:
        return jsonify({
            "error": f"body too long ({len(body)} > {sms_mod.MAX_BODY_LEN})"
        }), 400

    target, err = _resolve_sms_target(entry_id)
    if err:
        return err

    user_agent = request.headers.get("User-Agent", "")[:500]
    result, status = _perform_sms_send(entry_id, target, body, user_agent)
    return jsonify(result), status


@routes_bp.route('/rotation/sms/auto-send', methods=['POST'])
def sms_auto_send():
    """Automatically text the up-next singer the default "you're up" SMS.

    Fired by the frontend ~20s after the KJ starts the top-of-rotation song,
    and only while that song is still playing. Every "don't send a misleading
    text" guard is re-enforced HERE too — never trusting the client's framing —
    so a stale or crafted request can never text the wrong person:

      * auto-send must be enabled in the Requests settings,
      * ``entry_id`` must currently be the up-next singer (rotation slot 2),
      * ``playing_entry_id`` must currently be slot 1 AND that song must be the
        one actively playing (guards "the queue shifted / playback stopped"),
      * the target must have a phone on file (resolved for the current night),
      * we must not have already texted (or attempted) this entry,
      * the recipient must not have opted out (handled in _perform_sms_send).

    Eligibility failures return HTTP 200 with ``{"sent": false, "skipped":
    <reason>}`` — they're expected outcomes of an automatic trigger, not
    errors. A genuine Telnyx failure still surfaces as 502 so it stays visible.
    """
    import sms as sms_mod

    store, err = _require_sing_store()
    if err:
        return err

    if not store.is_auto_sms_next():
        return jsonify({"sent": False, "skipped": "auto_sms_disabled"}), 200

    data = request.get_json(force=True, silent=True) or {}
    raw_id = data.get('entry_id')
    if raw_id is None:
        return jsonify({"error": "entry_id is required"}), 400
    try:
        entry_id = int(raw_id)
    except (TypeError, ValueError):
        return jsonify({"error": "entry_id must be an integer"}), 400

    raw_playing = data.get('playing_entry_id')
    playing_entry_id = None
    if raw_playing is not None:
        try:
            playing_entry_id = int(raw_playing)
        except (TypeError, ValueError):
            return jsonify({"error": "playing_entry_id must be an integer"}), 400

    # Server-side re-validation of the slot relationship (rotation entry IDs are
    # globally unique — file paths are NOT, so a same-file requeue can't fool
    # this). The target must be the CURRENT up-next singer, and slot 1 must be
    # the entry the KJ started AND still be the song actively on screen. If the
    # queue shifted or playback stopped since the timer was armed, skip.
    rotation = current_app.rotation
    entries = rotation.get_rotation() if rotation is not None else []
    if len(entries) < 2:
        return jsonify({"sent": False, "skipped": "queue_too_short"}), 200
    slot1, slot2 = entries[0], entries[1]
    if slot2.get("id") != entry_id:
        return jsonify({"sent": False, "skipped": "not_up_next"}), 200
    if playing_entry_id is not None and slot1.get("id") != playing_entry_id:
        return jsonify({"sent": False, "skipped": "slot1_changed"}), 200
    # "Still playing slot 1" is proven by the CURRENTLY-LOADED file being slot
    # 1's. current_playing_path is the renderer-agnostic, stable signal (cleared
    # only when playback actually stops). We deliberately do NOT also gate on the
    # live 'playing'/'paused' state string: VLC/mpv flicker it transiently to
    # 'stopped' under IPC contention, which would silently suppress a legitimate
    # send (the same reason Fade Out gates on current_playing_path, not state).
    vlc = getattr(current_app, "vlc", None)
    cpp = getattr(vlc, "current_playing_path", None) if vlc is not None else None
    if not slot1.get("file_path") or cpp != slot1["file_path"]:
        return jsonify({"sent": False, "skipped": "not_playing"}), 200

    # Never text the same entry twice — a manual send during the 20s window, or
    # a re-armed timer, must not double-notify. Any prior attempt (success OR
    # failure) blocks the auto-send; the KJ can still resend manually.
    if current_app.sms_store.get_latest_for_entry(entry_id):
        return jsonify({"sent": False, "skipped": "already_sent"}), 200

    target, resolve_err = _resolve_sms_target(entry_id)
    if resolve_err:
        response, status = resolve_err
        if status == 503:
            # SMS not configured — surface it so setup problems stay visible.
            return response, status
        # No phone on file / unknown entry — nothing to auto-send.
        return jsonify({"sent": False, "skipped": "no_target"}), 200

    template = current_app.sing_store.get_sms_template() or sms_mod.DEFAULT_TEMPLATE
    body = sms_mod.render_template(
        template,
        {
            "first_name": target["first_name"],
            "song": target["song"],
            "artist": target["artist"],
        },
    )

    user_agent = request.headers.get("User-Agent", "")[:500]
    result, send_status = _perform_sms_send(entry_id, target, body, user_agent)
    result["sent"] = bool(result.get("success"))
    return jsonify(result), send_status


@routes_bp.route('/rotation/set-paid', methods=['POST'])
def set_rotation_paid():
    """Toggle paid priority flag on a rotation entry."""
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    raw_id = data.get('id')
    if raw_id is None:
        return jsonify({"error": "id is required"}), 400
    try:
        entry_id = int(raw_id)
    except (TypeError, ValueError):
        return jsonify({"error": "id must be an integer"}), 400
    if entry_id < 1:
        return jsonify({"error": "id must be >= 1"}), 400

    raw_paid = data.get('paid')
    if raw_paid is not None and not isinstance(raw_paid, bool):
        return jsonify({"error": "paid must be a boolean"}), 400
    paid = bool(raw_paid) if raw_paid is not None else False

    try:
        rotation.set_paid(entry_id, paid)
        entries = rotation.get_rotation()
        _decorate_rotation_entries(entries, rotation)
        return jsonify({"success": True, "entries": entries})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _parse_bias(data):
    """Extract + validate a priority ``bias`` field from a request body.

    Returns ``(bias, None)`` on success or ``(None, (payload, status))`` on error.
    Accepts only the tri-state -1 / 0 / 1 (bump down / normal / bump up).
    """
    raw = data.get('bias')
    if not isinstance(raw, int) or isinstance(raw, bool) or raw not in (-1, 0, 1):
        return None, ({"error": "bias must be one of -1, 0, 1"}, 400)
    return raw, None


@routes_bp.route('/rotation/set-priority', methods=['POST'])
def set_rotation_priority():
    """Set the Auto Order bump (priority bias) on a single entry, then re-weave.

    ``{id, bias}`` — bias is -1 (bump down) / 0 (normal) / 1 (bump up). Applying
    immediately re-runs Auto Order as one undoable step so the queue visibly
    reorders, and returns the standard rotation payload for the UI to re-render.
    """
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    raw_id = data.get('id')
    if raw_id is None:
        return jsonify({"error": "id is required"}), 400
    try:
        entry_id = int(raw_id)
    except (TypeError, ValueError):
        return jsonify({"error": "id must be an integer"}), 400
    if entry_id < 1:
        return jsonify({"error": "id must be >= 1"}), 400

    bias, err = _parse_bias(data)
    if err is not None:
        payload, status = err
        return jsonify(payload), status

    try:
        rotation.set_priority_bias(entry_id, bias)
        return jsonify(_auto_order_response(
            current_app._get_current_object(), checkpoint=False))
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/sync-status', methods=['GET'])
def rotation_sync_status():
    """Return the current sheet sync status."""
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503

    try:
        status = rotation.get_sync_status()
        return jsonify(status)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/restore', methods=['POST'])
def restore_rotation_from_sheet():
    """Restore rotation — from a snapshot (undo/redo) or from Google Sheet.

    If the request body contains an ``entries`` list, atomically replaces the
    rotation with that snapshot (undo/redo support).  Otherwise falls back to
    the legacy behaviour of restoring from Google Sheets (emergency recovery).
    """
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503

    data = request.get_json(force=True, silent=True)
    if data is not None and not isinstance(data, dict):
        return jsonify({"error": "request body must be a JSON object"}), 400
    if data is not None:
        # JSON body present — snapshot restore path (undo/redo support)
        if 'entries' not in data:
            return jsonify({"error": "entries is required"}), 400
        entries = data['entries']
        if not isinstance(entries, list):
            return jsonify({"error": "entries must be a list"}), 400
        try:
            rotation.restore_entries(entries)
            updated = rotation.get_rotation()
            _decorate_rotation_entries(updated, rotation)
            return jsonify({"success": True, "entries": updated})
        except Exception as e:
            return jsonify({"error": str(e)}), 500
    else:
        # No JSON body — legacy sheet restore path
        try:
            count = rotation.restore_from_sheet()
            sheet_entries = rotation.get_rotation()
            _decorate_rotation_entries(sheet_entries, rotation)
            return jsonify({"success": True, "restored": count, "entries": sheet_entries})
        except Exception as e:
            return jsonify({"error": str(e)}), 500


def _undo_or_redo(direction):
    """Shared handler for /rotation/undo and /rotation/redo.

    Two-phase to make undo non-destructive: without ``confirm`` it returns a
    preview diff and applies nothing; with ``confirm: true`` it applies the
    change. The history is server-side and shared across all KJ devices.
    """
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503

    data = request.get_json(force=True, silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "request body must be a JSON object"}), 400
    confirm = bool(data.get('confirm'))

    preview_fn = rotation.preview_undo if direction == 'undo' else rotation.preview_redo
    apply_fn = rotation.undo if direction == 'undo' else rotation.redo

    try:
        if not confirm:
            preview = preview_fn()
            if not preview.get('ok'):
                return jsonify({"success": False, "reason": preview.get('reason', 'empty')})
            return jsonify({
                "preview": True,
                "direction": direction,
                "label": preview.get('label'),
                "diff": preview.get('diff'),
                "rev": rotation.store.get_rev(),
                "history": rotation.history_status(),
            })

        # Version guard: if the client previewed against an older revision, the
        # rotation changed underneath it (e.g. a singer self-submitted between
        # preview and confirm). Reject so the client can re-preview the *real*
        # diff instead of silently applying a stale one.
        expected_rev = data.get('expected_rev')
        if expected_rev is not None:
            try:
                expected_rev = int(expected_rev)
            except (TypeError, ValueError):
                return jsonify({"error": "expected_rev must be an integer"}), 400
            if expected_rev != rotation.store.get_rev():
                return jsonify({
                    "success": False,
                    "reason": "stale",
                    "rev": rotation.store.get_rev(),
                    "history": rotation.history_status(),
                })

        result = apply_fn()
        if not result.get('ok'):
            return jsonify({"success": False, "reason": result.get('reason', 'empty')})

        entries = rotation.get_rotation()
        _decorate_rotation_entries(entries, rotation)
        singer_stats = _decorated_singer_stats(rotation)
        return jsonify({
            "success": True,
            "direction": direction,
            "label": result.get('label'),
            "entries": entries,
            "singer_stats": singer_stats,
            "history": rotation.history_status(),
            "rev": rotation.store.get_rev(),
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/undo', methods=['POST'])
def undo_rotation():
    """Preview (no body / no confirm) or apply (confirm:true) a rotation undo."""
    return _undo_or_redo('undo')


@routes_bp.route('/rotation/redo', methods=['POST'])
def redo_rotation():
    """Preview or apply a rotation redo."""
    return _undo_or_redo('redo')


def _persist_singer_rename(old_name, new_name):
    """Make a KJ rename/merge stick to future singer-portal submissions.

    Renaming rotation entries alone is transient: the singer's device keeps
    re-submitting their old typed name. Aliasing the device(s) that submitted
    under ``old_name`` tonight means /sing/submit resolves them to ``new_name``
    from now on. Best-effort — a failure here must never fail the rename itself.
    """
    store = getattr(current_app, 'sing_store', None)
    if store is None:
        return
    try:
        night_started = store.get_night_started_at()
        store.persist_rename(old_name, new_name, night_started=night_started)
    except Exception:
        current_app.logger.exception("persist_singer_rename failed")


@routes_bp.route('/rotation/singer/rename', methods=['POST'])
def rename_singer_route():
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    old_name = data.get('old_name', '').strip()
    new_name = data.get('new_name', '').strip()
    if not old_name or not new_name:
        return jsonify({"error": "old_name and new_name are required"}), 400
    try:
        rotation.rename_singer(old_name, new_name)
        _persist_singer_rename(old_name, new_name)
        return _singer_action_response(rotation)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/singer/photo-consent', methods=['POST'])
def singer_photo_consent_route():
    """KJ sets/clears a singer's social-media photo consent for tonight.

    Body: ``{singer, consent: "yes"|"no"|"private"|null}``. "private" = film
    them and send them the clips, never post.
    """
    rotation = getattr(current_app, 'rotation', None)
    store = getattr(current_app, 'sing_store', None)
    if rotation is None or store is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True, silent=True) or {}
    singer = (data.get('singer') or '').strip()
    consent = data.get('consent')
    if not singer:
        return jsonify({"error": "singer is required"}), 400
    if consent not in ('yes', 'no', 'private', None):
        return jsonify({"error": "consent must be 'yes', 'no', 'private' or null"}), 400
    store.set_photo_consent(singer, consent, source='kj')
    return _singer_action_response(rotation)


@routes_bp.route('/rotation/entry/media-consent', methods=['POST'])
def entry_media_consent_route():
    """KJ sets/clears a per-song media-consent override for one rotation entry.

    Body: ``{entry_id, consent: "yes"|"no"|null, name?}`` — ``name`` omitted
    (or '*') applies to every performer on the song.
    """
    rotation = getattr(current_app, 'rotation', None)
    store = getattr(current_app, 'sing_store', None)
    if rotation is None or store is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True, silent=True) or {}
    consent = data.get('consent')
    if consent not in ('yes', 'no', None):
        return jsonify({"error": "consent must be 'yes', 'no' or null"}), 400
    try:
        entry_id = int(data.get('entry_id'))
    except (TypeError, ValueError):
        return jsonify({"error": "entry_id is required"}), 400
    entry = rotation.store.get_entry(entry_id)
    if entry is None:
        return jsonify({"error": "entry not found"}), 404
    name = (data.get('name') or '*').strip() or '*'
    store.set_song_media_consent(entry_id, entry.get('created_at') or '', name, consent,
                                 source='kj')
    return _singer_action_response(rotation)


@routes_bp.route('/rotation/singer/merge', methods=['POST'])
def merge_singers_route():
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    source = data.get('source_name', '').strip()
    target = data.get('target_name', '').strip()
    if not source or not target:
        return jsonify({"error": "source_name and target_name are required"}), 400
    try:
        rotation.merge_singers(source, target)
        # Alias the SOURCE devices onto the target (persist_rename) AND record the
        # TARGET's own devices as the same established identity (mark_identity), so
        # a later self-service rename from EITHER side carries the whole merged
        # group instead of re-splitting the singer.
        _persist_singer_rename(source, target)
        store = getattr(current_app, 'sing_store', None)
        if store is not None:
            try:
                store.mark_identity(target, night_started=store.get_night_started_at())
            except Exception:
                current_app.logger.exception("merge mark_identity failed")
        return _singer_action_response(rotation)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/singer/link-phone', methods=['POST'])
def singer_link_phone_route():
    """Link a singer's phone to this singer, by the code on the phone's My songs.

    ``{name, code}``. Works for a phone that never submitted a song (a new or
    private browser tab): the device is aliased to ``name`` with KJ authority,
    so its My songs lists this singer's songs and, on its next poll of
    /sing/link-code, picks up their requests' edit tokens (Cancel/Change).
    """
    rotation = getattr(current_app, 'rotation', None)
    store = getattr(current_app, 'sing_store', None)
    if rotation is None or store is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True, silent=True) or {}
    name = str(data.get('name') or '').strip()
    code = str(data.get('code') or '').strip()
    if not name or not code:
        return jsonify({"error": "name and code are required"}), 400
    device_id = store.device_for_link_code(code)
    if not device_id:
        return jsonify({"error": "code_not_found",
                        "message": "No phone has that code tonight. Ask them to open My songs and read it again."}), 404
    store.set_alias(device_id, name, origin="kj")
    return _singer_action_response(rotation)


@routes_bp.route('/rotation/singer/brb', methods=['POST'])
def singer_brb_route():
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    name = data.get('name', '').strip()
    brb = data.get('brb', True)
    if not name:
        return jsonify({"error": "name is required"}), 400
    try:
        new_status = "On Hold (BRB)" if brb else "Waiting"
        rotation.set_singer_status(name, new_status)
        return _singer_action_response(rotation)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/singer/priority', methods=['POST'])
def singer_priority_route():
    """Bump every non-done entry for a singer up/down, then re-weave.

    ``{name, bias}`` — bias -1 / 0 / 1. Applies the bias to all the singer's
    entries and re-runs Auto Order as one undoable step, returning the standard
    rotation payload so the UI re-renders.
    """
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    name = data.get('name', '').strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    bias, err = _parse_bias(data)
    if err is not None:
        payload, status = err
        return jsonify(payload), status
    try:
        rotation.set_singer_priority_bias(name, bias)
        return jsonify(_auto_order_response(
            current_app._get_current_object(), checkpoint=False))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/singer/remove', methods=['POST'])
def remove_singer_route():
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    name = data.get('name', '').strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    try:
        rotation.set_singer_status(name, "Left")
        rotation.mark_singer_left(name)
        return _singer_action_response(rotation)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/singer/restore', methods=['POST'])
def restore_singer_route():
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    name = data.get('name', '').strip()
    if not name:
        return jsonify({"error": "name is required"}), 400
    try:
        rotation.set_singer_status(name, "Waiting")
        rotation.unmark_singer_left(name)
        return _singer_action_response(rotation)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/singer/split', methods=['POST'])
def split_singer_route():
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or current_app.rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503
    data = request.get_json(force=True)
    source = data.get('source_name', '').strip()
    new_name = data.get('new_name', '').strip()
    entry_ids = data.get('entry_ids')
    if not source:
        return jsonify({"error": "source_name is required"}), 400
    if not new_name:
        return jsonify({"error": "new_name is required"}), 400
    if not isinstance(entry_ids, list) or not entry_ids:
        return jsonify({"error": "entry_ids must be a non-empty list"}), 400
    if source.lower() == new_name.lower():
        return jsonify({"error": "new_name must differ from source_name"}), 400
    try:
        rotation.split_singer(source, new_name, entry_ids)
        return _singer_action_response(rotation)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _divebar_row_is_better(candidate, incumbent):
    """True if mirror row ``candidate`` should win over ``incumbent`` for the
    same (song, brand): prefer an in-GCS file, then a smaller file."""
    if bool(candidate.get("in_gcs")) != bool(incumbent.get("in_gcs")):
        return bool(candidate.get("in_gcs"))
    cand_size = candidate.get("file_size") or float("inf")
    inc_size = incumbent.get("file_size") or float("inf")
    return cand_size < inc_size


def _surface_divebar_versions(local_results, kn_results, db_results, cfg):
    """Cross-reference Divebar GCS-mirror results against local + KN results.

    Matching is on ``(normalized song, canonical brand)`` — the canonical brand
    folds differing code granularity (KN ``FBK`` vs mirror ``FBK204``) and
    brand-name-only entries together, so same-brand mirror files are recognised
    even when the raw codes differ.

    Mutates KN tracks in place: when a mirror file matches a KN track, attaches
    it as ``track['divebar']`` so that row downloads from the mirror (GCS)
    instead of YouTube.

    Returns a list of *standalone* Divebar rows — mirror versions of a brand
    that neither a local file nor a KN track already represents — so the KJ can
    pick a GCS-mirror version directly. Collapsed to one row per (song, brand),
    preferring in-GCS files then smaller files. Rows are annotated with
    priority_rank/brand/class so the frontend sorts them into the right section.
    """
    cbm = version_priority.canonical_brand_for_match

    # (song_key, canonical_brand) already represented by a local file.
    local_keys = set()
    for r in local_results or []:
        brand = cbm(disc_id=r.get("disc_id"), filename=r.get("filename"))
        local_keys.add((_normalize_song_key(r.get("artist"), r.get("title")), brand))

    # (song_key, canonical_brand) -> KN track, for same-brand attach.
    kn_index = {}
    for song in kn_results or []:
        song_key = _normalize_song_key(song.get("artist"), song.get("title"))
        for track in song.get("tracks") or []:
            brand = cbm(brand_code=track.get("brand_code"),
                        brand_name=track.get("brand_name"))
            kn_index.setdefault((song_key, brand), track)

    standalone = {}  # (song_key, canonical_brand) -> best mirror row
    for db_song in db_results or []:
        s_artist = db_song.get("artist") or ""
        s_title = db_song.get("title") or ""
        song_key = _normalize_song_key(s_artist, s_title)
        for db_track in db_song.get("tracks") or []:
            file_id = db_track.get("file_id")
            if not file_id:
                continue
            raw_code = db_track.get("brand_code")
            brand_name = db_track.get("brand")
            brand = cbm(brand_code=raw_code, brand_name=brand_name)
            key = (song_key, brand)
            kn_track = kn_index.get(key)
            if kn_track is not None:
                # Same brand as a KN row -> upgrade that row to the GCS mirror,
                # preferring an in-GCS / smaller file if one is already attached.
                # Always do this even when we also hold the brand locally: the KN
                # row is independently selectable and should prefer GCS over
                # YouTube (the local file shows as its own, higher-ranked row).
                existing = kn_track.get("divebar")
                if not (existing or {}).get("file_id") or \
                        _divebar_row_is_better(db_track, existing):
                    kn_track["divebar"] = db_track
                continue
            if key in local_keys:
                # No KN row to upgrade and a local file already covers this
                # brand -> skip a redundant standalone mirror row.
                continue
            # resolve_brand short-circuits on an unrecognized specific code
            # (e.g. "FBK204") and never consults the brand name. When the brand
            # resolves to a *registered* family, annotate/rank/display by the
            # canonical code so the row lands in the right tier; otherwise keep
            # the raw code so it classifies (correctly) as unknown.
            registered, _ = version_priority.resolve_brand(brand_code=brand)
            display_code = brand if registered else raw_code
            row = {
                "source": "divebar",
                "file_id": file_id,
                "brand_code": display_code,
                "brand_name": brand_name,
                "artist": s_artist,
                "title": s_title,
                "format": db_track.get("format"),
                "file_size": db_track.get("file_size"),
                "in_gcs": bool(db_track.get("in_gcs")),
            }
            incumbent = standalone.get(key)
            if incumbent is None or _divebar_row_is_better(row, incumbent):
                standalone[key] = row

    rows = list(standalone.values())
    version_priority.annotate_versions(rows, cfg, shape="rotation_search_divebar")
    return rows


def _suppress_mastered_kn_tracks(local_results, kn_results):
    """Drop KaraokeNerds NOMAD tracks we already hold in the local master mirror.

    For any song present in the deliberate NOMAD-720p mirror (``source=master``,
    always the NOMAD community brand), a KN row offering the same NOMAD release
    as a *YouTube download* is redundant and misleading — the local master plays
    instantly. Remove those KN tracks in place so only the Play-from-mirror row
    remains. Other brands on the same song (commercial / other community) are
    left untouched: they are genuine alternatives the KJ may still want.

    Matching is on the normalized (artist, title) key, which folds case and
    diacritics so the mirror's DB identity matches KN's display strings.
    Mutates ``kn_results`` in place; safe to call before both the grouped
    (singer) and flat (KJ) branches so both search surfaces are covered.
    """
    mastered = {
        _normalize_song_key(r.get("artist"), r.get("title"))
        for r in local_results or []
        if classify_source(r.get("filename") or "") == SOURCE_MASTER
    }
    if not mastered:
        return
    kept_songs = []
    for song in kn_results or []:
        if _normalize_song_key(
                song.get("artist"), song.get("title")) not in mastered:
            kept_songs.append(song)
            continue
        kept = []
        for track in song.get("tracks") or []:
            canonical, _cls = version_priority.resolve_brand(
                brand_code=track.get("brand_code"),
                brand_name=track.get("brand_name"),
                is_community=track.get("is_community"))
            if canonical == "NOMAD":
                continue  # we already have this exact release on disk
            kept.append(track)
        # Drop a song whose only versions were the redundant NOMAD track(s):
        # the flat response returns kn_results verbatim, so an empty-tracks
        # entry would otherwise linger (the local master already covers it).
        if kept:
            song["tracks"] = kept
            kept_songs.append(song)
    if kn_results is not None:
        kn_results[:] = kept_songs


_FOLD_VIDEO_EXTS = {"mp4", "mkv", "webm", "mov", "m4v", "avi"}
# A disc-style brand code at the start of a library filename:
# "KARAR-093 - The Strokes - …" → KARAR-093. Only this narrow shape — curated
# rows deliberately drop parsed disc ids because hyphenated titles can fake one.
_FOLD_DISC_PREFIX_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]{1,11}-\d{1,6})\s+-\s+")


def _fold_local_brand(r):
    disc_id = r.get("disc_id")
    if not disc_id:
        m = _FOLD_DISC_PREFIX_RE.match(r.get("filename") or "")
        disc_id = m.group(1) if m else None
    return version_priority.canonical_brand_for_match(
        disc_id=disc_id, filename=r.get("filename"))


def _fold_community_into_local(local_results, kn_results):
    """Drop community YouTube tracks that are the same release as a library file.

    A community brand's videos are often already on the SSD under that brand's
    code — e.g. KN's KARAR "The Strokes - The Adults Are Talking" (YouTube,
    channel karaokear) IS ``KARAR-093 - The Strokes - The Adults Are
    Talking.mp4``. Library files carry no YouTube id, so the id join in
    ``_attach_local_paths_to_kn`` can't see it; without this the YouTube copy
    even out-ranked our own file and got re-downloaded (2026-09-26).

    Match = same normalized (artist, title) key AND same canonical brand
    (``canonical_brand_for_match``: KARAR == KARAR-093), with guards against
    false positives: the KN track must be community + playable from YouTube
    (never commercial→community folding, never a mirror row), the local file
    must be a video (a CDG of the same brand is a different release), and
    exactly one local file may match. The folded local row is marked
    ``is_community`` so it ranks as the community release it is, and keeps the
    YouTube URL as ``alt_youtube_url``. Mutates both lists in place; generalises
    ``_suppress_mastered_kn_tracks`` (NOMAD-only) to every brand.
    """
    by_key = {}
    for r in local_results or []:
        ext = (os.path.splitext(r.get("filename") or r.get("path") or "")[1]
               .lstrip(".").lower())
        if ext not in _FOLD_VIDEO_EXTS:
            continue
        brand = _fold_local_brand(r)
        song_key = _normalize_song_key(r.get("artist"), r.get("title"))
        if brand and song_key:
            by_key.setdefault((song_key, brand), []).append(r)
    if not by_key:
        return
    def foldable(track):
        _canon, cls = version_priority.resolve_brand(
            brand_code=track.get("brand_code"),
            brand_name=track.get("brand_name"),
            is_community=track.get("is_community"))
        if cls != "community" or not track.get("youtube_url") \
                or (track.get("divebar") or {}).get("file_id"):
            return None
        return version_priority.canonical_brand_for_match(
            brand_code=track.get("brand_code"), brand_name=track.get("brand_name")) or None

    kept_songs = []
    for song in kn_results or []:
        song_key = _normalize_song_key(song.get("artist"), song.get("title"))
        tracks = song.get("tracks") or []
        brands = [foldable(t) for t in tracks]
        kept = []
        for track, brand in zip(tracks, brands):
            matches = by_key.get((song_key, brand)) if brand else None
            # Unambiguous on BOTH sides: one local file, and one KN upload of
            # that brand for this song (two uploads can't both be our file).
            if matches and len(matches) == 1 and brands.count(brand) == 1:
                local = matches[0]
                local["is_community"] = True
                local.setdefault("alt_youtube_url", track.get("youtube_url"))
                continue
            kept.append(track)
        if kept:
            song["tracks"] = kept
            kept_songs.append(song)
        elif not song.get("tracks"):
            kept_songs.append(song)
    if kn_results is not None:
        kn_results[:] = kept_songs


def _youtube_title_of(ml_row):
    """Original YouTube title from a media_library row, or None."""
    if not ml_row or ml_row.get("source") != "youtube":
        return None
    parsed = variant_titles.parse_youtube_raw_name(ml_row.get("raw_original_name"))
    return parsed[2] if parsed else None


def _build_local_media_row(app, path, entry):
    """Build a flat search-result row for a downloaded media-index file.

    Shared by the exact-substring and typo-tolerant fuzzy passes over
    ``app.media.index`` so both produce the identical row shape. Prefers the
    curated media_library identity (clean artist/title) over a raw filename
    parse; see the inline notes for the master-mirror disc_id nuance.
    """
    from catalog import parse_karaoke_filename
    from naming import strip_media_id_token
    fname = entry.get("filename", "") or ""
    # Prefer the clean, curated media_library identity when present:
    # canonical-slug download filenames carry a trailing ` [media_id]`
    # token that a raw filename parse would leak into the title
    # (e.g. "Vienna [yt-I8wu3lLbB0k]"). The scan already resolved the
    # real artist/title into media_library, so use that; otherwise fall
    # back to a deterministic parse of the token-stripped filename.
    parsed_disc_id, parsed_artist, parsed_title = parse_karaoke_filename(
        strip_media_id_token(fname))
    ml_row = (app.media_library.get_by_path(path)
              if getattr(app, "media_library", None) else None)
    if ml_row and ((ml_row.get("artist") or "").strip()
                   or (ml_row.get("title") or "").strip()):
        # Keep the parsed disc_id ONLY for master-mirror files: their
        # GCS-native "NOMAD-####" name is exactly what marks them as the
        # official NOMAD community release, and resolve_brand needs that
        # prefix (dropping it mis-classifies masters as "From YouTube —
        # unverified"). For other curated rows the parsed disc_id can be
        # a false positive from a hyphenated title, so keep it out.
        disc_id = (parsed_disc_id
                   if ml_row.get("source") == SOURCE_MASTER else None)
        artist = ml_row.get("artist") or ""
        title = ml_row.get("title") or ""
    else:
        disc_id, artist, title = (
            parsed_disc_id, parsed_artist, parsed_title)
    return {
        "path": path,
        "filename": entry.get("filename"),
        "artist": artist,
        "title": title or strip_media_id_token(
            os.path.splitext(fname)[0]),
        # Original YouTube title of a download (the tidy-up rename may have
        # dropped "(Simlish version)"); read by the variant labels.
        "youtube_title": _youtube_title_of(ml_row),
        "disc_id": disc_id,
        "format": os.path.splitext(fname)[1].lstrip('.'),
        "duration": entry.get("duration"),
    }


def _attach_local_paths_to_kn(app, kn_results):
    """Attach ``local_path`` to KN tracks whose file is already on disk.

    Two query-INDEPENDENT joins over the whole media index (so recall does not
    depend on whether the local search happened to surface the file for the
    user's query):

    - YouTube join: each track's youtube_url video id against the media
      index's ``youtube_id`` (parsed from legacy ``<id>__`` names or the
      canonical ``[yt-<id>]`` media_id token).
    - Master join: KN NOMAD rows against local NOMAD-720p masters (which carry
      no youtube_id) by normalized (artist, title) — the server-side
      replacement for the old client-side ``masterPathByNorm`` map.

    Server-side replacement for the frontends' client-side id joins, so every
    unified-search consumer can render "Downloaded → Play" without re-deriving
    the match. Mutates tracks in place. (When the local search DID surface the
    master, ``_suppress_mastered_kn_tracks`` later drops the NOMAD row
    entirely; this attach covers the misses.)
    """
    if not any(song.get("tracks") for song in kn_results or []):
        return
    from catalog import parse_karaoke_filename
    from naming import strip_media_id_token, youtube_id_from_media_id
    yt_to_path = {}
    master_by_key = {}
    # list(): download-worker threads insert/delete index entries concurrently.
    for path, entry in list(app.media.index.items()):
        fname = entry.get("filename", "") or ""
        vid = entry.get("youtube_id") or youtube_id_from_media_id(
            entry.get("media_id"))
        if vid and vid not in yt_to_path:
            yt_to_path[vid] = path
        if classify_source(fname) == SOURCE_MASTER:
            _disc, m_artist, m_title = parse_karaoke_filename(
                strip_media_id_token(fname))
            master_by_key.setdefault(
                _normalize_song_key(m_artist, m_title), path)
    if not yt_to_path and not master_by_key:
        return
    for song in kn_results or []:
        song_key = _normalize_song_key(song.get("artist"), song.get("title"))
        for track in song.get("tracks") or []:
            vid = youtube_id_from_url(track.get("youtube_url"))
            path = yt_to_path.get(vid) if vid else None
            if not path and master_by_key:
                canonical, _cls = version_priority.resolve_brand(
                    brand_code=track.get("brand_code"),
                    brand_name=track.get("brand_name"),
                    is_community=track.get("is_community"))
                if canonical == "NOMAD":
                    path = master_by_key.get(song_key)
            if path:
                track["local_path"] = path


def _divebar_search_local_first(query, cfg, mirror, limit=100):
    """Divebar-mirror rows via the local catalog mirror when it is fresh
    (grouped with the same helper as the remote path), else the Cloud
    Function. Mirror trouble falls through to the remote path — search must
    never get worse because the local mirror is broken."""
    if mirror is not None:
        try:
            if mirror.is_usable():
                return divebar.group_results(
                    mirror.divebar_search(query, limit=limit))
        except Exception:
            pass
    return divebar.search(query, cfg, limit=limit)


def unified_search(query, app, *, grouped=False, local_only=False,
                   catalog_limit=10, include_disc_only=False):
    """Unified search helper: local catalog + Karaoke Nerds + Divebar cross-reference.

    Shared by /rotation/search (KJ-side) and /sing/search (singer-side) so
    the same result shape (including Divebar file_id cross-ref and in_library
    flags) reaches both consumers.

    When ``grouped=True`` (singer search and the KJ's KN panel) the return
    shape changes to ``{"songs": [...group dicts...], "karaoke_nerds_timeout":
    bool}`` — see ``_group_search_results``; ``include_disc_only`` keeps
    unplayable disc-only KN tracks for the KN panel. Rotation search keeps
    ``grouped=False`` (flat sections).

    When ``local_only=True`` the slow Karaoke Nerds scrape and Divebar mirror
    lookup are skipped entirely and only the local library (catalog + scanned
    media) is returned, annotated + rankable. This powers the live "Try
    Another" swap where the KJ needs instant results, not an 8s web scrape.

    ``catalog_limit`` caps the external-catalog rows (default 10, matching the
    rotation picker; /library/search passes a larger cap for the Library panel).
    """
    cfg = app.kj_config
    local_results = []
    if app.catalog.is_available():
        local_results = app.catalog.search(query, limit=catalog_limit)

    # Add duration from media index where available
    for result in local_results:
        media_entry = app.media.index.get(result.get("path"))
        if media_entry:
            result["duration"] = media_entry.get("duration")

    # Also search downloaded media files (not in external catalog). Needles and
    # haystack both go through the shared normalizer so they meet in one
    # canonical space (e.g. an "and" query matches a "&" filename, diacritics
    # fold, etc.) — same pipeline as the catalog FTS path. Files that miss the
    # exact-substring test get a second, typo-tolerant fuzzy pass so a
    # misspelled query ("books from boxs") still surfaces an already-downloaded
    # file — the same recall the Karaoke Nerds / Divebar catalog search gives.
    local_paths = {r.get("path") for r in local_results}
    query_terms_clean = _tokens(query)
    norm_query = _normalize_text(query)
    q_sig = fuzzy_match.significant_tokens(norm_query)
    # Vowel-dropped titles ("thanks for the memories" -> "Thnks fr th Mmrs"),
    # the same supplement the catalog FTS search runs (text_normalize.fts_skeleton_query).
    skeleton_toks = text_normalize.skeleton_query_tokens(query_terms_clean)
    fuzzy_hits = []  # (overlap, score, path, entry) for the typo-tolerant pass
    # list(): download-worker threads insert/delete index entries concurrently;
    # iterating the live dict can raise "dictionary changed size" mid-search.
    for path, entry in list(app.media.index.items()):
        if path in local_paths:
            continue
        searchable = _normalize_text(entry.get("display_name") or entry.get("filename", ""))
        # Substring haystack also carries the joined adjacent-word forms
        # (text_normalize.index_text) so "overthinking" finds "(Over)Thinking";
        # the fuzzy pass keeps comparing against the plain normalized text.
        haystack = " ".join([searchable] + text_normalize.joined_forms(searchable))
        if query_terms_clean and all(term in haystack for term in query_terms_clean):
            local_results.append(_build_local_media_row(app, path, entry))
        else:
            if skeleton_toks and text_normalize.tokens_match_skeleton(
                    query_terms_clean, skeleton_toks, haystack.split()):
                # Only a stylised TITLE qualifies; check the parsed/curated
                # title, not "artist - title" (ordinary artist words would
                # dilute it). A rejected row still gets the fuzzy pass below.
                row = _build_local_media_row(app, path, entry)
                if text_normalize.is_vowel_dropped(_normalize_text(row.get("title") or "")):
                    local_results.append(row)
                    continue
            fz = fuzzy_match.score(norm_query, searchable, q_sig=q_sig)
            if fz is not None:
                fuzzy_hits.append((fz[0], fz[1], path, entry))

    # Append typo-tolerant matches after the exact ones (best-first), capped so
    # a loose query can't flood the picker. Ranking mirrors the catalog fuzzy
    # fallback: real-word overlap first, then WRatio score.
    fuzzy_hits.sort(key=lambda h: (h[0], h[1]), reverse=True)
    for _overlap, _score, path, entry in fuzzy_hits[:LOCAL_FUZZY_LIMIT]:
        local_results.append(_build_local_media_row(app, path, entry))

    # Copies of a release that was replaced by a remake never show (the old
    # file may still be on the library drive).
    local_results = release_replacements.drop_superseded(local_results, cfg)

    if local_only:
        # Live "Try Another" fast path — annotate + rank the local library only,
        # mirroring the flat search shape so the picker sorts best-first without
        # paying for the Karaoke Nerds scrape or Divebar mirror lookup.
        version_priority.annotate_versions(
            local_results, cfg, shape="rotation_search_local")
        return {
            "local": local_results,
            "karaoke_nerds": [],
            "divebar": [],
            "karaoke_nerds_timeout": False,
        }

    # Karaoke Nerds and the Divebar GCS-mirror search are independent Cloud
    # Function calls, each latency-bound at ~1.5s of BigQuery — run them
    # concurrently so the search pays for the slower one, not the sum. Both
    # send the raw user query (each service does its own server-side
    # matching), and each stays best-effort: mirror versions surface even
    # when KN is slow or returns nothing, and vice versa.
    kn_results = []
    kn_timeout = False
    db_results = []
    mirror = getattr(app, "catalog_mirror", None)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        kn_future = pool.submit(karaoke_nerds.search, query, cfg, mirror)
        db_future = pool.submit(_divebar_search_local_first, query, cfg, mirror)
        try:
            kn_results = kn_future.result()
        except Exception:
            kn_timeout = True
        try:
            db_results = db_future.result()
        except Exception:
            db_results = []
    db_results = release_replacements.drop_superseded_groups(db_results, cfg)

    # Mark KN tracks already present in the local library (singer-facing hint).
    for song in kn_results:
        for track in song.get("tracks", []):
            track["in_library"] = any(
                r.get("artist", "").lower() == song.get("artist", "").lower()
                and r.get("title", "").lower() == song.get("title", "").lower()
                for r in local_results
            )

    # Mark KN tracks whose YouTube video is already downloaded (track.local_path)
    # so consumers render "Downloaded → Play" without a client-side id join.
    try:
        _attach_local_paths_to_kn(app, kn_results)
    except Exception:
        pass  # best-effort; never break search

    # Cross-reference mirror files against local + KN: attaches track['divebar']
    # for same-brand matches (so that row downloads from GCS, not YouTube) and
    # returns standalone mirror rows the KJ can pick directly.
    divebar_rows = []
    try:
        divebar_rows = _surface_divebar_versions(
            local_results, kn_results, db_results, cfg)
    except Exception:
        divebar_rows = []  # best-effort; never break search

    # For any song we already hold in the NOMAD master mirror, drop KN's
    # redundant NOMAD YouTube-download rows so we never suggest re-downloading
    # a release we play locally (see _suppress_mastered_kn_tracks).
    try:
        _suppress_mastered_kn_tracks(local_results, kn_results)
    except Exception:
        pass  # best-effort; never break search
    # Same for every other community brand we hold on the SSD (KARAR-093 ==
    # KN's KARAR YouTube upload) — never suggest re-downloading it.
    try:
        _fold_community_into_local(local_results, kn_results)
    except Exception:
        pass  # best-effort; never break search

    if grouped:
        # One group per song holding every version: local files, KN tracks,
        # and standalone GCS-mirror files. Unplayable disc-only KN tracks are
        # stripped for singers (Phase B §4) and kept for the KJ's KN panel.
        return {
            "songs": _group_search_results(
                local_results, kn_results, query=query,
                divebar_rows=divebar_rows,
                include_disc_only=include_disc_only),
            "karaoke_nerds_timeout": kn_timeout,
        }

    # Flat path: annotate local results and every KN track in-place so the
    # frontend can sort + render with section headers without duplicating
    # the brand registry.
    cfg = app.kj_config if hasattr(app, "kj_config") else {}
    version_priority.annotate_versions(
        local_results, cfg, shape="rotation_search_local")
    for song in kn_results:
        version_priority.annotate_versions(
            song.get("tracks") or [], cfg, shape="rotation_search_kn")
        # Sort per-song tracks best-first so "the payload arrives ranked" is a
        # property of unified_search itself, not of any one endpoint.
        (song.get("tracks") or []).sort(
            key=lambda t: t.get("priority_rank", 9999))

    # Home the unknown-brand local files (the old "Unknown" dumping ground) into
    # meaningful groups: 4TB-SSD library by folder, YTDownloads by trust.
    # Recognized-brand local files keep their Community/Commercial tier.
    community_brand_keys = local_grouping.collect_community_brand_keys(
        kn_results, divebar_rows)
    media_is_download = getattr(app.media, "is_in_download_folder", None)
    for r in local_results:
        if r.get("priority_class") == "unknown":
            path = r.get("path") or ""
            is_dl = (media_is_download(path) if media_is_download
                     else local_grouping.path_in_download_folder(path, cfg))
            r["group"] = local_grouping.classify_local_file(
                path, r.get("filename"), cfg,
                is_download=is_dl,
                known_community_brands=community_brand_keys)

    return {
        "local": local_results,
        "karaoke_nerds": kn_results,
        "divebar": divebar_rows,
        "karaoke_nerds_timeout": kn_timeout,
    }


@routes_bp.route('/rotation/search', methods=['GET'])
def rotation_search():
    """Unified search: local catalog + Karaoke Nerds + Divebar cross-reference."""
    query = request.args.get('q', '').strip()
    if len(query) < 3:
        return jsonify({"error": "Query must be at least 3 characters"}), 400

    result = unified_search(query, current_app._get_current_object())
    _enrich_search_stats(result)

    # Back-compat shape: legacy response omitted the timeout flag when False,
    # and placed it at the top level when True. Preserve that.
    response = {"local": result["local"], "karaoke_nerds": result["karaoke_nerds"],
                "divebar": result.get("divebar", [])}
    if result["karaoke_nerds_timeout"]:
        response["karaoke_nerds_timeout"] = True
    return jsonify(response)


@routes_bp.route('/playback/alternates', methods=['GET'])
def playback_alternates():
    """Alternate LOCAL versions of the song currently playing.

    Backs the Playback Controls "Try Another" button: when a singer says the
    version that just started is a bad one, the KJ needs to swap to a different
    local version *instantly*. This searches the local library only (no slow
    Karaoke Nerds scrape) for the currently-playing song and returns the other
    versions we hold, best-first. The current file is filtered out.

    The current rotation entry is resolved from the player's file path, falling
    back to the entry marked "Now Singing".
    """
    vlc = current_app.vlc
    rotation = getattr(current_app, 'rotation', None)
    cpp = getattr(vlc, 'current_playing_path', None)
    if not cpp or rotation is None:
        return jsonify({"playing": False, "alternates": []})

    entries = rotation.get_rotation()

    def _now_singing(e):
        return (e.get("status") or "").lower() == "now singing"

    # Resolve the entry the KJ is asking about. Prefer the entry that is BOTH
    # playing this file AND marked Now Singing (disambiguates the rare case where
    # two singers queued the identical file); then any entry with this file; then
    # whatever is Now Singing (covers a temp/unpacked path that matches no row).
    current = (
        next((e for e in entries
              if e.get("file_path") == cpp and _now_singing(e)), None)
        or next((e for e in entries if e.get("file_path") == cpp), None)
        or next((e for e in entries if _now_singing(e)), None)
    )
    if current is None:
        return jsonify({"playing": False, "alternates": []})

    query = (current.get("song_artist") or "").strip()
    entry_id = current.get("id")
    if len(query) < 3:
        # Too short to search meaningfully (catalog FTS needs 3+ chars).
        return jsonify({
            "playing": True, "entry_id": entry_id, "song": query,
            "current_path": cpp, "alternates": [],
        })

    result = unified_search(
        query, current_app._get_current_object(), local_only=True)
    alternates = [r for r in result["local"] if r.get("path") != cpp]
    alternates.sort(key=lambda v: v.get("priority_rank", 9999))
    return jsonify({
        "playing": True,
        "entry_id": entry_id,
        "song": query,
        "current_path": cpp,
        "alternates": alternates,
    })


@routes_bp.route('/rotation/download-and-link', methods=['POST'])
def download_and_link_rotation():
    """Queue a download and link it to a rotation entry."""
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503

    data = request.get_json(force=True)
    source = data.get('source', '').strip()
    if not source:
        return jsonify({"error": "source is required"}), 400

    # Validate source-specific fields BEFORE creating any rotation entry
    if source == "divebar":
        file_id = data.get('file_id', '').strip()
        artist = (data.get('artist') or '').strip()
        title = (data.get('title') or '').strip()
        brand_code = (data.get('brand_code') or '').strip()
        fmt = (data.get('format') or '').strip()
        if not file_id:
            return jsonify({"error": "file_id is required for divebar"}), 400
    elif source == "youtube":
        youtube_url = data.get('youtube_url', '').strip()
        filename = data.get('filename', '').strip()
        if not youtube_url:
            return jsonify({"error": "youtube_url is required for youtube"}), 400
    else:
        return jsonify({"error": f"Unknown source: {source}"}), 400

    # A rotation target (an existing id, or a new singer) is required up-front, so
    # we reject a malformed request — keeping the missing-target 400 ahead of any
    # network work — BEFORE resolving the download or creating an entry. An id may
    # arrive as an int or a string; treat a blank/whitespace string as absent.
    _id = data.get('id')
    has_id = _id is not None and (not isinstance(_id, str) or _id.strip())
    if not has_id and not data.get('singers') and not (
            isinstance(data.get('singer'), str) and data['singer'].strip()):
        return jsonify({"error": "id or singer is required"}), 400

    app = current_app._get_current_object()

    # Dedup-skip: if we already have this exact media on disk, link it directly to
    # the (new or existing) rotation entry instead of downloading again.
    if source == "divebar":
        prospective = _prospective_media_id("divebar", file_id=file_id, brand_code=brand_code)
    else:
        prospective = _prospective_media_id("youtube", youtube_url=youtube_url)
    existing = _existing_media_for(app, prospective)
    if existing:
        entry_id, err = _resolve_or_create_rotation_entry_id(data, rotation)
        if err:
            return err
        # Link the file first; only mark complete once it's actually attached,
        # so a link failure can't leave an entry "complete" with no playable file.
        rotation.link_file(entry_id, existing["file_path"])
        rotation.set_download_status(entry_id, source, "complete", None)
        entry = rotation.store.get_entry(entry_id)
        entries = rotation.get_rotation()
        _decorate_rotation_entries(entries, rotation)
        return jsonify({"success": True, "deduped": True,
                        "entry": entry, "entries": entries})

    # Resolve the divebar download spec (single file, or a paired loose-CDG)
    # BEFORE creating a rotation entry, so a failure (no audio sibling / URL error)
    # can never leave an orphan entry behind.
    divebar_spec = None
    if source == "divebar":
        cfg = current_app.kj_config
        divebar_spec, err = _resolve_divebar_spec(
            file_id, artist, title, brand_code, fmt, cfg)
        if err:
            msg, status = err
            return jsonify({"error": msg}), status

    # Check queue capacity
    with app._download_lock:
        active = [i for i in app.download_queue['items'] if i['status'] in ('queued', 'downloading')]
        if len(active) >= 5:
            return jsonify({"error": "Download queue is full (max 5)"}), 409

    # Get or create rotation entry (only after all validations + spec resolution pass)
    entry_id, err = _resolve_or_create_rotation_entry_id(data, rotation)
    if err:
        return err

    from uuid import uuid4
    download_id = str(uuid4())

    try:
        if source == "divebar":
            queue_item = {
                'id': download_id,
                'status': 'queued',
                'error': None,
                'rotation_entry_id': entry_id,
                **divebar_spec,
            }
        else:  # youtube (already validated above)
            queue_item = {
                'id': download_id,
                'url': youtube_url,
                'title': filename,
                'source': 'youtube',
                'status': 'queued',
                'error': None,
                'rotation_entry_id': entry_id,
            }

        # Update rotation entry with download tracking FIRST so the worker's
        # sync helpers see the correct download_id when they run. Capture the
        # snapshot here so the response doesn't race with the worker's own
        # transitions once we dispatch it.
        rotation.set_download_status(entry_id, source, "queued", download_id)
        entry = rotation.store.get_entry(entry_id)
        entries = rotation.get_rotation()

        # Add to queue and start worker (one lock acquisition).
        with app._download_lock:
            app.download_queue['items'].append(queue_item)
            if not app.download_queue.get('worker_running'):
                app.download_queue['worker_running'] = True
                t = threading.Thread(target=_download_worker, args=(app,), daemon=True)
                t.start()

        _decorate_rotation_entries(entries, rotation)
        return jsonify({"success": True, "entry": entry, "entries": entries})

    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/make', methods=['POST'])
def make_rotation_entry():
    """Create a gen job and link it to a rotation entry."""
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503

    gen_client = getattr(current_app, 'gen_client', None)
    if gen_client is None:
        return jsonify({"error": "Gen API not configured"}), 503

    data = request.get_json(force=True)
    artist = data.get('artist', '').strip()
    title = data.get('title', '').strip()
    if not artist or not title:
        return jsonify({"error": "artist and title are required"}), 400

    # Get or create rotation entry
    entry_id, err = _resolve_or_create_rotation_entry_id(
        data, rotation, song_artist_fallback=f"{artist} - {title}"
    )
    if err:
        return err

    try:
        from gen_client import map_gen_status
        result = gen_client.create_job(artist, title)
        job_id = result.get("job_id")
        if not job_id:
            return jsonify({"error": "Gen API did not return a job_id"}), 502

        api_status = result.get("status", "pending")
        gen_status = map_gen_status(api_status)
        rotation.set_gen_status(entry_id, job_id, gen_status)

        entry = rotation.store.get_entry(entry_id)
        entries = rotation.get_rotation()
        _decorate_rotation_entries(entries, rotation)
        return jsonify({"success": True, "entry": entry, "entries": entries, "job_id": job_id})

    except Exception as e:
        return jsonify({"error": str(e)}), 500


@routes_bp.route('/rotation/gen-status', methods=['GET'])
def rotation_gen_status():
    """Return status of all active gen jobs for the current rotation."""
    rotation = current_app.rotation
    if not hasattr(current_app, 'rotation') or rotation is None:
        return jsonify({"error": "Rotation not configured"}), 503

    try:
        active = rotation.store.get_active_gen_entries()
        gen_entries = [
            {
                "entry_id": e["id"],
                "gen_job_id": e["gen_job_id"],
                "gen_status": e["gen_status"],
                "singer": e["singer"],
                "song_artist": e["song_artist"],
            }
            for e in active
        ]
        return jsonify({"gen_entries": gen_entries})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# --- Browser Mode routes ---

@routes_bp.route('/browser-mode/enable', methods=['POST'])
def browser_mode_enable():
    """Enable browser mode: stop VLC, switch PipeWire to HDMI, launch Chromium."""
    blocked = _check_sleep_mode()
    if blocked:
        return blocked
    global _browser_mode
    cfg = current_app.kj_config
    vlc = current_app.vlc
    chromium = getattr(current_app, 'chromium', None)

    if chromium is None:
        return jsonify({"error": "Chromium manager not available"}), 503

    url = (request.json or {}).get('url', '').strip() or 'https://youtube.com'

    # Stop VLC playback (both karaoke and filler)
    if vlc.enabled:
        log_message("Browser mode: stopping VLC instances...", cfg)
        vlc.fade_out_filler()
        vlc.ensure_filler_stopped()
        vlc.ensure_karaoke_released()
        vlc.karaoke_active = False
        vlc.current_playing_path = None

    # Determine browser audio device: use independent setting, or fall back to VLC's
    browser_audio = cfg.get('browser_audio_device', 'same')
    if browser_audio == 'same':
        audio_device = vlc.audio_device if vlc.enabled else cfg.get('default_audio_device', 'hdmiout')
    else:
        audio_device = browser_audio  # Direct PipeWire profile string
    success = chromium.launch(url, audio_device=audio_device)
    if not success:
        return jsonify({"error": "Failed to launch Chromium"}), 500

    _browser_mode = True

    # Persist last-used URL
    save_config_value('browser_mode_url', url)

    log_message(f"Browser mode enabled — Chromium at {url}", cfg)
    return jsonify({"success": True, "url": url})


@routes_bp.route('/browser-mode/navigate', methods=['POST'])
def browser_mode_navigate():
    """Navigate existing Chromium to a new URL without restarting."""
    blocked = _check_sleep_mode()
    if blocked:
        return blocked
    cfg = current_app.kj_config
    chromium = getattr(current_app, 'chromium', None)

    if chromium is None:
        return jsonify({"error": "Chromium manager not available"}), 503

    if not _browser_mode or not chromium.is_running():
        return jsonify({"error": "Browser mode not active"}), 409

    url = (request.json or {}).get('url', '').strip()
    if not url:
        return jsonify({"error": "url is required"}), 400

    success = chromium.navigate(url)
    if not success:
        # Fall back to full relaunch
        browser_audio = cfg.get('browser_audio_device', 'same')
        vlc = current_app.vlc
        if browser_audio == 'same':
            audio_device = vlc.audio_device if vlc.enabled else cfg.get('default_audio_device', 'hdmiout')
        else:
            audio_device = browser_audio
        success = chromium.launch(url, audio_device=audio_device)
        if not success:
            return jsonify({"error": "Failed to navigate"}), 500

    save_config_value('browser_mode_url', url)
    return jsonify({"success": True, "url": url})


@routes_bp.route('/browser-mode/disable', methods=['POST'])
def browser_mode_disable():
    """Disable browser mode: kill Chromium, reset PipeWire, restart VLC."""
    global _browser_mode
    cfg = current_app.kj_config
    vlc = current_app.vlc
    chromium = getattr(current_app, 'chromium', None)

    if chromium is None:
        return jsonify({"error": "Chromium manager not available"}), 503

    # Kill Chromium (handles PipeWire reset internally)
    chromium.kill()
    _browser_mode = False

    # Restart VLC instances (skip if sleep mode is active)
    sleep_mgr = getattr(current_app, 'sleep_manager', None)
    if sleep_mgr and sleep_mgr.is_sleeping():
        log_message("Browser mode disabled — skipping VLC restart (sleep mode active).", cfg)
    elif vlc.enabled:
        log_message("Browser mode disabled — restarting VLC instances...", cfg)
        vlc.restart_instances()

    log_message("Browser mode disabled — back to VLC.", cfg)
    return jsonify({"success": True})


# ---------------------------------------------------------------------------
# Public singer request form — admin side
# ---------------------------------------------------------------------------

def _format_song_text(artist, title):
    artist = (artist or "").strip()
    title = (title or "").strip()
    if artist and title:
        return f"{title} - {artist}"
    return title or artist


def _pick_version_from_kj_pick(req, index):
    """Translate a ``kj_pick`` request + picked index into concrete source_* fields.

    Returns ``(source_type, source_ref, source_meta_dict_or_None)`` ready to be
    written back into the request row via ``SingStore.update_request_source``.

    Raises ``ValueError`` for a missing / out-of-range index so the approval
    route can return a 400 instead of 500 — the admin UI should always pass a
    valid index, but a cURL caller could trip this.
    """
    meta_raw = req.get("source_meta")
    if not meta_raw:
        raise ValueError("request has no source_meta — not a kj_pick?")
    try:
        meta = meta_raw if isinstance(meta_raw, dict) else json.loads(meta_raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"source_meta is not valid JSON: {exc}") from exc
    versions = meta.get("versions") or []
    if index is None:
        raise ValueError("version_index required for kj_pick requests")
    try:
        index = int(index)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"version_index must be an integer: {exc}") from exc
    if not (0 <= index < len(versions)):
        raise ValueError(
            f"version_index out of range (got {index}, have {len(versions)} versions)"
        )
    v = versions[index]
    src = v.get("source")
    if src == "local":
        local = v.get("local") or {}
        path = local.get("path")
        if not path:
            raise ValueError("picked local version has no path")
        return ("local", path, None)
    if src == "kn":
        kn = v.get("kn") or {}
        divebar_info = kn.get("divebar") or {}
        file_id = divebar_info.get("file_id")
        if file_id:
            return (
                "divebar",
                file_id,
                {
                    "brand_code": kn.get("brand_code"),
                    "disc_id": divebar_info.get("drive_path"),
                },
            )
        youtube_url = kn.get("youtube_url")
        if not youtube_url:
            raise ValueError("picked KN version has neither divebar nor youtube_url")
        return ("youtube", youtube_url, {"brand_code": kn.get("brand_code")})
    raise ValueError(f"unknown version source: {src!r}")


def _preserve_versions_meta(req, src_meta):
    """Merge the kj_pick ``versions`` snapshot into a freshly-bound source_meta.

    Binding a kj_pick request rewrites ``source_meta`` to the picked version's
    meta, which would drop the ``versions[]`` snapshot the download worker needs
    to auto-fall-back if that version turns out to be an unavailable video.
    Re-attach it (no-op when the request carried no snapshot).
    """
    meta_raw = req.get("source_meta")
    try:
        meta = meta_raw if isinstance(meta_raw, dict) else json.loads(meta_raw or "{}")
    except (TypeError, ValueError):
        return src_meta
    versions = meta.get("versions")
    if not versions:
        return src_meta
    merged = dict(src_meta or {})
    merged["versions"] = versions
    return merged


def _ranked_version_indices(versions, cfg):
    """Return version indices ordered best-first by priority_rank.

    Mirrors the admin picker's ranking (static/app.js): annotate every version
    with priority_rank, then order by lowest rank. Re-annotating here (rather
    than trusting the stored order) keeps auto-pick consistent with the admin
    UI even for legacy snapshots written before priority_rank existed. Ties
    keep their original (search-time) order via Python's stable sort.
    """
    if not versions:
        return []
    try:
        version_priority.annotate_versions(versions, cfg, shape="kj_pick")
    except Exception:  # pragma: no cover - defensive; fall back to stored order
        pass

    def rank_of(i):
        r = versions[i].get("priority_rank")
        # A variant (short cut, parody, live…) is never the auto-pick while a
        # regular version exists: a Simlish download filed under the plain
        # song must not be what one-tap Request / auto-approve plays.
        # priority_rank itself is unchanged.
        return (bool(versions[i].get("variant")),
                r if isinstance(r, (int, float)) else 9999)

    return sorted(range(len(versions)), key=rank_of)


def resolve_kj_pick_best(app, req, cfg):
    """Auto-bind a ``kj_pick`` request to a playable version.

    Walks the snapshot best-first (same order the admin picker marks ⭐ BEST)
    and binds the FIRST version that resolves to a concrete source_type/ref,
    rewriting the request row via ``update_request_source``. Even a snapshot
    with no "good" (branded) versions still auto-binds — a guest KJ should
    never be stuck approving; any playable option beats a pending request.
    Raises ``ValueError`` only when NOTHING in the snapshot can be resolved.
    """
    store = app.sing_store
    meta_raw = req.get("source_meta")
    try:
        meta = meta_raw if isinstance(meta_raw, dict) else json.loads(meta_raw or "{}")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"source_meta is not valid JSON: {exc}") from exc
    versions = meta.get("versions") or []
    ranked = _ranked_version_indices(versions, cfg)
    if not ranked:
        raise ValueError("kj_pick snapshot has no versions to auto-pick")
    if _youtube_breaker_open(app):
        # YouTube is down tonight: any local/Divebar version beats the best
        # YouTube one (stable sort keeps rank order within each group).
        ranked.sort(key=lambda i: youtube_breaker.is_youtube_only(versions[i]))
    last_err = None
    for idx in ranked:
        try:
            src_type, src_ref, src_meta = _pick_version_from_kj_pick(req, idx)
        except ValueError as exc:
            last_err = exc   # malformed version — try the next-best one
            continue
        src_meta = _preserve_versions_meta(req, src_meta)
        return store.update_request_source(req["id"], src_type, src_ref, src_meta)
    raise ValueError(f"no resolvable version in kj_pick snapshot: {last_err}")


def apply_confirmed_tip(app, req):
    """Apply a KJ-confirmed tip claim to the rotation.

    Hearts (``paid`` flag) every active entry the singer appears in — same
    name semantics as ``set_singer_priority_bias`` (primary ``singer`` field
    or a ``singers_json`` member). At/above ``sing_tip_priority_threshold``
    (default $20) also applies the singer-level +1 priority bump, identical
    to the KJ rotation view's bump-up button. A tipper with no entries yet is
    a no-op — the KJ can heart manually once they request a song.
    """
    rotation = app.rotation
    if rotation is None:
        raise RuntimeError("Rotation not configured")
    meta_raw = req.get("source_meta")
    try:
        meta = meta_raw if isinstance(meta_raw, dict) else json.loads(meta_raw or "{}")
    except (TypeError, ValueError):
        meta = {}
    try:
        amount = float(meta.get("amount") or 0)
    except (TypeError, ValueError):
        amount = 0.0
    name = req["singer_name"]

    for entry in rotation.get_rotation():
        if (entry.get("status") or "").lower() == "done":
            continue
        raw = entry.get("singers_json")
        members = None
        if raw:
            try:
                members = json.loads(raw) if isinstance(raw, str) else raw
            except (ValueError, TypeError):
                members = None
        if name in (members or [entry.get("singer")]):
            rotation.set_paid(entry["id"], True)

    # Effective threshold comes from the same modal-editable settings the
    # singer UI shows ("$20+ gets you bumped") — never a diverging value.
    from sing import _tip_settings
    settings = _tip_settings(getattr(app, "kj_config", None),
                             getattr(app, "sing_store", None))
    try:
        threshold = float(settings["threshold"])
    except (TypeError, ValueError):
        threshold = 20.0
    if amount >= threshold:
        rotation.set_singer_priority_bias(name, 1)
        return True   # caller re-weaves so the bump is visible immediately
    return False


def apply_reorder_request(app, req):
    """Apply a pending ``reorder`` meta-request to the rotation.

    Moves the singer's own entries into their requested order within the slots
    they currently occupy. Shared by the admin approval route and the public
    auto-approve path. Raises on failure so callers decide whether to keep the
    request pending.
    """
    rotation = app.rotation
    meta = req.get("source_meta")
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except (TypeError, ValueError):
            meta = {}
    ordered = (meta or {}).get("ordered_entry_ids") or []
    # Target slots = the current positions of these entries, ascending.
    target_positions = sorted(
        e["position"]
        for e in (rotation.store.get_entry(eid) for eid in ordered)
        if e is not None
    )
    # Fill ascending target slots in the requested order.
    for eid in ordered:
        if not target_positions:
            break
        if rotation.store.get_entry(eid) is not None:
            rotation.move_entry(eid, target_positions.pop(0))


def _build_sing_fallback_candidates(req, current_url, current_meta, cfg):
    """Ranked YouTube fallback candidates for a sing request — current attempt first.

    Reads the ``versions`` snapshot the client rides along in ``source_meta``,
    ranks it best-first (the same order the admin picker uses), and keeps the
    distinct downloadable YouTube URLs. v1 falls back across YouTube-type
    versions only; cross-source (local/divebar) fallback is a documented
    follow-up (see the design doc). Always returns at least the current attempt.
    """
    # Dedup on the canonical video id, not the raw URL: youtu.be/X and
    # youtube.com/watch?v=X are the same (dead) video and must not each burn a
    # candidate slot. Fall back to the raw URL when no id is derivable.
    def _key(url):
        return youtube_id_from_url(url) or url

    candidates = [{
        "url": current_url,
        "source_type": "youtube",
        "source_meta": current_meta,
    }]
    seen = {_key(current_url)}
    meta_raw = req.get("source_meta")
    try:
        meta = meta_raw if isinstance(meta_raw, dict) else json.loads(meta_raw or "{}")
    except (TypeError, ValueError):
        return candidates
    versions = meta.get("versions") or []
    for idx in _ranked_version_indices(versions, cfg):
        try:
            src_type, src_ref, src_meta = _pick_version_from_kj_pick(req, idx)
        except ValueError:
            continue  # malformed version snapshot entry — skip it
        if src_type != "youtube" or not src_ref or _key(src_ref) in seen:
            continue
        candidates.append({
            "url": src_ref, "source_type": "youtube", "source_meta": src_meta,
        })
        seen.add(_key(src_ref))
    return candidates


def _attempt_sing_fallback(app, item):
    """On a failed sing-request download, retry (transient) or advance (unavailable).

    Returns ``True`` when the item was re-queued — either the same candidate
    (transient blip, bounded retries) or the next candidate (definitively
    unavailable) — so the worker should ``continue``. Returns ``False`` when
    resolution is exhausted and the entry should surface as a terminal ❌ for
    the KJ. See ``sing_resolve`` for the classification/cap logic.
    """
    reason = getattr(app.media, "_last_error", None) or ""
    kind = sing_resolve.classify_error(reason)
    candidates = item.get("candidates") or []
    idx = item.get("candidate_index", 0)

    # Transient blip → retry the SAME candidate a bounded number of times. The
    # worker is single-threaded, so we re-queue (back of line) rather than sleep.
    if kind == sing_resolve.TRANSIENT:
        attempts = item.get("transient_attempts", 0)
        if attempts < sing_resolve.MAX_TRANSIENT_RETRIES:
            with app._download_lock:
                item["transient_attempts"] = attempts + 1
                item["status"] = "queued"
            log_message(
                f"Sing fallback: transient error on candidate {idx}, retry "
                f"{attempts + 1}/{sing_resolve.MAX_TRANSIENT_RETRIES} — {reason}",
                app.kj_config)
            return True
        # Still failing after its retries: yt-dlp itself is in trouble, not
        # this one video → stop offering YouTube to singers for now, and swap
        # this pick to a local/Divebar version when there is one.
        breaker = _youtube_breaker(app)
        if breaker is not None:
            breaker.trip(reason, item.get("url"))
            if _non_youtube_choice(app, item) is not None:
                return False  # worker does the cross-source swap
        # no other source → fall through and advance to the next candidate

    tried = list(range(idx + 1))
    nxt = sing_resolve.next_candidate_index(len(candidates), tried)
    if nxt is None:
        log_message(
            f"Sing fallback: no playable candidate left for request "
            f"{item.get('request_id')} — {reason}", app.kj_config)
        return False
    cand = candidates[nxt]
    with app._download_lock:
        item["url"] = cand["url"]
        item["candidate_index"] = nxt
        item["transient_attempts"] = 0
        item["status"] = "queued"
        item["error"] = None
    try:
        # Keep the versions[] snapshot: a later cross-source swap needs it.
        req_row = app.sing_store.get_request(item["request_id"]) or {}
        app.sing_store.update_request_source(
            item["request_id"], cand.get("source_type", "youtube"),
            cand["url"], _preserve_versions_meta(req_row, cand.get("source_meta")))
    except Exception:
        app.logger.exception("Sing fallback: update_request_source failed")
    log_message(
        f"Sing fallback: candidate {idx} unavailable, advancing to candidate "
        f"{nxt} for request {item.get('request_id')} — {reason}", app.kj_config)
    return True


_REQUEUED = "requeued"


def _youtube_breaker(app):
    return getattr(app, "youtube_breaker", None)


def _youtube_breaker_open(app):
    breaker = _youtube_breaker(app)
    return breaker is not None and breaker.is_open()


def _non_youtube_choice(app, item_or_req):
    """Best local/Divebar version in a sing request's ``versions[]`` snapshot.

    Accepts a queue item (looks its request up) or a request row. Returns
    ``(req, source_type, source_ref, source_meta)`` or ``None``.
    """
    req = item_or_req
    if "request_id" in item_or_req:
        try:
            req = app.sing_store.get_request(item_or_req["request_id"])
        except Exception:
            req = None
    if not req:
        return None
    try:
        meta_raw = req.get("source_meta")
        meta = meta_raw if isinstance(meta_raw, dict) else json.loads(meta_raw or "{}")
    except (TypeError, ValueError):
        return None
    versions = meta.get("versions") or []
    for idx in _ranked_version_indices(versions, app.kj_config):
        try:
            src_type, src_ref, src_meta = _pick_version_from_kj_pick(req, idx)
        except ValueError:
            continue
        if src_type == "local" and src_ref and os.path.exists(src_ref):
            return req, src_type, src_ref, src_meta
        if src_type == "divebar" and src_ref:
            return req, src_type, src_ref, src_meta
    return None


def _attempt_cross_source_fallback(app, item):
    """Swap a sing request whose YouTube pick can't be fetched to local/Divebar.

    Returns a file path (an on-box copy: the worker completes the item with
    it), ``_REQUEUED`` (the item now downloads the Divebar version), or
    ``None`` (no other source — tried once per item). Fails closed: it runs
    on the download worker thread, and an exception there would stop every
    later download.
    """
    if item.get("cross_source_tried"):
        return None
    item["cross_source_tried"] = True
    try:
        with app.app_context():   # _resolve_divebar_spec reads current_app
            return _cross_source_swap(app, item)
    except Exception:
        app.logger.exception("Cross-source fallback failed")
        return None


def _cross_source_swap(app, item):
    choice = _non_youtube_choice(app, item)
    if choice is None:
        return None
    req, src_type, src_ref, src_meta = choice
    spec = None
    path = src_ref if src_type == "local" else None
    if src_type == "divebar":
        brand_code = (src_meta or {}).get("brand_code") or ""
        existing = _existing_media_for(app, _prospective_media_id(
            "divebar", file_id=src_ref, brand_code=brand_code))
        if existing:
            path = existing["file_path"]
        else:
            spec, err = _resolve_divebar_spec(
                src_ref, req.get("song_artist"), req.get("song_title"),
                brand_code, (src_meta or {}).get("format"), app.kj_config)
            if err:
                return None
    try:
        app.sing_store.update_request_source(
            req["id"], src_type, src_ref, _preserve_versions_meta(req, src_meta))
    except Exception:
        app.logger.exception("Cross-source fallback: update_request_source failed")
    log_message(
        f"Sing fallback: YouTube pick for request {req['id']} unavailable, "
        f"switched to {src_type} version {src_ref}", app.kj_config)
    item["cross_source"] = True
    if path:
        return path
    with app._download_lock:
        for key in ("candidates", "candidate_index", "transient_attempts"):
            item.pop(key, None)
        item.update(spec)
        item.update(status="queued", error=None)
    _sync_rotation_download(app, item)
    return _REQUEUED


def _notify_sing_outcome(app, item, decision):
    """Best-effort Web Push to the singer about a terminal fallback outcome."""
    dispatcher = getattr(app, "push_dispatcher", None)
    if dispatcher is None:
        return
    try:
        req = app.sing_store.get_request(item["request_id"])
        if req:
            dispatcher.notify_request_decision(item["request_id"], decision, req)
    except Exception:
        app.logger.exception("Sing fallback: notify failed")


def approve_sing_request(app, req, skip_download=False):
    """Dispatch approval of a sing request; create/link a rotation entry.

    Called from the admin /rotation/requests/<id>/approve route and from the
    auto-approve path in sing_bp.submit. Returns the rotation entry_id.

    ``skip_download``: only meaningful for download-style sources
    (divebar/youtube/kn). When True, create the rotation entry without
    queuing a download — the KJ will use the rotation 🔗 link button to
    attach a proper file (used when a pasted YouTube URL turns out not to
    be a karaoke version, but the singer should still be added to rotation).
    """
    rotation = getattr(app, 'rotation', None)
    if rotation is None:
        raise RuntimeError("Rotation not configured")

    singer = req["singer_name"]
    song_text = _format_song_text(req.get("song_artist"), req.get("song_title"))
    source_type = req["source_type"]
    source_ref = req.get("source_ref")

    # Build the multi-singer list, primary first, when partners are attached.
    # Passing None keeps the existing solo-entry behaviour (no singers_json).
    partners = req.get("additional_singers") or []
    partner_names = [p["name"] for p in partners if p.get("name")]
    singers_list = ([singer] + partner_names) if partner_names else None

    if source_type == "local":
        entry = rotation.add_entry(
            singer, song_text, file_path=source_ref or None,
            singers=singers_list,
        )
        return entry["id"]

    if source_type in ("divebar", "youtube", "kn"):
        if skip_download:
            # Unlinked entry — KJ will use the rotation 🔗 link button to
            # attach the file once they've found a proper karaoke version.
            entry = rotation.add_entry(singer, song_text, singers=singers_list)
            return entry["id"]
        # Resolve the download URL FIRST so we don't leave an orphan
        # rotation entry behind when upstream validation fails.
        from uuid import uuid4
        download_id = str(uuid4())
        divebar_spec = None
        if source_type == "divebar":
            # source_meta carries brand_code when this came via kj_pick;
            # direct singer-divebar picks won't have it.
            meta_raw = req.get("source_meta")
            if isinstance(meta_raw, str):
                try:
                    meta = json.loads(meta_raw)
                except (TypeError, ValueError):
                    meta = {}
            elif isinstance(meta_raw, dict):
                meta = meta_raw
            else:
                meta = {}
            brand_code = meta.get("brand_code") or ""
            if not source_ref:
                raise RuntimeError("source_ref (Divebar file_id) required")
            # Dedup-skip: link an already-downloaded copy instead of re-fetching.
            existing = _existing_media_for(app, _prospective_media_id(
                "divebar", file_id=source_ref, brand_code=brand_code))
            if existing:
                entry = rotation.add_entry(
                    singer, song_text or _song_text_from_media(existing),
                    singers=singers_list)
                rotation.link_file(entry["id"], existing["file_path"])
                rotation.set_download_status(entry["id"], "divebar", "complete", None)
                return entry["id"]
            # Resolve the spec (pairing a loose CDG with its audio) before
            # creating the rotation entry, so an unusable version fails cleanly
            # without leaving an orphan entry behind.
            divebar_spec, err = _resolve_divebar_spec(
                source_ref, req.get("song_artist"), req.get("song_title"),
                brand_code, meta.get("format"), app.kj_config)
            if err:
                raise RuntimeError(err[0])
            queue_src = "divebar"
        else:
            # youtube / kn — source_ref is a YouTube URL
            if not source_ref:
                raise RuntimeError("source_ref (YouTube URL) required")
            queue_src = "youtube"
            queue_url = source_ref
            title = song_text or (req.get("song_title") or "")
            # Dedup-skip: link an already-downloaded copy instead of re-fetching.
            existing = _existing_media_for(app, _prospective_media_id(
                "youtube", youtube_url=source_ref))
            if existing:
                entry = rotation.add_entry(
                    singer, song_text or _song_text_from_media(existing),
                    singers=singers_list)
                rotation.link_file(entry["id"], existing["file_path"])
                rotation.set_download_status(entry["id"], "youtube", "complete", None)
                return entry["id"]

        entry = rotation.add_entry(singer, song_text, singers=singers_list)
        if divebar_spec is not None:
            queue_item = {
                "id": download_id,
                "status": "queued",
                "error": None,
                "rotation_entry_id": entry["id"],
                **divebar_spec,
            }
        else:
            queue_item = {
                "id": download_id,
                "url": queue_url,
                "title": title,
                "source": queue_src,
                "source_detail": None,
                "status": "queued",
                "error": None,
                "rotation_entry_id": entry["id"],
                # Auto-fallback: if this YouTube download turns out to be an
                # unavailable video, the worker advances through these ranked
                # candidates instead of dead-ending at ❌.
                "request_id": req["id"],
                "candidates": _build_sing_fallback_candidates(
                    req, queue_url, None, app.kj_config),
                "candidate_index": 0,
                "transient_attempts": 0,
            }
        rotation.set_download_status(
            entry["id"], queue_src, "queued", download_id
        )
        with app._download_lock:
            app.download_queue["items"].append(queue_item)
            if not app.download_queue.get("worker_running"):
                app.download_queue["worker_running"] = True
                threading.Thread(
                    target=_download_worker, args=(app,), daemon=True
                ).start()
        return entry["id"]

    if source_type == "make":
        gen_client = getattr(app, "gen_client", None)
        if gen_client is None:
            raise RuntimeError("Gen API not configured")
        # Queue the singer immediately, then *try* to start generation. Approval
        # must always succeed (so the request leaves the pending list and can
        # never be double-submitted): when gen can't start the job — transient
        # no-results, expired distribution creds, etc. — we keep the rotation
        # entry but leave it UNLINKED with a "Being Made (!)" status so the KJ
        # can start generation later via the rotation row's make button. Gen's
        # search endpoint creates its job *before* the flaky search runs, so a
        # raise here used to leave the request stuck pending AND spawn a fresh
        # gen job on every re-click — this avoids both.
        from gen_client import map_gen_status
        import make_jobs
        entry = rotation.add_entry(singer, song_text, singers=singers_list)
        # Not singable until gen delivers the video: "Being Made (!)" keeps it
        # pinned below ready songs (Auto Order) until the GenPoller links the
        # finished file and flips it to "Waiting".
        try:
            rotation.mark_being_made(entry["id"])
        except Exception:
            app.logger.exception(
                "Failed to set 'Being Made (!)' status on entry %s", entry["id"],
            )
        # Singer make requests start their gen job at submit time — attach that
        # job rather than creating a duplicate.
        if make_jobs.attach_on_approve(app, req, entry["id"]):
            return entry["id"]
        job_id = None
        try:
            result = gen_client.create_job(
                req.get("song_artist", ""), req.get("song_title", "")
            )
            job_id = result.get("job_id")
            if not job_id:
                raise RuntimeError("Gen API did not return a job_id")
        except Exception as exc:
            app.logger.warning(
                "Make-approval: gen job did not start for entry %s (%s) — "
                "leaving it unlinked as 'Being Made (!)': %s",
                entry["id"], song_text, exc,
            )
            return entry["id"]

        # Gen job created — link it. The job is real even if this local write
        # fails, so never treat a set_gen_status error as a make failure (that
        # would risk a duplicate job when the KJ re-makes the row).
        try:
            rotation.set_gen_status(
                entry["id"], job_id,
                map_gen_status(result.get("status", "pending")),
            )
        except Exception:
            app.logger.exception(
                "Make-approval: gen job %s created but linking it to entry %s "
                "failed", job_id, entry["id"],
            )
        return entry["id"]

    raise ValueError(f"Unknown source_type: {source_type}")


def _require_sing_store():
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return None, (jsonify({"error": "Sing store not configured"}), 503)
    return store, None


@routes_bp.route('/rotation/requests', methods=['GET'])
def list_sing_requests():
    """List pending/approved/rejected sing requests."""
    store, err = _require_sing_store()
    if err:
        return err
    status = request.args.get('status') or None
    limit = request.args.get('limit', type=int)
    # Project out edit_token — it's a per-request cancel secret for the
    # singer's device only. The admin host is unauthenticated on the LAN
    # (http://nomadpc.local), so it must never appear in this list.
    requests = [
        {**{k: v for k, v in r.items() if k != "edit_token"},
         # Server-side so the panel and the approve guard agree on staleness.
         "auto_in_progress": auto_approve_in_progress(r)}
        for r in store.list_requests(status=status, limit=limit)
    ]
    return jsonify({
        "requests": requests,
        "counts": store.count_by_status(),
    })


@routes_bp.route('/rotation/requests/config', methods=['GET'])
def get_sing_config():
    """Return current token, enabled / auto-approve flags, and URLs."""
    store, err = _require_sing_store()
    if err:
        return err
    cfg = current_app.kj_config
    token = store.ensure_token()
    from sing import get_event_url
    import sms as sms_mod
    sms_cfg = getattr(current_app, "sms_config", {}) or {}
    return jsonify({
        "token": token,
        "enabled": store.is_enabled(),
        "auto_approve": store.is_auto_approve(),
        "accept_make_requests": store.is_accepting_make_requests(),
        "auto_sms_next": store.is_auto_sms_next(),
        "auto_reorder": store.is_auto_reorder(),
        "simple_mode": store.is_simple_mode(),
        "public_url": get_event_url(cfg, token, scope="public"),
        "local_url": get_event_url(cfg, token, scope="local"),
        "pending_count": store.count_pending(),
        # SMS config — template defaults to in-code value if KJ hasn't set one.
        "sms_enabled": bool(sms_cfg.get("api_key") and sms_cfg.get("from_number")),
        "sms_template": store.get_sms_template() or sms_mod.DEFAULT_TEMPLATE,
        "sms_template_is_custom": store.get_sms_template() is not None,
        "sms_default_region": store.get_sms_default_region(),
        "sms_from_number": sms_cfg.get("from_number") or None,
        # Tip settings — effective values (modal > config.json > defaults) so
        # the Public Request Form modal shows what singers actually see.
        "tip_settings": _effective_tip_settings(store),
        # Footer message + toggled venue notices shown under every singer screen.
        "footer_settings": store.get_footer_settings(),
    })


def _effective_tip_settings(store):
    from sing import _tip_settings, _tips_enabled
    settings = _tip_settings(current_app.kj_config, store)
    return {**settings, "enabled": _tips_enabled(settings)}


@routes_bp.route('/rotation/requests/config', methods=['POST'])
def update_sing_config():
    """Regenerate the token, toggle enabled / auto-approve."""
    store, err = _require_sing_store()
    if err:
        return err
    data = request.get_json(force=True, silent=True) or {}
    changed = {}

    def _on_token_changed(new_token):
        """Side effects shared by regenerate and explicit set: overlay URLs
        and push-sub cleanup must follow the new token."""
        try:
            from sing import get_event_url, sync_event_url_overlays
            url = get_event_url(current_app.kj_config, new_token, scope="public")
            sync_event_url_overlays(current_app.overlay_manager, url)
        except Exception:
            pass
        try:
            store.cleanup_stale_push_subscriptions(current_token=new_token)
        except Exception:
            current_app.logger.exception("push subscription cleanup failed")

    if data.get("regenerate"):
        new_token = store.regenerate_token()
        changed["token"] = new_token
        _on_token_changed(new_token)
    elif "token" in data and data["token"] is not None:
        # Explicit set — the KJ pinned a memorable 4-digit code (e.g. 2121)
        # and wants the printed QR to keep working across archives. Validation
        # mirrors regenerate's invariant (4 digits) so /sing keeps working.
        try:
            new_token = store.set_token(str(data["token"]).strip())
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        changed["token"] = new_token
        _on_token_changed(new_token)

    if "enabled" in data:
        store.set_enabled(bool(data["enabled"]))
        changed["enabled"] = bool(data["enabled"])

    if "auto_approve" in data:
        store.set_auto_approve(bool(data["auto_approve"]))
        changed["auto_approve"] = bool(data["auto_approve"])

    if "accept_make_requests" in data:
        store.set_accepting_make_requests(bool(data["accept_make_requests"]))
        changed["accept_make_requests"] = bool(data["accept_make_requests"])

    if "auto_sms_next" in data:
        # Require a real JSON boolean — bool("false") is True, so a sloppy
        # client must not be able to silently switch on automatic texting.
        if not isinstance(data["auto_sms_next"], bool):
            return jsonify({"error": "auto_sms_next must be a boolean"}), 400
        store.set_auto_sms_next(data["auto_sms_next"])
        changed["auto_sms_next"] = data["auto_sms_next"]

    if "auto_reorder" in data:
        # Require a real JSON boolean (bool("false") is True) so a sloppy client
        # can't silently switch on automatic reordering of a live rotation.
        if not isinstance(data["auto_reorder"], bool):
            return jsonify({"error": "auto_reorder must be a boolean"}), 400
        store.set_auto_reorder(data["auto_reorder"])
        changed["auto_reorder"] = data["auto_reorder"]

    if "simple_mode" in data:
        store.set_simple_mode(bool(data["simple_mode"]))
        changed["simple_mode"] = bool(data["simple_mode"])

    # ``sms_template`` is included on the same POST so the modal can save
    # everything in one call. Passing ``None`` clears the override and the
    # in-code default takes over.
    if "sms_template" in data:
        try:
            store.set_sms_template(data["sms_template"])
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        changed["sms_template"] = data["sms_template"]

    if "sms_default_region" in data and data["sms_default_region"] is not None:
        try:
            store.set_sms_default_region(data["sms_default_region"])
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        changed["sms_default_region"] = data["sms_default_region"]

    if "tip_settings" in data:
        try:
            store.set_tip_settings(data["tip_settings"])
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        changed["tip_settings"] = _effective_tip_settings(store)

    if "footer_settings" in data:
        try:
            changed["footer_settings"] = store.set_footer_settings(data["footer_settings"])
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    return jsonify({"success": True, "changed": changed})


@routes_bp.route('/rotation/requests/qr.svg', methods=['GET'])
def sing_qr_svg():
    """Return an SVG QR code pointing at the event URL."""
    store, err = _require_sing_store()
    if err:
        return err
    scope = request.args.get('scope', 'public')
    if scope not in ('public', 'local'):
        return jsonify({"error": "scope must be 'public' or 'local'"}), 400
    token = store.ensure_token()
    from sing import get_event_url
    url = get_event_url(current_app.kj_config, token, scope=scope)
    try:
        import qrcode
        from qrcode.image.svg import SvgPathImage
        from sing import qr_data
        img = qrcode.make(qr_data(url), image_factory=SvgPathImage, box_size=10, border=2)
        from io import BytesIO
        buf = BytesIO()
        img.save(buf)
        return Response(buf.getvalue(), mimetype='image/svg+xml')
    except Exception as exc:
        return jsonify({"error": f"QR generation failed: {exc}"}), 500


@routes_bp.route('/rotation/requests/<int:req_id>/approve', methods=['POST'])
def approve_sing_request_route(req_id):
    store, err = _require_sing_store()
    if err:
        return err
    req = store.get_request(req_id)
    if req is None:
        return jsonify({"error": "Request not found"}), 404
    if req["status"] != "pending":
        return jsonify({"error": f"Request is already {req['status']}"}), 409
    # Claim the row atomically so an in-flight auto-approve (or a double-click)
    # can't add the same song twice. Afterwards a still-pending row goes back
    # to whatever "Needs you" state it showed before the click.
    prev_status, prev_error = req.get("auto_status"), req.get("auto_error")
    if prev_status == "in_progress":
        prev_status, prev_error = None, None   # stale claim being taken over
    if not store.claim_approval(req_id, AUTO_APPROVE_STALE_S):
        return jsonify({"error": "This request is being added automatically"}), 409
    try:
        return _approve_claimed_request(store, req_id, req)
    finally:
        after = store.get_request(req_id) or {}
        if after.get("status") == "pending":
            store.set_auto_status(req_id, prev_status, prev_error)
        elif after.get("auto_status") == "in_progress":
            store.set_auto_status(req_id, None)


def _approve_claimed_request(store, req_id, req):
    """Body of the KJ approve route, run while holding the approval claim."""
    # Tip claim: not a song — confirming means "the money arrived". Hearts the
    # singer's active entries and, at/above the configured threshold, applies
    # the same singer-level +1 bump as the rotation view's bump-up button.
    if req["source_type"] == "tip":
        try:
            bumped = apply_confirmed_tip(current_app._get_current_object(), req)
            store.mark_approved(req_id, linked_entry_id=None)
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
        # No push-notify: the "your song was approved" template doesn't fit.
        if bumped:
            # Mirror the rotation bump-up button: re-weave NOW so the paid
            # bump is visible even with auto-reorder off (maybe_auto_reorder
            # would silently no-op there).
            try:
                run_auto_order(current_app._get_current_object(), checkpoint=True)
            except Exception:
                current_app.logger.exception("post-tip auto-order failed")
        return jsonify({"success": True, "request": store.get_request(req_id), "entry_id": None})

    # Reorder request: not a song — apply the singer's requested order to their
    # own entries within the slots they currently occupy, then mark approved.
    if req["source_type"] == "reorder":
        try:
            apply_reorder_request(current_app._get_current_object(), req)
            store.mark_approved(req_id, linked_entry_id=None)
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
        # No push-notify: a reorder is a meta-request, not a song decision, so
        # the singer-facing "your song was approved" notification doesn't apply.
        return jsonify({"success": True, "request": store.get_request(req_id), "entry_id": None})

    body = request.get_json(silent=True) or {}
    skip_download = bool(body.get("skip_download"))

    # kj_pick: the singer deferred version selection — the admin's approval
    # body must carry version_index so we can rewrite the row to a concrete
    # source_type/ref before approve_sing_request sees it.
    if req["source_type"] == "kj_pick":
        version_index = body.get("version_index")
        if version_index is None:
            return jsonify({
                "error": "version_index required for kj_pick requests"
            }), 400
        try:
            src_type, src_ref, src_meta = _pick_version_from_kj_pick(
                req, version_index
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        src_meta = _preserve_versions_meta(req, src_meta)
        req = store.update_request_source(req_id, src_type, src_ref, src_meta)

    try:
        entry_id = approve_sing_request(
            current_app._get_current_object(), req, skip_download=skip_download
        )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500
    store.mark_approved(req_id, linked_entry_id=entry_id)

    # Supersede: this request replaces an approved one (singer edited the song).
    apply_supersede(current_app._get_current_object(), req, entry_id)

    # Fire push notification for approval (non-critical — never block on failure)
    dispatcher = getattr(current_app.rotation, "push_dispatcher", None)
    if dispatcher is not None:
        try:
            dispatcher.notify_request_decision(req_id, "approved", req)
        except Exception:
            current_app.logger.exception("approve push notify failed")
    # Auto-reorder if enabled (best-effort — must not fail the approval).
    maybe_auto_reorder(current_app._get_current_object())
    return jsonify({
        "success": True,
        "request": store.get_request(req_id),
        "entry_id": entry_id,
    })


# An auto-approve normally finishes in a few seconds (Divebar resolves can take
# ~10). Past this, assume the worker died mid-approve (e.g. a deploy restart)
# and hand the request back to the KJ.
AUTO_APPROVE_STALE_S = 120


def auto_approve_in_progress(req):
    """True while the server is still auto-adding ``req`` (not stale)."""
    if (req or {}).get("auto_status") != "in_progress":
        return False
    from datetime import datetime
    started = req.get("auto_started_at") or req.get("created_at")
    try:
        age = (datetime.now() - datetime.fromisoformat(started)).total_seconds()
    except (TypeError, ValueError):
        return False
    return age < AUTO_APPROVE_STALE_S


def apply_supersede(app, req, entry_id):
    """Finish approving a singer's song change: the new entry takes over the
    original entry's slot, the original entry is removed and its request is
    cancelled. No-op when ``req`` doesn't supersede anything.

    Best-effort: the new entry is already added + approved, so a failure here
    must not fail the (successful) approval — log and move on rather than
    leave the request half-processed. Shared by the KJ approve route and the
    singer change route's auto-approve path.
    """
    sup_id = req.get("supersedes_request_id")
    if not sup_id:
        return
    store = app.sing_store
    try:
        rotation = app.rotation
        orig = store.get_request(sup_id)
        old_entry_id = (orig or {}).get("linked_entry_id")
        old_entry = rotation.store.get_entry(old_entry_id) if old_entry_id else None
        # Only take over a still-active slot. If the original was sung
        # (Done/Left) or is playing (Now Singing), leave it alone and just
        # append the new song — never delete a finished record (corrupts
        # sung-counts) or yank a playing song. change_request already blocks
        # Done/Left; this guards the race where the original finished after
        # the change request was made.
        if old_entry and (old_entry.get("status") or "").lower() not in ("done", "left", "now singing"):
            old_pos = old_entry["position"]
            rotation.delete_entry(old_entry_id)      # recompacts positions
            rotation.move_entry(entry_id, old_pos)   # new song takes the old slot
        if orig:
            store.mark_cancelled(sup_id)             # original replaced
    except Exception:
        app.logger.exception(
            "supersede takeover failed for request %s (supersedes %s)",
            req.get("id"), sup_id,
        )


@routes_bp.route('/rotation/requests/<int:req_id>/edit', methods=['POST'])
def edit_sing_request_route(req_id):
    store, err = _require_sing_store()
    if err:
        return err
    req = store.get_request(req_id)
    if req is None:
        return jsonify({"error": "Request not found"}), 404
    data = request.get_json(force=True, silent=True) or {}
    allowed = {k: data[k] for k in (
        "singer_name", "song_artist", "song_title",
        "source_type", "source_ref", "source_meta", "notes",
    ) if k in data}
    try:
        updated = store.update_request(req_id, **allowed)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"success": True, "request": updated})


@routes_bp.route('/rotation/requests/<int:req_id>/reject', methods=['POST'])
def reject_sing_request_route(req_id):
    store, err = _require_sing_store()
    if err:
        return err
    req = store.get_request(req_id)
    if req is None:
        return jsonify({"error": "Request not found"}), 404
    if auto_approve_in_progress(req):
        return jsonify({"error": "This request is being added automatically"}), 409
    data = request.get_json(force=True, silent=True) or {}
    reason = (data.get("reason") or "").strip() or None
    store.mark_rejected(req_id, reason=reason)
    # Meta-requests (tip claims) skip the push — the "your song was rejected"
    # template would read as a song decision.
    dispatcher = getattr(current_app.rotation, "push_dispatcher", None)
    if dispatcher is not None and req.get("source_type") != "tip":
        try:
            dispatcher.notify_request_decision(req_id, "rejected", req)
        except Exception:
            current_app.logger.exception("reject push notify failed")
    return jsonify({"success": True, "request": store.get_request(req_id)})


# --- Browser preview playback -------------------------------------------
# Audition any supported file in the KJ's browser (small video render + audio),
# with seek, without ever touching the live primary player / device A/V output.
# See preview.py + docs/archive/2026-06-30-browser-preview-playback-design.md.

_PREVIEW_CHUNK = 262144


@routes_bp.route('/preview/resolve', methods=['POST'])
def preview_resolve():
    descriptor = request.get_json(silent=True) or {}
    if not isinstance(descriptor, dict):
        return jsonify({"mode": "unavailable", "reason": "Invalid request"}), 400
    result = current_app.preview.resolve(descriptor)
    _record_preview_stat(descriptor)
    return jsonify(result)


@routes_bp.route('/preview/close', methods=['POST'])
def preview_close():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({"ok": False}), 400
    current_app.preview.close(payload.get('token'))
    return jsonify({"ok": True})


def _preview_full_response(path, size, mime):
    def gen():
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(_PREVIEW_CHUNK)
                if not chunk:
                    break
                yield chunk
    resp = Response(gen(), status=200, mimetype=mime)
    resp.headers["Accept-Ranges"] = "bytes"
    resp.headers["Content-Length"] = str(size)
    return resp


@routes_bp.route('/preview/stream/<token>', methods=['GET'])
def preview_stream(token):
    info = current_app.preview.token_info(token)
    if not info or info.get("kind") not in ("native_video", "native_audio"):
        return ("Not found", 404)
    path = info["path"]
    mime = info.get("mime", "application/octet-stream")
    try:
        size = os.path.getsize(path)
    except OSError:
        return ("Not found", 404)
    rng = parse_range(request.headers.get("Range"), size)
    if rng is None:
        if request.headers.get("Range"):
            resp = Response(status=416)
            resp.headers["Content-Range"] = f"bytes */{size}"
            return resp
        return _preview_full_response(path, size, mime)
    start, end = rng
    length = end - start + 1

    def gen():
        with open(path, "rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(_PREVIEW_CHUNK, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    resp = Response(gen(), status=206, mimetype=mime)
    resp.headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    resp.headers["Accept-Ranges"] = "bytes"
    resp.headers["Content-Length"] = str(length)
    return resp


@routes_bp.route('/preview/cdg/<token>/<part>', methods=['GET'])
def preview_cdg(token, part):
    p = current_app.preview.cdg_part_path(token, part)
    if not p or not os.path.exists(p):
        return ("Not found", 404)
    mime = "audio/mpeg" if part == "audio" else "application/octet-stream"
    return send_file(p, mimetype=mime, conditional=True)


@routes_bp.route('/preview/hls/<token>/<path:name>', methods=['GET'])
def preview_hls(token, name):
    p = current_app.preview.hls_path(token, name)
    if not p or not os.path.exists(p):
        return ("Not found", 404)
    mime = "application/vnd.apple.mpegurl" if name.endswith(".m3u8") else "video/mp2t"
    return send_file(p, mimetype=mime, conditional=True)


@routes_bp.route('/media/note', methods=['POST'])
def media_note():
    data = request.get_json(silent=True) or {}
    media_id = (data.get('media_id') or '').strip()
    if not media_id:
        return jsonify({"error": "media_id is required"}), 400
    stats = getattr(current_app, 'stats', None)
    if not stats:
        return jsonify({"error": "stats unavailable"}), 503
    note = stats.upsert_note(
        media_id, data.get('note') or '', (data.get('label') or '').strip() or None,
        artist=data.get('artist'), title=data.get('title'))
    return jsonify({"note": note})


@routes_bp.route('/media/note-labels', methods=['GET'])
def media_note_labels():
    stats = getattr(current_app, 'stats', None)
    return jsonify({"labels": stats.distinct_labels() if stats else []})


@routes_bp.route('/stats/top-songs', methods=['GET'])
def stats_top_songs():
    stats = getattr(current_app, 'stats', None)
    if not stats:
        return jsonify({"songs": []})
    singer = request.args.get('singer') or None
    since = request.args.get('since') or None
    try:
        limit = max(1, min(int(request.args.get('limit', 10)), 100))
    except (TypeError, ValueError):
        limit = 10
    return jsonify({"songs": stats.top_songs(singer=singer, since=since, limit=limit)})


@routes_bp.route('/stats/singers', methods=['GET'])
def stats_singers():
    stats = getattr(current_app, 'stats', None)
    if not stats:
        return jsonify({"singers": []})
    since = request.args.get('since') or None
    try:
        limit = max(1, min(int(request.args.get('limit', 50)), 200))
    except (TypeError, ValueError):
        limit = 50
    return jsonify({"singers": stats.top_singers(since=since, limit=limit)})


@routes_bp.route('/stats/overview', methods=['GET'])
def stats_overview():
    stats = getattr(current_app, 'stats', None)
    if not stats:
        return jsonify({"overview": {}})
    since = request.args.get('since') or None
    return jsonify({"overview": stats.overview(since=since)})


@routes_bp.route('/stats/top-artists', methods=['GET'])
def stats_top_artists():
    stats = getattr(current_app, 'stats', None)
    if not stats:
        return jsonify({"artists": []})
    since = request.args.get('since') or None
    try:
        limit = max(1, min(int(request.args.get('limit', 25)), 100))
    except (TypeError, ValueError):
        limit = 25
    return jsonify({"artists": stats.top_artists(since=since, limit=limit)})


@routes_bp.route('/stats/artist-songs', methods=['GET'])
def stats_artist_songs():
    stats = getattr(current_app, 'stats', None)
    if not stats:
        return jsonify({"songs": []})
    artist = request.args.get('artist') or ''
    since = request.args.get('since') or None
    try:
        limit = max(1, min(int(request.args.get('limit', 100)), 200))
    except (TypeError, ValueError):
        limit = 100
    return jsonify({"songs": stats.artist_songs(artist, since=since, limit=limit)})


@routes_bp.route('/stats/singer-songs', methods=['GET'])
def stats_singer_songs():
    stats = getattr(current_app, 'stats', None)
    if not stats:
        return jsonify({"songs": []})
    singer = request.args.get('singer') or ''
    since = request.args.get('since') or None
    try:
        limit = max(1, min(int(request.args.get('limit', 100)), 200))
    except (TypeError, ValueError):
        limit = 100
    return jsonify({"songs": stats.singer_songs(singer, since=since, limit=limit)})


@routes_bp.route('/stats/singer-song-history', methods=['GET'])
def stats_singer_song_history():
    stats = getattr(current_app, 'stats', None)
    if not stats:
        return jsonify({"history": []})
    singer = request.args.get('singer') or ''
    song_key = request.args.get('song_key') or ''
    try:
        limit = max(1, min(int(request.args.get('limit', 200)), 500))
    except (TypeError, ValueError):
        limit = 200
    return jsonify({"history": stats.singer_song_history(singer, song_key, limit=limit)})


@routes_bp.route('/stats/song-history', methods=['GET'])
def stats_song_history():
    stats = getattr(current_app, 'stats', None)
    if not stats:
        return jsonify({"history": []})
    song_key = request.args.get('song_key') or ''
    since = request.args.get('since') or None
    try:
        limit = max(1, min(int(request.args.get('limit', 200)), 500))
    except (TypeError, ValueError):
        limit = 200
    return jsonify({"history": stats.song_history(song_key, since=since, limit=limit)})


@routes_bp.route('/stats/nights', methods=['GET'])
def stats_nights():
    stats = getattr(current_app, 'stats', None)
    if not stats:
        return jsonify({"nights": []})
    try:
        limit = max(1, min(int(request.args.get('limit', 20)), 100))
    except (TypeError, ValueError):
        limit = 20
    return jsonify({"nights": stats.busiest_nights(limit=limit)})


@routes_bp.route('/stats/night-setlist', methods=['GET'])
def stats_night_setlist():
    stats = getattr(current_app, 'stats', None)
    if not stats:
        return jsonify({"setlist": []})
    night_date = request.args.get('night_date') or ''
    try:
        limit = max(1, min(int(request.args.get('limit', 200)), 500))
    except (TypeError, ValueError):
        limit = 200
    return jsonify({"setlist": stats.night_setlist(night_date, limit=limit)})


@routes_bp.route('/stats/most-repeated', methods=['GET'])
def stats_most_repeated():
    stats = getattr(current_app, 'stats', None)
    if not stats:
        return jsonify({"repeated": []})
    since = request.args.get('since') or None
    try:
        limit = max(1, min(int(request.args.get('limit', 10)), 50))
    except (TypeError, ValueError):
        limit = 10
    return jsonify({"repeated": stats.most_repeated(since=since, limit=limit)})


# --- Night log: review any past karaoke night (night_log.py) ----------------

def _night_log():
    from night_log import NightLog
    rotation = getattr(current_app, 'rotation', None)
    if not rotation:
        return None
    stats = getattr(current_app, 'stats', None)
    return NightLog(rotation.store, stats._get_conn if stats else None)


@routes_bp.route('/history/nights', methods=['GET'])
def history_nights():
    log = _night_log()
    if not log:
        return jsonify({"nights": []})
    try:
        min_songs = max(0, min(int(request.args.get('min_songs', 10)), 1000))
    except (TypeError, ValueError):
        min_songs = 10
    return jsonify({"nights": log.list_nights(min_songs=min_songs), "min_songs": min_songs})


@routes_bp.route('/history/night', methods=['GET'])
def history_night():
    import datetime as _dt
    night = (request.args.get('night') or '').strip()
    try:
        valid = bool(re.fullmatch(r'\d{4}-\d{2}-\d{2}', night)) and bool(_dt.date.fromisoformat(night))
    except ValueError:
        valid = False
    if not valid:
        return jsonify({"error": "night must be YYYY-MM-DD"}), 400
    log = _night_log()
    if not log:
        return jsonify({"night": night, "entries": []})
    return jsonify({"night": night, "entries": log.get_night(night)})


@routes_bp.route('/history/claims/undo', methods=['POST'])
def history_claims_undo():
    """Host undo for a wrong past-night claim (Phase 4c, R41; no UI yet, see
    docs/TROUBLESHOOTING.md). Body ``{night: YYYY-MM-DD, entry_id: int,
    gen_email?: str}``: deletes the claim(s) on that song (only that
    account's with ``gen_email``), retracts each claim's record from decide
    through the history outbox and returns ``{undone: n}``. KJ-side only
    (Cloudflare Access on the KJ host; the public host's guard 404s it)."""
    import datetime as _dt
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    night = body.get('night')
    entry_id = body.get('entry_id')
    email = body.get('gen_email')
    try:
        valid_night = (isinstance(night, str) and bool(re.fullmatch(r'\d{4}-\d{2}-\d{2}', night))
                       and bool(_dt.date.fromisoformat(night)))
    except ValueError:
        valid_night = False
    if (not valid_night or isinstance(entry_id, bool) or not isinstance(entry_id, int)
            or (email is not None and not isinstance(email, str))):
        return jsonify({"error": "send night (YYYY-MM-DD), entry_id (int) and "
                                 "optionally gen_email"}), 400
    store = getattr(current_app, 'sing_store', None)
    if store is None:
        return jsonify({"error": "sing store unavailable"}), 503
    from history_claims import release_claims
    rows = release_claims(store, night, entry_id, email=email)
    outbox = getattr(current_app, 'history_outbox', None)
    if rows and outbox is not None:
        outbox.notify_rotation_changed()
    return jsonify({"undone": len(rows)})


@routes_bp.route('/history/night-media', methods=['GET'])
def history_night_media():
    """Sung songs of one night with each performer's resolved social-media
    consent — what the night-clips tool reads to decide which phone clips may
    be posted. See media_consent.py for the resolution order."""
    import datetime as _dt
    from media_consent import resolve_song
    night = (request.args.get('night') or '').strip()
    try:
        valid = bool(re.fullmatch(r'\d{4}-\d{2}-\d{2}', night)) and bool(_dt.date.fromisoformat(night))
    except ValueError:
        valid = False
    if not valid:
        return jsonify({"error": "night must be YYYY-MM-DD"}), 400
    log = _night_log()
    store = getattr(current_app, 'sing_store', None)
    if not log or store is None:
        return jsonify({"night": night, "consent_source": "legacy", "songs": []})
    defaults, source = store.get_night_consent_defaults(night)
    overrides = store.get_song_media_consents()
    songs = []
    for e in log.get_night(night):
        if not e.get("sung_at"):
            continue
        req = None
        req_id = (e.get("added_by") or {}).get("request_id")
        if req_id:
            req = store.get_request(req_id)
        kj = overrides.get((e.get("entry_id"), e.get("added_at") or "")) or {}
        performers, postable = resolve_song(e, req, kj, defaults)
        songs.append({
            "entry_id": e.get("entry_id"),
            "song": e.get("song"),
            "singer": e.get("singer"),
            "sung_at": e.get("sung_at"),
            "started_at": e.get("started_at"),
            "added_at": e.get("added_at"),
            "performers": performers,
            "postable": postable,
        })
    songs.sort(key=lambda s: s["sung_at"])
    # Songs the KJ played directly (no rotation entry, so no singer or consent):
    # the tool lets Andrew say who sang them.
    try:
        plays = log.unlinked_plays(night)
    except Exception:  # best effort: never break the clips tool over this
        plays = []
    return jsonify({"night": night, "consent_source": source, "songs": songs, "plays": plays})
