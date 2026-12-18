# Architecture

## System Overview

KJ Controller is a web-based karaoke show management application. A Flask backend orchestrates a runtime-swappable karaoke player (mpv **or** VLC) plus a shared VLC filler-music process, and serves a browser-based remote control UI.

```
┌─────────────────┐     HTTP/REST      ┌──────────────────────────────────┐
│  Browser (KJ)   │◄──────────────────►│         Flask Backend            │
│  templates/      │                    │                                  │
│  index.html      │                    │  app.py (factory + entry point)  │
└─────────────────┘                    │  routes.py (Blueprint)           │
                                       │  playback.py (Coordinator)       │
                                       │   ├── filler.py (FillerVLC)      │
                                       │   └── one of:                    │
                                       │       ├ mpv_manager.py (Mpv…)    │
                                       │       └ vlc.py (Vlc…)            │
                                       │  overlay.py (OverlayManager)     │
                                       │  config.py / utils.py            │
                                       │                                  │
                                       │  ┌────────────┐ ┌────────────┐  │
                                       │  │  Karaoke   │ │ Filler VLC │  │
                                       │  │ mpv (IPC)  │ │   :8081    │  │
                                       │  │  or VLC    │ │  (shared)  │  │
                                       │  │   :8080    │ │            │  │
                                       │  └─────┬──────┘ └─────┬──────┘  │
                                       └────────┼──────────────┼──────────┘
                                                │              │
                                       ┌────────▼──────────────▼──────────┐
                                       │    ALSA Audio → HDMI / USB Mixer │
                                       └─────────────────────────────────┘
                                                │
                                       ┌────────▼──────────────┐
                                       │  Display (Fullscreen)  │
                                       └───────────────┬────────┘
                                                       │
                           ┌───────────────────────────┘
                           │  overlays.json
                           ▼
                  ┌─────────────────────┐
                  │  Overlay Engine      │  Separate process (systemd)
                  │  desktop/            │  pygame-ce, 30fps render loop
                  │  overlay_engine.py   │  One X11 window per overlay
                  └─────────────────────┘

                  ┌─────────────────────┐
                  │  Rotation Display    │  Separate process (systemd)
                  │  desktop/            │  Conky, reads local cache
                  │  rotation_data.py    │  /tmp/rotation_cache.json
                  └─────────────────────┘
```

## Module Structure

| Module | Lines | Responsibility |
|--------|-------|----------------|
| `app.py` | ~70 | `create_app()` factory, `start_app()` entry point |
| `config.py` | ~70 | Constants, `is_pi()`, `load_config()`, `save_config_value()`, render mode constants |
| `utils.py` | ~40 | `log_message()`, `sanitize_filename_part()`, `parse_youtube_filename()` |
| `media.py` | ~430 | `MediaIndex` class: scan, validate, download, delete, list. Downloads land in per-source subfolders (`downloads/{youtube,community,gen,upload}/`) as `Artist - Title [media_id].ext` via `_finalize_download_identity()` (deterministic parse → best-effort LLM refine via gen → slug + `media_library` upsert; offline-tolerant). `scan()` resolves a stable `media_id` per file and calls `media_library.upsert_scanned()` — **preserves curated (llm/manual) rows, only refreshing file_path/ext** so a rescan never wipes refinements. **Nomad masters are the exception** (`_reconcile_master_row`): their `media_id` is just the brand code, which gen recycles (deleted/edited jobs) and renames, so when the file under `nomad-####` parses to a different artist/title than the row's `raw_original_name`, the row takes the new identity (`replace_identity`); if `naming.song_match` says it's a different song (a reused code), its play/preview/note stats are re-keyed to `nomad-####~retired-<ts>`. If two files share a code mid-sync, the newest mtime wins. `list_items()` joins `media_library` for canonical `Artist - Title` + `needs_review` |
| `naming.py` | ~230 | Pure helpers: `classify_source()`, `media_id_for()`, `parse_identity()` (deterministic best-effort artist/title), `merge_llm_result()` (confidence-gated fold of an LLM result, preserving deterministic fields), `strip_karaoke_noise()`, `extract_media_id()`, `strip_media_id_token()`, `youtube_id_from_url()`, `build_slug_filename()`, `content_hash()`. Source-prefixed `media_id` scheme (`yt-/db-/gen-/nomad-/up-`). No network/LLM |
| `media_library.py` | ~230 | `MediaLibraryStore` class: SQLite store of canonical media identity keyed by `media_id` (artist/title + `*_norm`, `confidence`, `needs_review`, `parse_method`, `file_path`). `upsert()`, `upsert_scanned()` (curation-preserving), `set_metadata()` (manual edit), `apply_parse()` (LLM refine), `update_path()` (migration), `replace_identity()` (master brand code renamed/recycled upstream; optional stats retirement). Per-thread connections mirroring `RotationStore` |
| `playback.py` | ~290 | `PlaybackCoordinator`: owns filler + one karaoke player, runtime `switch_renderer()`, facade for routes.py |
| `karaoke_player.py` | ~90 | `KaraokePlayer` Protocol: contract both renderer backends implement |
| `filler.py` | ~290 | `FillerVLC`: shared filler-music VLC instance, fade, auto-heal on broken aout |
| `filler_library.py` | ~500 | Filler library behind the "Manage Filler Music" modal: labels sidecar, upload/YouTube import (ffmpeg, clip, loudnorm), loop smoothing, one-at-a-time background jobs |
| `mpv_manager.py` | ~420 | `MpvKaraokePlayer`: mpv karaoke backend (IPC + rubberband pitch + ALSA-release race fix) |
| `vlc.py` | ~340 | `VlcKaraokePlayer`: dual-VLC karaoke backend (CDG-compatible) |
| `chromium.py` | ~160 | `ChromiumManager` class: launch/kill fullscreen Chromium for Browser Mode, PipeWire audio routing |
| `catalog.py` | ~230 | `ExternalCatalog` class: SQLite FTS5 search over external media (per-thread connections via `sqlite_conn.py`) |
| `sqlite_conn.py` | ~60 | `ThreadLocalConnection`: one SQLite connection per Flask thread (shared ones raced) |
| `zip_playback.py` | ~50 | `ZipPlayback` class: CDG+MP3 ZIP extraction for VLC |
| `frame_analysis.py` | ~80 | Pure Pillow frame math: blank/black detection, frame-diff (motion), `judge_renderer_frames` |
| `playability.py` | ~360 | `PlayabilityChecker`: ffprobe integrity + ffmpeg decode + CDG sub-pipeline + render verdict + `check()`; per-stage `timings`. Inline gate helper used by routes/media |
| `playability_render.py` | ~210 | `XvfbDisplay` (off-screen X, never `:0`; auto-picks a free display via `pick_free_display` so concurrent/batch checks don't collide) + VLC/mpv frame-capture command builders + `render_check()` (optional saved frame) |
| `playability_batch.py` | ~200 | Resumable library walker (mtime/size skip-manifest), JSONL stream, CSV+Markdown VLC-vs-mpv matrix report, CLI `main()`. The full-library sweep harness built on this lives in `scripts/playability-run/` — see the runbook [docs/PLAYABILITY-FULL-LIBRARY-RUN.md](PLAYABILITY-FULL-LIBRARY-RUN.md) (check/pause/resume the device run) |
| `overlay.py` | ~100 | `OverlayManager` class: CRUD, toggle, karaoke_playing state, JSON persistence |
| `karaoke_nerds.py` | ~140 | Karaoke Nerds web scraper: search, parse HTML results, extract YouTube URLs |
| `youtube_search.py` | ~80 | YouTube search via yt-dlp: ytsearch with extract_flat for fast metadata |
| `youtube_health.py` | ~170 | YouTube health checks: yt-dlp/EJS/Deno version detection, cookie validation, PyPI version check (24h cache), pip upgrade |
| `divebar.py` | ~150 | Divebar catalog client: search, download URL generation via Cloud Function API |
| `rotation.py` | ~180 | `RotationManager` coordinator: delegates to `RotationStore` (SQLite) + `SheetSync` (optional), writes display cache, download/gen tracking, undo/redo + revision bump |
| `variant_titles.py` | ~200 | Pure variant-version title classifier (parody/short/live/cover/…): `contradiction()` for a YouTube title vs the expected song (KJ ⚠), `variant_tags(segment="qualifiers")` for catalogue titles |
| `rotation_store.py` | ~330 | `RotationStore` class: SQLite CRUD for rotation entries, position management, file linking, download/gen tracking, archive, server-side undo/redo history (`rotation_history` table + `rotation_rev` counter, `diff_entries` helper), and the `playability_warning` column + `set_playability_warning()` (tier-2 render-verification flag; setter does not bump `updated_at`), and the `version_warning` column (JSON, written by every `link_file`: the linked YouTube video's title says it's a variant — see `variant_titles.py`; `RotationManager._version_warning_for`) |
| `rotation_sync.py` | ~230 | `SheetSync` class: background thread pushing SQLite state to Google Sheets (optional backup) |
| `gen_client.py` | ~120 | `GenClient` HTTP client for gen API (`X-Admin-Token`): job creation, status polling, download URL retrieval, and `parse_titles(items)` → batch messy-filename→`{artist,title,confidence}` via gen's `POST /api/parse-karaoke-titles` (Gemini; returns `None` on any failure so callers degrade to deterministic) |
| `gen_poller.py` | ~110 | `GenPoller` background thread: polls gen API for active jobs; on completion links ONLY the synced `NOMAD-####` master from the media index (`gen_status=syncing` until master-sync delivers it — no direct download); `complete` written only once linked |
| `make_jobs.py` | ~40 | `attach_on_approve`: binds a singer make-it's submit-time gen job to its new rotation entry |
| `sing_make.py` | ~330 | Singer make-it flow: `/sing/make/*` proxies gen **as the singer** (6-digit email code → gen session kept server-side in `sing_gen_accounts`; match-judge; show-credit top-up + audio search) and `create_job` (create-from-search / create-from-url at submit) |
| `scripts/refine_titles.py` | ~90 | Batch-refine `needs_review` `media_library` rows via `GenClient.parse_titles` (DB-only, dry-run default, offline-tolerant). Run with `--batch-size 10` — 100-item batches exceed gen's 20s parse timeout |
| `scripts/normalize_download_library.py` | ~220 | One-off backlog migration: dry-run CSV/MD report → hand-correct → `--from-csv <f> --execute` moves+renames existing downloads into `downloads/<source>/` slug scheme, repoints `media_library` + rotation refs (`relink_references`), backs up DBs first. Masters exempt; collision-guard + move-rollback + CSV-injection-sanitize |
| `sleep_mode.py` | ~100 | `SleepManager` class: enter/exit low-power sleep mode, stop services, switch the SSD off/on |
| `ssd_power_cycler.py` + `ssd-power-cycle.sh` | ~150 + ~200 | Library SSD power control through a uhubctl hub: automatic recovery of a hung drive, the KJ's Restart SSD, sleep-mode power off/on |
| `push_dispatcher.py` | ~200 | `PushDispatcher` class: VAPID config, subscription scan, ladder decision (`now_singing`/`up_next`/`up_in_2`), dedup via `last_sent_state`, 500ms debounce, `ThreadPoolExecutor` send pool. Pure helpers at module level (`decide_ladder_step`, `next_entry_for_phone`, `render_payload`). |
| `sing.py` | ~2000 | Public `/sing/*` blueprint (landing, search, submit, status, rules, now, manifest, sw, push subscribe/unsubscribe, rename, forget, tip claims, event-info, preview delegates) + token-gate decorator + per-device/per-IP rate limiter + host-based route guard + QR-overlay auto-sync helper |
| `static-sing/i18n.js` + `static-sing/messages/*.json` | — | Singer-UI localisation runtime + message catalogues (`en.json` is the source; 32 more locales generated by `scripts/translate.py`). See docs/DEVELOPMENT.md § Singer UI localisation |
| `sing_store.py` | ~260 | `SingStore` class: SQLite CRUD for `sing_requests` (incl. `user_agent` device capture + `device_id` + `get_requests_for_entries` night-scoped session lookup) + `singer_aliases` (device→canonical-name, `persist_rename`) + `sing_push_subscriptions` + event-token helpers (regenerate / enable / auto-approve) on `rotation_meta` |
| `ua_parse.py` | ~130 | Pure best-effort User-Agent parser (`parse_user_agent`, `summarize`) → friendly browser/OS/device labels; no dependency |
| `routes.py` | ~1000 | Flask Blueprint with all route handlers (includes `/rotation/requests/*` admin endpoints for the public request form). Hosts the playability gates: tier-1 inline `_playability_gate` (link/upload/download hard-block) + tier-2 async render verification (`_enqueue_tier2` → single-worker queue → `_run_tier2_check` against the active renderer, stamps `playability_warning`) |
| `wait_estimate.py` | ~80 | Pure function `compute_estimate(entries, target_id, cfg)` producing `{position, expected_s, range_low_s, range_high_s, spread_source, close_to_front, now_singing}`. Uses tonight's sung-entry variance for the range; falls back to a configurable minimum spread. |
| `sing_resolve.py` | ~120 | Pure decision logic for singer-submission download fallback: `classify_error` (unavailable → advance to next candidate vs transient → retry same) and `next_candidate_index` (bounded by `MAX_CANDIDATES`). No yt-dlp/network/Flask deps → exhaustively unit-tested. |

### Dependency Flow

```
app.py → config.py, media.py, playback.py, chromium.py, catalog.py, zip_playback.py, overlay.py, sleep_mode.py, routes.py, utils.py
playback.py → config.py, filler.py, karaoke_player.py, mpv_manager.py, vlc.py, utils.py
filler.py → config.py, utils.py (requests)
karaoke_player.py → (stdlib typing)
mpv_manager.py → config.py, filler.py, utils.py (socket for IPC)
routes.py → config.py, utils.py, divebar, karaoke_nerds, youtube_search, youtube_health, psutil (accesses media/vlc/catalog/zip_playback/overlay_manager via current_app)
divebar.py → config.py (requests)
sleep_mode.py → config.py, utils.py (subprocess for shell scripts)
karaoke_nerds.py → config.py, utils.py (requests, beautifulsoup4)
youtube_search.py → media._ytdlp_base_opts, config.py, utils.py (yt_dlp)
youtube_health.py → (yt_dlp, importlib.metadata, shutil, subprocess)
overlay.py → (stdlib only: json, os, uuid, tempfile)
media.py → config.py, utils.py, naming.py, media_library.py
naming.py → utils.py, catalog.py
media_library.py → text_normalize.py (stdlib: sqlite3, threading)
scripts/sync_masters.py → config.py (subprocess `gcloud storage rsync`, requests; run by the nomad-master-sync systemd timer)
vlc.py → config.py, utils.py
chromium.py → config.py, utils.py
catalog.py → sqlite_conn.py (+ stdlib: sqlite3, os, re)
zip_playback.py → (stdlib only: zipfile, tempfile, shutil)
config.py → (stdlib only)
utils.py → (stdlib only)
```

### State Ownership

| State | Owner | Access in Routes |
|-------|-------|-----------------|
| Config dict | `app.kj_config` | `current_app.kj_config` |
| Media index | `MediaIndex.index` | `current_app.media` |
| Player processes | `PlaybackCoordinator.processes` (proxies filler + active player) | `current_app.vlc` |
| Active renderer | `PlaybackCoordinator.render_mode` (persisted to config.json) | `current_app.vlc` |
| Playback state | `KaraokePlayer` attributes on the active player | `current_app.vlc` |
| Audio device | Set on both `FillerVLC` and active player | `current_app.vlc.audio_device` |
| Pitch offset | `MpvKaraokePlayer.pitch_semitones` (0 on VLC) | `current_app.vlc.pitch_semitones` |
| Filler track | `FillerVLC.current_track` | `current_app.vlc.current_filler_track` |
| External catalog | `ExternalCatalog` (SQLite DB) | `current_app.catalog` |
| ZIP extraction | `ZipPlayback._temp_dir` | `current_app.zip_playback` |
| Overlay configs | `OverlayManager` (overlays.json) | `current_app.overlay_manager` |
| Karaoke playing flag | `OverlayManager.karaoke_playing` | `current_app.overlay_manager` |
| Download state | `app.download_state` dict | `current_app.download_state` |
| Rotation queue | `RotationManager` (SQLite primary + optional Sheet backup) | `current_app.rotation` |
| Chromium process | `ChromiumManager` (subprocess + PipeWire) | `current_app.chromium` |
| Browser mode flag | `_browser_mode` bool in routes.py | Module-level (resets on restart) |
| Sleep mode | `SleepManager` (`/tmp/kj-sleep-mode` flag) | `current_app.sleep_manager` |

## REST API

| Method | Path | Description |
|--------|------|-------------|
| GET | `/` | Serve remote control UI |
| POST | `/download` | Start async YouTube download via yt-dlp (returns immediately) |
| POST | `/download/ack` | Acknowledge download completion (resets state to idle) |
| POST | `/play` | Play a media file (path validated) |
| POST | `/pitch` | Set karaoke pitch offset in semitones (-6 to +6, mpv only) |
| GET | `/renderer` | Get active karaoke renderer and capabilities |
| POST | `/renderer` | Switch karaoke renderer (`{mode: "mpv" \| "vlc"}`); 409 while karaoke is active |
| POST | `/seek` | Seek to position in karaoke video |
| POST | `/control` | Playback control (pause_resume, restart, stop, fadeout) |
| POST | `/volume` | Set volume for karaoke or filler |
| GET | `/media` | List all indexed media files (joined with `media_library`: canonical `artist`/`title`/`display_name`, `source`, `media_id`, `needs_review`) |
| POST | `/media/metadata` | Set canonical `{media_id, artist, title}` for a media_library row (Available Songs inline ✎ edit; marks it manual, clears `needs_review`, recomputes `*_norm`; a blank field is preserved, not wiped) |
| POST | `/delete` | Delete a downloaded media file |
| POST | `/rescan` | Reload config and rescan media folders (curation-preserving upsert — refined/edited names survive) |
| GET | `/filler_music` | List available filler music files |
| POST | `/filler_music` | Change active filler music track |
| GET | `/filler_music/library` | Tracks with labels, size, duration, current + free disk |
| GET | `/filler_music/file/<name>` | Stream a track (browser preview) |
| POST | `/filler_music/rename` | Set a track's display label |
| POST | `/filler_music/delete` | Delete a track (409 if it is the one playing) |
| POST | `/filler_music/youtube-info` | Title/length for a YouTube link |
| POST | `/filler_music/import` | Start YouTube -> MP3 job (url, label, start, duration, normalize, smooth_loop) |
| POST | `/filler_music/upload` | Multipart upload -> MP3 job (<=100 MB) |
| POST | `/filler_music/smooth` | Save a loop-smoothed `(loop)` copy of a track |
| GET | `/filler_music/jobs/<id>` | Poll an import/smooth job |
| GET | `/status` | Get player state, current track, timing. Also surfaces the `download_queue` (all queue items, with `source`/`source_detail`) and per-rotation `rotation_downloads` map (`status`/`progress`/`file_path`/`source`/`source_detail`) so the UI can show GCS-vs-Drive-vs-YouTube on download badges in real time. Also carries `simple_mode` so the KJ UI applies the `body.simple-mode` CSS class on every 2s poll. |
| POST | `/fix_audio` | Emergency: restart VLC instances |
| GET | `/audio_device` | Get current and available audio devices |
| POST | `/audio_device` | Switch audio output device (temporary, not persisted) |
| GET | `/av/status` | Full AV output status: video connectors, HDMI PCMs, IEC958, ELD, PipeWire |
| POST | `/av/reset` | Run fix-hdmi-audio.sh to restore known-good AV state, restart VLC |
| POST | `/av/vlc-device` | Temporarily switch VLC audio device (hw:X,Y or named device) |
| GET | `/search` | FTS5 full-text search over external catalog |
| GET | `/library/search` | Local-only unified search (media index + external catalog) via `unified_search(local_only=True)` — same typo tolerance as rotation search; backs the Library panel filter (`?q=query&limit=`, min 2 chars) |
| GET | `/catalog/stats` | Catalog availability, total count, format breakdown |
| POST | `/catalog/build` | Build/rebuild catalog from file list (skips songs in the library-archive ledger) |
| POST | `/library/archive` | Remove a master-drive song from the library (`{file_path, reason}`): moves it to the un-indexed archive folder, drops its catalog row, records the reason. See `library_archive.py` |
| GET | `/overlays` | List all configured overlays |
| POST | `/overlays` | Create a new overlay |
| GET | `/overlays/<id>` | Get a single overlay by ID |
| PUT | `/overlays/<id>` | Update an existing overlay |
| DELETE | `/overlays/<id>` | Delete an overlay |
| POST | `/overlays/<id>/toggle` | Toggle overlay enabled state |
| POST | `/overlays/<id>/toggle-video` | Toggle overlay show-over-video state |
| POST | `/divebar/search` | Search Divebar community karaoke catalog (48K+ tracks from 62 brands) |
| POST | `/divebar/kn-lookup` | Cross-reference KN song IDs with Divebar catalog |
| POST | `/divebar/download` | Queue download of a Divebar track from Google Drive |
| POST | `/karaoke-nerds/search` | KN catalog search, server-composed via `unified_search(grouped=True, include_disc_only=True)` — returns `{songs, karaoke_nerds_timeout}`: the singer-search song grouping (local files + KN tracks with `local_path` / `divebar` mirror xref + standalone mirror files), plus disc-only KN rows for brands not held |
| GET | `/karaoke-nerds/config` | Get preferred brand codes for KN result sorting |
| POST | `/karaoke-nerds/config` | Set preferred brand codes for KN result sorting |
| POST | `/youtube/search` | Search YouTube via yt-dlp (extract_flat metadata) |
| GET | `/youtube/status` | YouTube health: yt-dlp/EJS/Deno versions, cookie status |
| POST | `/youtube/cookies` | Upload Netscape-format cookies for authenticated downloads |
| DELETE | `/youtube/cookies` | Remove YouTube cookies file |
| POST | `/youtube/upgrade-ytdlp` | Upgrade yt-dlp via pip and restart service |
| POST | `/overlays/import` | Bulk import overlays (replaces all, assigns new IDs) |
| GET | `/system/autodeploy` | Check if kj-autodeploy service is active |
| POST | `/system/autodeploy` | Enable/disable kj-autodeploy (persists across reboots) |
| GET | `/system/sleep-mode` | Sleep mode status (active, entering, exiting, state details) |
| POST | `/system/sleep-mode` | Enter or exit sleep mode (stops services, switches the library SSD off through its hub, power-saver) |
| POST | `/system/ssd-restart` | KJ "Restart SSD": power-cycle the library SSD and remount it (~30 s). 409 `unavailable` (no hub set up), `running`, or sleep mode. State in `/status.ssd_power` (null without the hub) |
| GET | `/system/stats` | System metrics: CPU %, memory, disk usage (requires psutil) |
| GET | `/rotation` | Get singer rotation queue (non-done entries, with estimated times). Also returns `rev` (monotonic revision) + `history` (`{undo, redo, undo_label, redo_label}`) for the undo/redo buttons. `?include_done=1` adds `done_entries` (tonight's Done/Left entries in rotation order) for the header "✓ Done" toggle |
| POST | `/rotation/status` | Update a rotation entry's status (`{id, status}`) |
| POST | `/rotation/edit` | Edit a rotation entry's singer name and/or song (`{id, singer?, song_artist?}`) |
| POST | `/rotation/delete` | Delete a rotation entry (`{id}`) |
| POST | `/rotation/add` | Add a new singer (`{singer, song_artist?, notes?, file_path?, url_fallback?}`, default status: Waiting) |
| POST | `/rotation/move` | Reorder a rotation entry (`{id, new_position}`) |
| GET | `/rotation/auto-order/explain` | Read-only data for the KJ "How Auto Order works" modal: curated scenarios run live through Auto Order with per-slot score breakdowns, plus a dry run of the current queue (`live`). Applies nothing |
| POST | `/rotation/archive` | Archive all entries to local archive + Sheet, start new rotation |
| POST | `/rotation/link` | Link a media file to a rotation entry (`{id, file_path}`) |
| POST | `/rotation/unlink` | Remove file link from a rotation entry (`{id}`) |
| POST | `/rotation/set-paid` | Toggle paid priority flag on a rotation entry (`{id, paid}`) |
| GET | `/rotation/search` | Unified search: local catalog + Karaoke Nerds + Divebar cross-ref (`?q=query`, min 3 chars) |
| POST | `/rotation/download-and-link` | Queue download and link to rotation entry (`{id?, singer?, source, file_id/youtube_url}`) |
| POST | `/rotation/make` | Legacy: blind gen job (auto-download) linked to a rotation entry (`{id?, singer?, artist, title}`) |
| GET | `/rotation/gen/resolve?q=` | Gen modal pre-fill: `{artist, title, source}` from the song box (gen resolver, else "Title - Artist" split) |
| POST | `/rotation/gen/check` | gen match-judge for `{artist, title, stage, tier}` (fails open to `{kind: "none"}`) |
| POST | `/rotation/gen/search` | gen audio search → `{search_session_id, results}` |
| POST | `/rotation/gen/validate-url` | gen `validate-url` for the YouTube-link fallback |
| POST | `/rotation/gen/create` | Create the gen job (admin token), then add/update the entry as Being Made. `{artist, title, search_session_id+selection_index \| youtube_url, singers \| id, replace?}` |
| GET | `/rotation/gen-status` | Get active gen job statuses for rotation entries |
| GET | `/rotation/sync-status` | Get Sheet sync status (`{last_sync, is_online, next_sync_in}`) |
| POST | `/rotation/undo` | Server-side undo. No `confirm` → preview diff (`{removed, added, changed}`) + `rev`, applies nothing. `{confirm: true, expected_rev}` → apply (rejected as `stale` if `expected_rev` is out of date) |
| POST | `/rotation/redo` | Server-side redo — same two-phase preview/confirm + `expected_rev` guard as `/rotation/undo` |
| POST | `/rotation/restore` | Restore rotation from Google Sheet backup (no body). Legacy `{entries}` snapshot path retained for compatibility; KJ undo/redo now uses `/rotation/undo` `/redo` |
| GET  | `/rotation/requests` | List public sing requests (filter by `?status=pending\|approved\|rejected`) + counts |
| GET  | `/rotation/requests/config` | Current event token, enabled flag, auto-approve flag, accept-make-requests flag, simple-mode flag, public/local URLs, pending count |
| POST | `/rotation/requests/config` | Regenerate token / toggle enabled / toggle auto-approve / toggle accept-make-requests / toggle simple-mode |
| GET  | `/rotation/requests/qr.svg` | SVG QR code for event URL (`?scope=public\|local`) |
| POST | `/rotation/requests/<id>/approve` | Approve request → create rotation entry via source-specific dispatch. Optional body `{skip_download: true}` for `youtube`/`kn`/`divebar` creates an unlinked entry (KJ uses the rotation 🔗 button to attach a file manually) |
| POST | `/rotation/requests/<id>/edit` | Edit singer name / artist / title on a pending request |
| POST | `/rotation/requests/<id>/reject` | Mark request rejected (silent to singer) |
| GET  | `/sing/` | **PUBLIC** — singer-facing landing page (requires `?t=<token>`) |
| GET  | `/sing/search` | **PUBLIC** — search local + Karaoke Nerds catalog (requires token) |
| POST | `/sing/submit` | **PUBLIC** — create a pending request (rate-limited per device via `device_id`, with a loose per-IP ceiling — see `_singer_rate_limited`). When `simple_mode` is on, the source allowlist is narrowed to `local`/`divebar`/`kn` and other types return 400 `simple_mode_disabled_source`. `for_friend: true` ("song for a friend") keeps the typed `singer_name` (no device-alias override) and ignores `photo_consent`. |
| GET  | `/sing/event-info` | **PUBLIC** — footer context for the singer UI: KJ display name, free-text footer message, switched-on notice keys (`notices`, in the KJ's order) + `notice_defs` (icon/text of the KJ's own `c-<id>` notices and their edits to pre-built ones), `social` links (instagram/facebook/tiktok/youtube/x/website under "Follow us"; email + phone under "Contact us" — the phone button opens 💬 Text (`sms:`) / 📞 Call (`tel:`)) and the `ask_photo_consent` flag (`footer_settings` from the Public Request Form modal) |
| POST | `/sing/photo-consent` | **PUBLIC** — singer changes their social-media photo/video consent (`yes`/`no`) for the singer names on the requests they prove ownership of (`items: [{id, edit_token}]`, like `/sing/update-phone`). `/sing/submit` also accepts an optional `photo_consent` field; optional `instagram` handle (validated; stored with a "yes") |
| POST | `/sing/song-consent` | **PUBLIC** — singer sets/clears media consent for ONE of their songs (`{consent: yes|no|null, item: {id, edit_token}}`); stored on `sing_requests.media_consent` |
| POST | `/sing/preview/resolve` | **PUBLIC** — resolve a preview descriptor (`local`/`divebar`/`youtube` from search results, or `{"source":"entry","entry_id":N}` for a song already on the rotation — resolved server-side so file paths never reach the phone; 404 until the file is present) |
| GET  | `/sing/status/<id>` | **PUBLIC** — singer's own request status + rotation position |
| GET  | `/sing/my-requests` | **PUBLIC** — multi-id status feed (`?ids=1,2,3`, max 20) for the multi-song done screen. Optional `&device_id=` also returns queued entries naming a singer that device has submitted as tonight (or its alias) and that none of its requests link to (KJ-added or partner-requested). These carry `entry_id` and `added_by_host`/`added_by` and can only be reordered |
| GET  | `/rotation/singers/known` | KJ — tonight's singers `[{name, on_phone}]` for the add/edit existing-singer picker |
| GET  | `/sing/now` | **PUBLIC** — lightweight now-singing / up-next / queued-count for the landing widget |
| GET  | `/sing/rotation` | **PUBLIC** — full active rotation with cumulative wait estimates (`display_name` = every first name for duets, `entry_id` + `previewable` for the ▶ Preview button) |
| POST | `/sing/rename` | **PUBLIC** — singer renames themselves persistently: rewrites the entries/requests they own (edit_token-gated) + records a device alias so future submissions keep the new name |
| POST | `/sing/identity/claim` | **PUBLIC** — a phone that saves a name re-joins tonight's singer of that exact name (device alias → My songs lists their songs); a matching phone number also returns their requests' edit tokens. `strict` (page-load claim) needs the phone to match |
| GET | `/sing/link-code` | **PUBLIC** — this phone's 4-digit code for tonight (shown on My songs), plus `linked: {name, items}` once the KJ has linked it (KJ-origin alias set tonight) |
| POST | `/rotation/singer/link-phone` | KJ "Link phone": `{name, code}` aliases the phone with that code to the singer (origin `kj`), even if it never submitted |
| POST | `/sing/forget` | **PUBLIC** — drops this device's name alias (used when a new person takes over the same phone via the landing "switch" link) |
| POST | `/upload` | Upload a media file to the download folder (validates extension, sanitizes filename, triggers rescan) |
| POST | `/browser-mode/enable` | Enable Browser Mode: stop VLC, launch fullscreen Chromium at URL |
| POST | `/browser-mode/disable` | Disable Browser Mode: kill Chromium, restart VLC |

## App API v1 (`/sing/api/v1`)

A JSON API for the mobile app, in `sing_api_v1.py` (blueprint `app_api_bp`, registered in `app.py`). It is a thin layer: **handlers delegate to the existing `/sing` web views and `SingStore` logic** so both clients share rules (rate limits, rename guard, auto-approve, kj_pick cap, make-it) and only differ in auth and envelope.

- **Auth.** `Authorization: Bearer <gen token>` is verified against gen `/api/users/me` (`gen_client.py`) and cached in memory by `sha256(token)` (60 s positive, 10 s negative). The raw token is never stored, logged or written by the ActionRecorder (`Authorization` is redacted). Gen down -> `gen_unavailable`. Order in `@app_auth`: bearer present (401) → gen verifies it (401/503; cache misses limited to 30/min per IP) → wrong-event-code limits (429) → requests enabled + event code valid (403 `not_open`) → night marker → `night_id`. The bearer comes first so failed codes are counted per device (`"<ip>:<app device id>"`, 10 per 5 min) rather than per IP: every phone on venue wifi shares one IP, and a few phones polling with a stale code after the host regenerates it must not lock the venue out. A looser per-IP ceiling (100 failed codes per 5 min across all devices) still stops brute force spread over many accounts. `GET /night` answers a bad code with 200 `{open: false, reason: "bad_code"}` (distinct from `closed` / `no_night`), and those still count toward the limits.
- **Identity.** `app_device_id = HMAC-SHA256(app_identity_secret, "app:" + email.strip().lower()).hexdigest()[:32]` (`app_identity.py`). The email is the gen-verified one. The secret `app_identity_secret` is generated once into `rotation_meta`, so an email alone cannot produce the id. Ownership checks cover every device linked to the account.
- **Night scope.** `night_id = sha256(f"{box_id}:{night_started_at}")[:16]`. Mutating calls carry it; a stale id returns 409 `night_changed`. Submits, changes and tip claims dedupe on `client_request_id`. `GET /night` and rotation reads use ETags that rotate with the rotation rev.
- **Errors.** `{"error": <code>, "message"?, "retry_after"?}` with the closed enum in the contract (`unauthenticated, gen_unavailable, not_open, night_changed, needs_name, not_found, not_owner, already_sung, on_stage, rate_limited, invalid, kj_pick_too_large, make_disabled, youtube_blocked, gen_rejected, already_generating, busy_retry, conflict, internal`). Failed event-code attempts (per device, plus a per-IP ceiling) and gen verification cache misses (per IP) are rate limited.
- **Contract.** `docs/api/singer-v1.openapi.json` (in `kj-controller/`) stays open to additive fields (no `additionalProperties: false`, so v1.N can add fields without breaking older apps); the test harness (`tests/integration/v1_contract.py`) validates every v1 response strictly, with `unevaluatedProperties: false` applied, so an undocumented field fails the tests. HLS preview segments carry `?t=`.
- **Make-it** runs with the app user's own gen account (not the box's partner token).
- **History outbox** (`history_outbox.py`, table `history_outbox` in `rotation.db`). `RotationManager._after_mutation` wakes a daemon thread that coalesces for ~1 s, scans tonight's Done entries, queues one row per linked singer (`history_id = "kj_" + sha256(f"{box_id}:{entry_id}:{email}")[:24]`), and delivers to decide `PUT/DELETE /api/partner/kjbox/karaoke-log/{history_id}` with `X-Kjbox-Secret`. Retries survive restarts; the whole thing is inert unless `decide_api_url` and `decide_kjbox_secret` are set.
- **Past Nomad nights: suggestions + claims (Phase 4c, v0.144.0).** `GET /history/suggestions` and `POST /history/claim {night_id, mine[], not_mine[]}` let a signed-in singer claim songs they sang at past nights. Both use `@app_auth(require_night=False)` (R29): the gen bearer only, no event code, no open night, no `night_id` scope and no device link, so they work any day with requests closed. Per-device limits: 30 reads / 20 claims per 10 min (429 `rate_limited`); no Night Log or outbox → 503 `gen_unavailable`. `history_claims.py` builds the app's view from `NightLog.build_cached()` (memo keyed by store state, R43, single-flight per DB; `_build` on a copy of the prod box (2,375 entries, 40 nights) takes ~0.08 s warm): a Done, linked entry is a candidate when the folded **first word** (≥ 2 chars) of any member equals the first word of a name the account goes by (gen display name, the names its own devices used, their aliases; ownership-limited per R49). Nothing is ever attributed automatically: the songs are listed first and only ticked ones are claimed. Tonight is left to the Tonight tab while requests are open (R34), the starter "First Song of the Night" is skipped (R36), unlinkable matching rows only count in `unmatched`, and a night with nothing left to claim is dropped (R38); at most 20 nights plus `more_nights`. Responses are an allowlist (`_song_view`: names, artist, title, play start, state; no emails, devices, request ids, phones or notes, R37). A night's `night_id` stays stable (R32, `NightIds`): an existing claim's id, else decide's live marker for that night, else one derived from the date.
- **Claim tables** (in `rotation.db`, `SingStore`): `history_claims (night, entry_id, gen_email, history_id, member, claimed_at)`, first come per singer slot (`try_claim`: an entry takes as many accounts as it has singers, R31); `history_rejections (email_hash, night, entry_id)` holds "not mine" answers keyed by the email's hash only. `not_mine` on a song the account holds is `invalid` (R51); `mine` on a rejected song clears the rejection. A claim is idempotent (`already_saved`, R44); a song already held by someone else comes back in `taken`.
- **Claim flow through the outbox.** A claim enqueues an ordinary spec 5.5 `put` into `history_outbox` under the pseudo-night `claim:<date>` (which tonight's scan never compares or retracts), so decide sees a normal `kj_` record (`sung_at` = play start, never the Done time). From 2026-06-04 on (`ENTRY_IDS_UNIQUE_SINCE`) the `history_id` is the live outbox's id, so a claim and a live record are one decide record; before that, ids are namespaced by the night. Retractions go through one path, `history_claims.release_claims`: the host undo (`POST /history/claims/undo {night, entry_id, gen_email?}` on the KJ host, see TROUBLESHOOTING.md), the host un-Doning a claimed song tonight (R52), and the host deleting a claimed entry (a recent claim whose entry id is in neither `rotation_entries` nor `rotation_archive`, so New Rotation is not a mass deletion) all delete the claim and enqueue a `delete` in one `BEGIN IMMEDIATE` (`SingStore.release_claims`); the delete body keeps the claim's `night_id`, so the night's id survives an undo. A failing release never stops the live scan. A claim already held by one account is never re-attributed to another by the live scan (R47). `forget_gen_account` also deletes the account's claim rows and its sent outbox rows (R50).
- **Expo push.** `push_dispatcher.py` sends `kind='expo'` subscriptions via the Expo push API alongside web push.
- **Config keys:** `box_id` (default `nomadpc`), `decide_api_url`, `decide_kjbox_secret`, `app_android_sha256_fingerprints`.
- **Local stack and test API** (loopback only, `KJBOX_TEST_API=1`): see [TESTING.md](TESTING.md#local-stack-mobile-e2e-and-the-night-replay).

## Key Design Decisions

### App Factory Pattern
`create_app(config=None)` creates a fresh Flask app with injected services. Tests use `create_app(config=test_config)` for isolation without `importlib.reload` hacks. This matches the pattern used by karaoke-decide.

### Swappable Karaoke Renderer + Shared Filler
Karaoke playback happens on one of two backends, swappable at runtime from the AV Output modal:
- **`MpvKaraokePlayer`** (default) — mpv + rubberband audio filter for real-time pitch shifting (±6 semitones).
- **`VlcKaraokePlayer`** — dedicated VLC on port 8080, native CDG rendering, no pitch shift.

Filler music is always a single VLC process on port 8081, owned by `FillerVLC` and shared across renderer swaps so filler keeps playing when the KJ toggles engines. The exclusive-HDMI handoff is the same either way: filler `pl_stop` → karaoke plays → karaoke player `ensure_released()` → filler fade-in.

`PlaybackCoordinator` is the facade `routes.py` talks to; it holds the filler + one karaoke player and rejects `switch_renderer()` with HTTP 409 while karaoke is active. Render mode persists to `config.json` (`render_mode: mpv | vlc`).

### mpv IPC Control
mpv is controlled via a JSON IPC socket (`/tmp/mpv-karaoke.sock`). Commands are sent as newline-terminated JSON objects. mpv runs in `--idle` mode (stays alive between songs) and pushes `end-file` events when a song finishes. The rubberband filter is pre-loaded as a labeled filter (`--af=@rb:rubberband`) so pitch can be changed mid-song via `af-command rb set-pitch <scale>` without reinserting the filter chain.

### Real-Time Pitch Shifting
Pitch is shifted in semitone increments (-6 to +6) using the formula `pitch_scale = 2^(semitones/12)`. The rubberband library provides formant preservation, so shifted vocals sound natural rather than chipmunk/demonic. Pitch resets to 0 when a new song starts. The `af-command` approach is glitch-free — no audible pop or dropout when changing pitch during playback.

### Original Vocals Guide
When a NOMAD master with a matching guide in `NOMAD-vocals-padded/` plays, an "Original Vocals" slider mixes the original singer's isolated vocals under the karaoke via mpv `--lavfi-complex` amix (shared rubberband pitch). Auto-enables by brand match — no config. Full operational model, guide dataset, and the alignment pipeline: [ORIGINAL-VOCALS.md](ORIGINAL-VOCALS.md).

### VLC Filler HTTP API
The filler VLC instance is controlled via its built-in HTTP interface (`--extraintf http`), not via python-vlc bindings. This avoids native library dependencies and works cleanly with the `sudo -u dietpi` process isolation on the Pi.

### MediaIndex Class
A stateful class holding the index dict, with methods for scan, validate, download, and delete. The persistent JSON index (`media_index.json`) avoids rescanning the filesystem on every request. YouTube metadata (duration, upload_date) is preserved across rescans.

### PlaybackCoordinator + KaraokePlayer Protocol
Three classes collaborate:

- **`PlaybackCoordinator`** is what `current_app.vlc` points at. It owns a `FillerVLC` and exactly one `KaraokePlayer`. Most of the old `VLCManager` surface (play_video, seek_karaoke, set_pitch, restart_instances, …) is preserved as passthrough so `routes.py` was barely touched.
- **`KaraokePlayer` protocol** (`karaoke_player.py`) formalises what every renderer backend must provide: `play`, `stop`, `seek`, `pause_resume`, `set_volume`, `set_pitch`, `fadeout`, `ensure_released`, `get_status`, `monitor`, `try_reconnect`, `shutdown`, plus `name`, `supports_pitch`, `supports_cdg`, `active`, and related state.
- **`FillerVLC`** (`filler.py`) owns the shared filler-music process. Its `fade_in()` spawns an auto-heal thread that detects the "aout dead" failure mode (decoder running, no audio reaching the device — see `docs/AUDIO.md § Filler Audio Handoff`) and relaunches the VLC process to recover.

Both player processes are launched with `start_new_session=True` and survive kj-controller restarts. `try_reconnect()` on each probes the mpv IPC socket / VLC HTTP port — if an existing instance responds, launch is skipped and playback state recovered. The systemd unit uses `KillMode=process` so only the Python process is killed on restart, not the player children.

**Volume scale:** UI and config use VLC's 0-512 scale (256 = 100%). `MpvKaraokePlayer` converts to mpv's 0-100+ scale at the boundary so neither the UI nor filler VLC has to care.

**ALSA release race fix:** `MpvKaraokePlayer.ensure_released()` sends `stop` over IPC and polls `idle-active` before returning — this closes a race where mpv's `end-file` event fires ~350ms before the ALSA device is actually released, which would starve the filler VLC on re-open. Documented in `docs/AUDIO.md`.

### Platform Detection
`is_pi()` checks for `/boot/dietpi.txt`. On non-Pi platforms, VLC is disabled and the app runs in dev mode (web UI + media scanning only).

### Path Validation
`MediaIndex.validate_path()` resolves symlinks and verifies files are within configured media folders, preventing directory traversal. `is_in_download_folder()` restricts deletion to downloaded files only. The `/play` route also accepts paths under `external_media_mount` for external catalog files.

### Song Identification (question 1) vs karaoke search (question 2)
Singer search answers two separate questions: which real song is meant (identification, over all known songs)
and whether a karaoke version exists (availability, the catalogues below). Design, data sources and decisions:
[SONG-IDENTIFICATION.md](SONG-IDENTIFICATION.md).

### External Catalog (SQLite FTS5)
`ExternalCatalog` provides instant full-text search over ~415K external karaoke files without keeping them in memory. The SQLite database lives on the SD card (`external_media.db`), indexed from a file list (`all-karaoke-files-*.txt`). FTS5 tokenizes artist, title, and disc_id fields. Queries are sanitized to prevent FTS5 syntax errors. If FTS5 returns no results, a LIKE fallback searches with punctuation stripped from both query and data (e.g. "Sheeps" matches "Sheep's"). The catalog is built once via `POST /catalog/build` and persists across restarts.

### CDG+MP3 ZIP Playback
`ZipPlayback` extracts CDG+MP3 ZIP files to a temp directory. ZIP entries are validated against path traversal (`..` or absolute paths) before extraction; legacy Deflate64 discs that Python's `zipfile` can't read fall back to the system `unzip`. Extracted files are chmod'd world-readable so the player (running as `dietpi`/`nomad`) can access them. The temp dir is cleaned up before each new extraction.

**How the two renderers consume a CDG zip differs — this matters, because handing the wrong file to mpv plays audio with no graphics:**

- **VLC** is given the `.mp3` path (`extract_and_get_mp3`) and auto-discovers the matching `.cdg` sibling in the same directory for the lyrics/graphics overlay. This is VLC's native CDG behaviour.
- **mpv** renders **no** CDG graphics from the `.mp3`, and a bare `.cdg` has **no** audio. So mpv is instead handed the `.cdg` directly (graphics) with the `.mp3` attached as an external audio track. `ZipPlayback.current_cdg_path()` returns the `.cdg` paired with the chosen `.mp3` (same dir, preferring the shared stem). mpv's renderer attaches the audio via the IPC command `["audio-add", <mp3>, "select"]` **after** `loadfile <cdg>` — deliberately *not* a `loadfile` option, because the `loadfile` options-argument position changed between mpv 0.37 (device) and 0.38+, whereas `audio-add` is stable across both and needs no value escaping. If the audio attach fails, playback is **aborted** (`stop` + `audio_error`) rather than starting a silent video the singer can't hear.

`/play` (`routes.py`) picks the source by `render_mode`: VLC → the `.mp3`; mpv → the `.cdg` with the `.mp3` threaded through `PlaybackCoordinator.play_video(..., audio_file=…)` → `KaraokePlayer.play(..., audio_file=…)`. The `audio_file` parameter is part of the `KaraokePlayer` protocol; `VlcKaraokePlayer` accepts and ignores it (it discovers the sibling itself). Verified live on the device (mpv 0.37): track-list shows `video=cdgraphics` + external `audio=mp3`, time-pos advancing, graphics on the HDMI display. See `docs/AUDIO.md § Karaoke Renderer Toggle`.

### Dynamic Overlay System
The overlay system uses a three-component architecture: (1) the KJ Controller web UI for configuration, (2) the Flask backend (`overlay.py`) for CRUD and state management, and (3) a standalone overlay engine (`desktop/overlay_engine.py`) for rendering. The engine runs as a separate systemd service (`overlay-display.service`).

**Renderer (v2, 2026-06):** a single **GTK3 + Cairo** window — RGBA (true per-pixel alpha), always-on-top, **click-through** (empty input shape) and **non-focus-stealing** (`accept_focus=False`/`focus_on_map=False`) — composites all overlays onto one transparent surface over the desktop wallpaper / live video. Because empty regions are genuinely transparent and the window never takes focus, it cannot hide or steal focus from the fullscreen VLC video. This replaced the previous conky "home screen" (a full-screen `dock` window whose pseudo-transparency painted the wallpaper, which could be re-stacked above the video on focus changes) and the earlier multi-window pygame-ce engine (SDL2 cannot do real per-pixel alpha). A startup/periodic **compositor guard** (`Gdk.Screen.is_composited()`) refuses to map the window if no compositor is running, so it can never render opaque over the video.

**Layers:** `desktop/rotation_source.py` (pure stdlib) parses `/tmp/rotation_cache.json` into structured data; `desktop/overlay_painters.py` (pure pycairo, no GTK — headless-testable) holds one painter per overlay type; `desktop/overlay_engine.py` (the only `gi`/GTK module) owns the window + render loop and a gi-free `--render-png` mode for headless/on-device visual checks. Communication with the Flask backend is via `data/overlays.json` polled by mtime every ~1 second. Six overlay types are supported: `rotation_list` (the between-songs home screen — heading, stats, singer list with status badges/paid hearts, page cycling), `ticker` (scrolling bar; `source='rotation'` composes the "up next" text directly from the rotation cache; loops seamlessly — a configurable `loop_separator` glyph, default `♪`, is appended to form a repeating unit that tiles back-to-back so there's no blank gap after the last singer), `static_text`, `image`, `countdown`, and `qr_code`. Each overlay has an independent `show_over_video` flag — when false it is hidden during karaoke playback (e.g. the rotation list) and shown when playback stops. The `karaoke_playing` state is set by the play/control routes and a `MpvManager.on_karaoke_end` callback.

**Partial redraw + reserved top strip (4K frame-drop fix, 2026-07):** the render loop invalidates only each **animated overlay's own bounding box** (`queue_draw_area(*painter.bbox())`), not the whole window. Previously every ticker frame called `queue_draw()`, forcing the compositor to re-blend the entire screen — including the 4K video region — 30×/s, which cost measurable frame drops on the N97 iGPU. Complementing this, the karaoke video is rendered **below a reserved top strip** (`video_top_margin_px`, default 80): `mpv_manager` launches mpv borderless at `--geometry=<W>x<H-margin>+0+<margin>` (was `--fs`; margin 0 restores fullscreen for rollback), so a top-strip ticker's damage rect never overlaps the video window and the compositor stops re-blending video pixels for the ticker entirely. This is a **persisted cross-process contract, not runtime IPC**: kj-controller writes `video_top_margin_px` into `overlays.json` (`OverlayManager.set_video_top_margin`, at startup) and sizes the video from the same `config.py` value; the overlay engine reads that strip height back out (`load_config` injects it into each ticker's config as `_strip_h`) and a `position:'top'` ticker sizes its bar to **fill** the strip — so there's no wallpaper gap between the ticker and the video, and the ticker's damage rect is exactly the reserved strip. Both sides independently read one persisted setting; `video_top_margin_px` is the single source of truth for both the video geometry and the ticker height, so they can't drift. VLC honours the same strip (device-validated 2026-07): it launches windowed and — because it maps its video window only once a song plays and ignores its own geometry CLI flags — `VlcKaraokePlayer._position_window` places the window **per-play** with `wmctrl`, matched by the unambiguous `VLC media player` title (the filler VLC is audio-only with no window; VLC leaves `_NET_WM_PID` unset, so the title is the only key). It drives a short **closed loop** (request → settle → measure → adjust the next request by the observed error) until the window lands within 2px of target — needed because xfwm4 offsets wmctrl moves by a fixed frame-extent amount *and* VLC nudges/resizes its own window while a 4K file loads, so a single measure-and-correct can act on a stale position. `margin_px <= 0` restores fullscreen for both engines (clean rollback). mpv remains the default and the only engine that can *hardware-decode* 4K on this box — VLC 3.0's VAAPI decoder never engages, so VLC always software-decodes (fine at 1080p, glitchy at 4K).

### Singer Rotation System

The rotation system manages the singer queue during live karaoke shows, with an offline-first architecture:

```
┌─────────────────┐                     ┌──────────────────┐
│  KJ Controller  │  background push    │  Google Sheet     │
│  rotation.py    │────────────────────►│  (backup mirror)  │
│  rotation_store │                     │  (optional)       │
│  .py (SQLite)   │◄── emergency pull ──│                   │
│                 │                     └──────────────────┘
│  After mutation:│
│  writes cache   │
│        │        │
│        ▼        │
│  /tmp/rotation  │     reads every 3s  ┌──────────────────┐
│  _cache.json    │◄───────────────────│  Conky Display    │
│                 │                     │  rotation_data.py │
└─────────────────┘                     │  rotation.conkyrc │
                                        └──────────────────┘
                                                │
                                        ┌───────▼──────────┐
                                        │  HDMI Output      │
                                        │  (singer queue    │
                                        │   on screen)      │
                                        └──────────────────┘
```

**Data flow:** SQLite is the source of truth (`~/kjdata/rotation.db`). `RotationManager` delegates all CRUD to `RotationStore` (SQLite) and optionally syncs to Google Sheets via `SheetSync` (background thread, every 30s). After every mutation, the manager bumps the `rotation_rev` counter and writes a local JSON cache to `/tmp/rotation_cache.json`. The conky display reads this cache every 3 seconds. The system works fully offline — Sheet sync is optional and gracefully handles network failures.

**Undo/redo:** History is server-side and shared across all KJ devices, so it survives a service restart and reflects every writer (singer self-submissions, downloads, other tabs) — unlike the old per-browser snapshot stack that silently overwrote concurrent changes. Before each *meaningful* mutation `RotationManager` checkpoints the full rotation onto the `rotation_history` undo stack (capped at `MAX_HISTORY`, redo stack cleared); background tracking updates are not checkpointed. `/rotation/undo` and `/rotation/redo` preview a `diff_entries` summary before applying, and the apply is guarded by `expected_rev` so a change between preview and confirm is rejected as `stale`. Restores preserve `created_at` and live file-link fields; archiving a night clears the history.

**UI features:** The KJ Controller web UI shows the rotation queue with status badges, preparation badges (READY/DOWNLOADING/URL/UNLINKED), action buttons (Singing, Done, Next, plus more status options), drag-and-drop reordering via drag handles, and inline editing (Shift+click — shift-clicking the song text lands the cursor in the song field, a singer name in the singer field; deletion is done from the Delete button in edit mode, there is no click-to-delete gesture). The "Add Singer" form includes a search-as-you-type dropdown that queries local catalog, Karaoke Nerds, and Divebar — selecting a result adds the singer with the file linked or download queued in one action. Divebar cross-referencing works by searching the Divebar catalog with the same query, then matching results to KN tracks locally by (artist, title, brand_code). The media index search also strips punctuation for fuzzy matching. The search dropdown renders identically to the KN panel with community/preferred badges. The Play button auto-advances rotation status: sets the current entry to "Now Singing" and the next entry to "Up Next". Edit mode (inline editing) is isolated from global keyboard/click handlers and polling — the 10-second rotation poll skips re-render while an entry is being edited.

**Conky display:** A full-screen 1920x1080 conky window (`rotation.conkyrc`) renders the queue with gold singer names, colored status badges matching the exact sheet status text, and song info. Uses faux transparency via a wallpaper background image (`rotation-bg.png`). Runs as the `rotation-display` systemd service.

**Reordering:** Drag-and-drop in the UI calls `POST /rotation/move` with `{id, new_position}`. The store atomically shifts positions — no delete+insert, so entries can't be lost mid-operation.

**File linking:** Rotation entries can be linked to media files from the catalog (`POST /rotation/link`). Duration is looked up from MediaIndex and stored in the entry. Only yt-dlp downloads carry an index duration, so `RotationManager.get_rotation()` queues any linked entry still missing one for a background probe (`mediainfo.probe_media_info` — handles CDG zips; one nice-10 worker thread, each path once per process). The result is written via `set_duration_if_missing` (never overwrites, and skipped if the entry was re-linked) and cached back into the media index; rev bumps are coalesced (≤1 per 3s) because each one makes every UI refetch `/rotation`. This enables estimated sing times (shown in the UI) and one-click playback from the rotation view. The unified search dropdown can also link files at add time, and `POST /rotation/download-and-link` queues a download (Divebar or YouTube) that auto-links to the rotation entry on completion. Each entry tracks `download_source`, `download_status`, `download_id`, and `url_fallback` for preparation status.

**Download source classification:** Divebar serves either a GCS community-mirror URL (fast) or a Google Drive URL (slower, original storage) per file. `divebar.classify_download_url(url)` inspects the host and returns `'gcs'` / `'drive'` / `None`; every divebar enqueue site stamps `source_detail` on the queue item, and `/status` surfaces it on both the `download_queue` items and the per-entry `rotation_downloads` map. The KJ admin UI uses this to render distinct badges (`GCS DL` / `DRIVE DL` / `YT DL`) on the rotation prep-badge and a coloured source pill in the download-queue panel.

**On-disk extension (`utils.divebar_ext`):** the format of a Divebar file is not always `.mp4` — the GCS mirror is mostly `mp4` and `zip` (CDG+MP3), plus some bare `cdg`/`mp3`. The download worker derives the on-disk extension from the **resolved download URL path**, which the GCS mirror always carries URL-encoded (e.g. `…/CKK%20-%20Incubus%20-%20Admiration.zip`); when the URL has no usable extension (Drive URLs don't) it falls back to the catalog `format` the frontend threads through, then to `.mp4`. `divebar_ext` only ever returns a known media extension (`config.MEDIA_EXTENSIONS`). This matters because `playability.classify_kind` keys purely off the extension: a CDG zip written as `…​.mp4` is classified `video`, fails the ffprobe integrity gate, and is deleted — surfacing as "Download failed". With the correct `.zip` extension it validates via the existing `cdg_zip` path (extract + CDG + audio decode) and lands cleanly. All three enqueue sites (`divebar_download`, `download_and_link_rotation`, `approve_sing_request`) call `divebar_ext` and pass it to `build_divebar_filename(..., ext=…)`.

**Configuration:** `rotation_db_path` (default: `~/kjdata/rotation.db`) is always used. `rotation_sheet_id` + `rotation_credentials_file` in `config.json` are optional — if present, Sheet sync is enabled. `rotation_sync_interval` (default: 30s) controls push frequency.

### Public Singer Request Form

Singers submit song requests from their own phones via a QR code instead of handing the KJ a paper slip. See [archive/2026-04-18-public-request-form-design.md](archive/2026-04-18-public-request-form-design.md) for the full design spec.

```
   Singer's phone          Cloudflare tunnel           kj-controller (Flask)
 ┌──────────────────┐   ┌──────────────────────┐    ┌─────────────────────┐
 │ Scan QR → /sing/ │──▶│ sing.nomadkaraoke... │───▶│  sing_bp  /sing/*   │
 │   (token in URL) │   │   no Access policy   │    │  (token gate, rate  │
 └──────────────────┘   └──────────────────────┘    │   limit per IP)     │
                                                    │                     │
       OR venue wifi                                │  routes_bp          │
 ┌──────────────────┐       travel router           │  /rotation/requests │
 │ http://<ip>/sing │──▶ DHCP-reserved LAN IP ─────▶│  (KJ admin, gated   │
 └──────────────────┘                               │   behind Access)    │
                                                    └──────┬──────────────┘
                                                           │
                              ┌────────────────────────────┼───────────────────┐
                              │  host guard: sing.* host → sing_bp only        │
                              └────────────────────────────┬───────────────────┘
                                                           ▼
                                                 ~/kjdata/rotation.db
                                                  (sing_requests table +
                                                   rotation_meta token rows)
```

**Public routes** (`sing_bp`): `GET /sing/`, `GET /sing/search`, `POST /sing/submit`, `POST /sing/validate`, `GET /sing/status/<id>`, `GET /sing/now`, `GET /sing/rotation`. All except `/` and `/validate` require a valid, enabled event token — provided as `?t=<token>` in the QR URL and kept in a session cookie. Rate limiting: 5 submits / 5 min per IP on `/submit`, 10 attempts / 5 min per IP on `/validate` (separate bucket so legit submissions aren't blocked by a brute-force scanner).

**Public host mounts `sing_bp` at root:** on `sing.nomadkaraoke.com` the QR target is `https://sing.nomadkaraoke.com/?t=XXXX` — no `/sing/` segment for singers to read off the screen. `install_public_host_rewriter` (in `sing.py`) is a small WSGI middleware that prepends `/sing` to `PATH_INFO` when `Host` matches the configured public-host set. The blueprint stays mounted at `/sing/` internally so the admin host (`nomadpc.local`, `kjbox.nomadkaraoke.com`) — where `/` is the KJ controller UI — keeps working unchanged. Both `create_app()` and `start_app()` install it; the duplication is tracked as a follow-up consolidation.

**Event token:** a 4-digit numeric code (`0000–9999`). Short enough to read off the venue screen and type on a phone numpad; brute-force-protected by the `/validate` rate limiter. `regenerate_token()` never returns the same code twice in a row.

**No-token visitor flow:** `GET /sing/` (or `/` on the public host) when the store is enabled but no valid token is present renders a code-entry form instead of the old "closed" message. The form auto-submits on the 4th digit via `POST /sing/validate` and redirects to `/?t=XXXX` on match. The "closed" template branch is now only used when the KJ has actually paused requests (`store.is_enabled() is False`).

**Admin routes** (on `routes_bp`): `/rotation/requests/*` — list, approve, edit, reject, config (token + flags), and `qr.svg` QR generator. Never mounted under `/sing/*`, so they cannot leak via the public tunnel.

**Host-based route guard:** a Flask `before_request` hook on the app reads `sing_public_host` (+ aliases) from `config.json`. If the incoming `Host` header matches, only endpoints registered on `sing_bp` are allowed; everything else returns 404 — defence-in-depth in case an endpoint is accidentally added elsewhere.

**Event token lifecycle:** stored in `rotation_meta` as `request_token` + `request_token_enabled` + `request_auto_approve`. Regenerated automatically when the KJ archives a rotation, and manually from the Requests settings modal. Sleep-mode entry disables requests; exit does **not** auto-re-enable (prevents surprise re-opening).

**Approval dispatch:** `approve_sing_request(app, req, skip_download=False)` in `routes.py` creates a rotation entry based on `source_type` — `local` uses `rotation.add_entry(..., file_path=...)`, `divebar|youtube|kn` adds an entry + queues a download on the existing worker, `make` creates a `Being Made (!)` entry and attaches the request's submit-time gen job (or starts one via `GenClient` if none). `skip_download=True` (route reads it from JSON body) suppresses the download for the `divebar|youtube|kn` branch and creates an unlinked entry — used when the KJ has previewed the pasted YouTube URL and wants to attach a different file via the rotation 🔗 button. Auto-approve on submission calls the same helper inline (always `skip_download=False`). `sing._auto_approve_song` is the single auto-approve path for `/sing/submit`, singer song changes (`/sing/requests/<id>/change` — an approved original gets a superseding request that, with auto-approve on, is approved immediately and takes over the original's slot via `routes.apply_supersede`; a still-pending original is edited in place and re-tried) and make-its. It sets `sing_requests.auto_status='in_progress'` while running (the KJ Requests panel shows "Adding automatically…" with no actions; the approve/reject routes 409 via `auto_approve_in_progress`, which treats rows older than 120s as stale and hands them back) and `'failed'` + `auto_error` on failure (panel shows "⚠ Needs you: <reason>"). Reorders set the same fields. Tip claims are never auto-approved.

**Grouped search + `kj_pick` (Phase A, 2026-04-23):** `GET /sing/search` returns `{songs: [{artist, title, version_count, in_library, versions: [...]}]}` — one group per unique `(artist, title)` after normalization (feat./paren/apos/punct/WS stripping). `_group_search_results` in `routes.py` does the collapsing (groups also carry standalone GCS-mirror files as KN-shaped versions with `kn.divebar` + `mirror_only`; file-quality tags like `(MPX)`/`[HM]` are ignored via `result_group_key`, grouping-only — `group_key` is also the persisted stats `song_key`); the KJ's KN panel uses the same grouping (`include_disc_only=True`), while rotation search still receives the flat shape via the kwarg default. The singer's "Auto-select best version" CTA (wording updated 2026-09-22; formerly "Let the KJ pick") submits `source_type="kj_pick"` with the full `versions[]` snapshot in `source_meta`. The admin approval route (`POST /rotation/requests/<id>/approve`) then accepts `{version_index}` — `_pick_version_from_kj_pick` translates the picked version into concrete `source_type/ref/meta` fields, `SingStore.update_request_source` writes them back, and `approve_sing_request` dispatches normally. With auto-approve ON, `resolve_kj_pick_best` binds the snapshot's highest-priority version (identical ranking to the admin picker's ⭐ BEST and the rotation-link search's gold "Best" pill — all three flow through `version_priority.rank_version` with the same config) before the same approval helper runs.

**Per-version expander (Phase B, 2026-04-23):** `static-sing/sing.js` `renderSearch` gained an inline expander that splits the `versions[]` snapshot into 4 fixed-order sections (library → divebar → online → community). Purely client-side: the backend contract is unchanged from Phase A. A "Pick this version →" button on each candidate submits a direct `local` / `divebar` / `kn` request (not `kj_pick`), so auto-approve continues to work and the admin sees a standard one-tap Approve. Long paths (local.path, divebar.drive_path) render inside a `<details>` block with `word-break: break-all` monospace. A one-time "Commercial vs Community" explainer appears on the first expand and dismisses via localStorage key `sing_rules_commercial_community_seen`.

**Tip-for-heart + duet partner matching (2026-09-23):** `POST /sing/tip-claim` files a `source_type="tip"` meta-request (like `reorder`, never auto-approved) after the singer tips through a handle from `GET /sing/tip-info` (config: `sing_tip_venmo|cashapp|paypal|url`, `sing_tip_priority_threshold`). The admin approve route branch calls `apply_confirmed_tip` — hearts (`paid`) every active entry the singer appears in and, at/above the threshold, applies the singer-level `+1 priority_bias` (same as the rotation bump-up button). Duet partners: `GET /sing/singers` lists tonight's known singer names (KJ-typed "A & B" duet labels split into individuals) for the partner editor's "👥 Existing singer" picker (v0.110.0 — replaced the always-visible tap-to-add chips), and `/sing/submit` canonicalizes typed partner names via `sing.match_known_singer` (folded-exact → unambiguous-first-name → length-scaled Damerau-Levenshtein) so rotation's exact-string singer identity doesn't sprout near-duplicates.

**Empty-state triage + make-request toggle (Phase C, 2026-04-23; reworked 2026-09-24):** When `/sing/search` returns `songs: []` and the query ≥ 3 chars, `renderEmptyStateTriage()` shows "Generate on demand" (artist + title → `source_type=make`; renamed from "We'll make it for you" 2026-09-26 so it doesn't sound like a person makes it) and "Paste a YouTube link". The old make-it-yourself card (external link to gen.nomadkaraoke.com) was removed 2026-09-24. Under non-empty results a "Not the version you wanted? Generate it on demand" link opens the same make card. The KJ controls the make card's visibility via a new `sing_accept_make_requests` meta flag (`rotation_meta` table, default on) exposed on `GET/POST /rotation/requests/config` as `accept_make_requests`. The same flag rides on `GET /sing/search` responses and the landing template dataset so the UI has it before the first search. `POST /sing/submit` enforces the flag server-side (400 `make_requests_disabled`) as defence-in-depth against stale clients.

**Singer make-it flow (2026-09-24/25):** karaoke-gen's customer job submission inside the singer UI, reusing gen's backend ([plan](archive/2026-09-24-singer-make-it-auto-flow-plan.md)).
- **Account:** the singer verifies their email with a 6-digit code (`/sing/make/send-code` → `/verify-code` → gen `POST /api/kjbox/auth/*`, partner secret `gen_kjbox_secret` → `X-Kjbox-Secret`, which also exempts venue sign-ups from gen's per-IP signup cap). The resulting gen **session token stays on the box** (`sing_gen_accounts`, per `device_id`); the phone only sees the email. A gen 401 later forgets it (re-verify).
- **Song + audio (`static-sing/make.js`):** gen's match-judge via `/sing/make/check` (fast pass in parallel with the search, full pass when needed; "Corrected to X — undo" / "Did you mean…?"), then `/sing/make/search` = quiet +1 show credit (`/api/kjbox/credits/show-credit`, idempotent per device/night/song — "free at the show") + gen `search-standalone`. Categories / best pick / confidence tiers are ported from gen's `audio-search-utils.ts`, and results are presented like gen's Choose Audio step (v0.118.0): hero card with the in-torrent **Filename**, Release, format + High/Medium/Low avail. badge, `[release_type / year / label / edition / media]`, "Wrong track?" / "Title match"; other options grouped by coloured category with counts, matching filenames sorted first, "+N more". YouTube-link fallback via gen `validate-url`. No audio edit, no private delivery, no customisation.
- **Submit:** `/sing/submit` (`source_type=make`, `source_meta={search_session_id, selection_index}` or `{youtube_url}`) creates the job on the singer's account (`create-from-search` / `create-from-url`, `X-Client-Id: kjbox`) BEFORE the request row exists, then the request skips the approval queue: the entry is added as **`Being Made (!)`** with the job attached (`make_jobs.attach_on_approve`). Per-device cap `sing_make_max_per_device` (3/night). A make can't be the target of a "change song".
- **Completion:** `GenPoller` links only the `NOMAD-#### - …` master once master-sync pulls it; `complete_gen_job` flips `Being Made (!)` → `Waiting` (never other statuses, never over a KJ's manual link). Lyrics review: the singer gets gen's review email (one-click sign-in link for kjbox jobs) and the KJ has the NEEDS REVIEW badge — first wins; an unreviewed song just stays at the bottom.
- `/sing/my-requests` adds `make` (and drops the queue estimate) until the video is linked: `making` → `review` (awaiting lyrics review) → `review_self` / `review_host` (review opened by the singer / by the KJ — gen `state_data.review_started_by == "admin"`, stored as rotation `gen_status` `in_review` / `host_review` by `map_gen_job`) → `rendering` (rendering + master-sync, "~10 minutes"); `needs_host` = audio pick/trim needed or the job failed. In the review phases My songs shows "**Tap here** to review it yourself": `POST /sing/make/review-link/<request_id>` (`{edit_token, device_id, locale}`) → gen `POST /api/kjbox/jobs/{job_id}/review-link` as the device's gen account → a one-click sign-in URL to that job's review (409 `not_in_review` once done). The KJ badge shows IN REVIEW for both in-review states. Singer cancel doesn't cancel the gen job (they still get their video).
- **Quick version (2026-09-26, v0.122.0):** gen also renders a rough **scrolling-lyrics draft** for kjbox jobs a few minutes after the audio lands (gen `backend/services/quick_version/`, a port of `fastgen/`; `state_data.quick_version`, `file_urls.quick.video_mp4`). `GenPoller._sync_quick` polls every 10 s (`QUICK_FAST_POLL_SECONDS`) while one is on its way (gen `separating`/`rendering`, or a singer make-it still `processing`), then downloads it (`GenClient.download_quick_version`, admin token) → `media.import_upload` → `QUICK` version label → row in the new `gen_quick_versions` table (keyed by gen job id, NOT a rotation column — undo snapshots restore entries wholesale; status `downloading → ready → chosen → upgraded`, or `failed`, max 3 download attempts) → `quick_ready` web push to the singer. My songs shows `quick: ready` as an offer card (▶ Preview via preview source `entry_quick`, resolved server-side; **⚡ Sing it now** → `POST /sing/make/use-quick/<request_id>` with the edit_token → `RotationManager.use_quick_version` links it, `Being Made (!)` → `Waiting`, undoable). `complete_gen_job` **swaps in the NOMAD master** when the linked file is still the chosen draft and the entry isn't Now Singing/Done/Left (→ `upgraded`); otherwise the draft stays. KJ UI: `⚡ QUICK READY` badge (click → `POST /rotation/use-quick`) and `⚡ QUICK` on a linked draft (`entries[].quick` from `_add_quick_versions`). Config `make_quick_version_enabled` (default true) turns off download + offer; `GET /sing/event-info` still reports `make_quick_version`, but since the one-screen make-it (v0.142.0) the singer UI no longer pre-announces the quick version; the My songs offer card is where singers meet it.
- **Quick version with no lyrics (2026-11-06, v0.150.0):** gen's quick render looks lyrics up on LRCLIB by the job's exact artist/title, so a decorated title ("… (Orchestral Version Live From Sound City)") can miss and the draft only shows "(lyrics unavailable)" (`gen_quick_versions.lyrics_tier = 'none'`). The KJ UI then shows a red **⚠ NO LYRICS** badge on the rotation row, plus a **⚠ No lyrics, add them** button in Now Playing when that file is playing. Both open the *Add lyrics to the quick version* modal: `GET /rotation/quick-lyrics/search?id=<entry>[&q=]` searches LRCLIB (default query = artist + title with trailing `(…)`/`[…]`/`- Live …` stripped) and returns the video's duration; synced results whose duration is within 4 s of the video get line timing on by default, others are flagged and default to a steady scroll. The KJ can also paste plain text or LRC. `POST /rotation/quick-lyrics {id, lyrics, use_timing}` (`quick_lyrics.py`) re-renders **only the video track** with fastgen's crawl code (loaded by path from `fastgen/fastgen.py`), stream-copies the existing audio, swaps the file in place (same path and media id, so the entry and QUICK label stay linked) and records the new `lyrics_tier` (`synced` / `constant`). It renders one at a time (409 while busy). mpv keeps playing the old file it has open, so the modal offers **Play it again from the start** when the song is on.

**Simple KJ Mode (2026-05-28):** Persistent `kj_simple_mode` flag in `sing_meta` (default off) shrinks both the singer SPA and the KJ UI to the bare minimum needed for a stand-in operator running a QR-only show. Server-side, `POST /sing/submit` narrows the source allowlist to `{local, divebar, kn}` (400 `simple_mode_disabled_source` on `youtube`/`make`/`kj_pick`) — defence-in-depth against stale singer PWAs. The flag rides on `GET /status` (2s heartbeat poll) so the KJ UI applies `<body class="simple-mode">` automatically; the same flag ships on `GET /sing/` template context (`data-simple-mode` on `#sing-root`) and `GET /sing/search` responses for the singer SPA. KJ-side CSS hides the right column (KN/YT/Divebar/Upload/Songs/Browser), the rotation manual-add controls, the overlay panel, and every System subsection except the Mode toggle itself. Singer SPA suppresses the empty-state triage cards (paste YouTube / ask KJ / DIY-via-gen) — replaced by a single "We don't have that one. Talk to the KJ." message — and removes the `kj_pick` deferral on multi-version songs (the singer must pick a specific version). Toggle UI is a switch in `templates/index.html`'s System → Mode subsection, wired to `toggleSimpleMode()` in `app.js` which POSTs to the existing `/rotation/requests/config` endpoint.

**QR-overlay auto-sync:** `qr_code` overlays with `config.follow_event_url=True` are automatically updated to point at the current event URL whenever the token changes. They are also updated on boot and whenever an overlay is created, updated or imported. KJs opt in with the "Point at the singer link" checkbox in the overlay editor. The same sync publishes the display form as the top-level `event_url` in overlays.json, and the overlay engine substitutes it for `{url}` in overlay text.

**Short links (kjbox.cc):** the public QR target is `http://kjbox.cc/<token>` (`sing_short_url_base`). A Cloudflare redirect rule 302s it to `sing.nomadkaraoke.com/?t=<token>`, so the box never serves `kjbox.cc`. The local QR target is `http://l.kjbox.cc/` (`sing_local_short_host`). That name resolves to the box's LAN IP through the GL.iNet router's DNS, and Caddy serves it over plain HTTP. On that host `_extract_token` implies the current token, but only when the request is not tunnel-borne (no `CF-Connecting-IP`/`CF-Ray`) and the client IP is private. QR payloads are uppercased when safe (`sing.qr_data`), which lets the code use QR alphanumeric mode and fit in 21×21.

**Singer UI** lives under `static-sing/` (separate tree from the KJ UI's `static/`) and is served from `sing_bp`'s `/sing/static/*` URL path. Minimal vanilla-JS SPA with four steps: landing → identity (name + phone, persisted to `localStorage`) → search → confirm → confirmation that polls `/sing/status/<id>` every 15s.

Additional `static-sing/` assets added in sub-project #4:
- `static-sing/sw.js` — service worker. Handles `push` + `notificationclick`. Shell cache for offline page render. Served dynamically at `/sw.js` (rewritten internally to `/sing/sw.js`) on the public host with scope `/`, and at `/sing/sw.js` with scope `/sing/` on the admin host. `sing.js` detects the base path at runtime from `window.location.pathname` and registers accordingly.
- `static-sing/manifest.json` — served dynamically by `GET /sing/manifest.json` (or `/manifest.json` on the public host) with the current token injected into `start_url`. `start_url` / `scope` are host-aware: `/` on the public host, `/sing/` on the admin host.

**Response shape change (sub-project #4):** `GET /sing/status/<id>` now includes `estimate` and `now_playing` sub-objects. Legacy top-level `position`, `estimated_wait_s`, `queue` keys are kept for the client rollout window.

**Duet partners + multi-song done screen (2026-05-15):** Singers can attach up to 3 duet partners (name + optional phone) on the confirm screen via a new `additional_singers TEXT NULL` column on `sing_requests` (JSON array). `POST /sing/submit` validates the field (max 3, name required, phone format optional). `approve_sing_request` builds a `singers=[primary, …partner_names]` list and passes it to `rotation.add_entry(...)` — the existing `singers_json` plumbing on `rotation_entries` joins names with ` & ` for the legacy `singer` text column and persists the structured list. KJ admin approval card renders a duet block with `sms:` links for partner phones. The singer's done screen now lists all their submitted requests via a new `GET /sing/my-requests?ids=…` endpoint (max 20 ids per call, returns `{now_playing, requests:[{request, estimate?, performed}]}`) and includes a "+ Request another song" button that resets song-picking state while preserving identity. Request ids are tracked in `localStorage` (`sing_my_request_ids`) scoped per token so yesterday's ids don't leak into a new event. Partner phones are display-only (no push subscriptions for partners) — the KJ texts them manually from the admin card.

**Singer session provenance + smarter Merge (2026-08-13):** Motivated by the "two Chailas" incident (a self-registered singer vs a duet-partner label typed into someone else's request looked like two people). Every `/sing/submit` and `/sing/requests/<id>/change` now stores the submitting device's `User-Agent` on a new `sing_requests.user_agent` column. `routes._add_singer_session_info(singer_stats)` (called alongside `_add_last_sang_to_singer_stats` in `GET /rotation` and every singer action response) attaches a `session` block to each singer by matching their rotation-entry ids to linked requests via `SingStore.get_requests_for_entries(entry_ids, night_started)` (night-scoped, fails closed like the SMS phone lookup): `origin` is `singer_ui` (owns a linked request whose `singer_name` is theirs → `has_device`, carries `device`/`phone`/`request_count`/`sources`), `duet_partner` (only appears in another request's `additional_singers`), or `kj_added` (no linked request). The frontend shows a 📱 icon only on `singer_ui` singers (click → device-details popup) and replaces the inline Merge dropdown with a modal: searchable singer list (device-linked first), then a confirm step spelling out KEEP vs REMOVE, combined sung/queued totals, and a real-device warning + **Swap** that defaults the keeper to the phone-linked singer. `ua_parse.py` turns the raw UA into a friendly summary (Android UAs also yield the model, e.g. SM-S911B; iOS exposes only "iPhone").

**Done-screen ordering + sung-song clearing (2026-07-17, v0.88.0):** The "Your songs tonight" list previously rendered in submission order (the client passes its `localStorage` id list to `/my-requests`, which echoes them back in that order) and never dropped sung songs (a `sing_request` stays status `approved` after its rotation entry is sung, and `get_rotation()` returns the ACTIVE queue only, so the sung entry got a `position=None` estimate and lingered as "Added to the queue" all night). Fix: `/my-requests` now sets a per-item `performed` boolean — for a linked entry not in the active queue it looks up `rotation.store.get_entry(...)` and marks `performed=True` when the entry is Done/Left (no estimate attached). The client (`sing.js`) sorts the active list into sung order (now singing → queue position → awaiting-KJ) and moves performed songs into a collapsed **"✓ Already sung tonight (N)"** section that's read-only (no cancel/change/reorder). `performed` songs are excluded from `_liveSongs`, so the persistent "🎤 My songs (N)" bar count and boot smart-restore ignore them (a singer who has sung everything lands on the request screen, not a stale list).

**Persistent singer rename via device aliases (2026-08-27, v0.97.0):** A singer's display name is free text they type on their phone and cache in `localStorage`, re-sent verbatim on every submission — so a rename (KJ-side or the singer's own) used to be lost the next time that device added a song, and the singer re-split under their old name. Fixed with a stable device identity + an alias mapping. The singer SPA generates an opaque `device_id` once (crypto-random, `localStorage: sing_device_id`) and sends it with every `/sing/submit`; it's stored on a new `sing_requests.device_id` column. A new `singer_aliases` table (`device_id` PK → `canonical_name`) is consulted at submit time — if the device has an alias, it overrides the typed name. Aliases persist across nights on purpose (a regular keeps their chosen name; `device_id` is stable per browser, so there's no cross-night id-reuse hazard). **Two write paths:** (1) **Singer self-service** — `POST /sing/rename` takes the device's own `{id, edit_token}` list, rewrites the rotation entries + requests it proves ownership of (`RotationStore.rename_singer_in_entries`, tolerant + duet-aware), and upserts the alias; the SPA exposes it as an "edit name" affordance on the landing, search, and done screens (the landing "switch" link now also `POST /sing/forget`s the alias, since it means a *different* person on the same phone). (2) **KJ-side** — `rename_singer_route`/`merge_singers_route` call `SingStore.persist_rename(old, new, night_started)`, which aliases every device that submitted under the old name tonight and rewrites those requests' `singer_name` so session provenance keeps matching. Both paths are best-effort on the alias write — a failure there never fails the rename itself.

**Re-joining a singer from a new tab or phone (2026-11-05, v0.147.0–v0.148.0):** Safari private tabs (and cleared browsers) give a singer a fresh `device_id` per tab, so My songs went empty. Two ways back: (1) the phone itself — `POST /sing/identity/claim` on the name screen aliases the device to tonight's singer of the same (folded) name; (2) the KJ — the phone shows a per-night 4-digit code (`device_link_codes` table) on My songs, and the KJ's **Link phone** button on a singer posts it to `/rotation/singer/link-phone`, which writes a `kj`-origin alias; the phone's 5 s `/sing/link-code` poll then adopts the name and the singer's edit tokens. A host link only counts if made tonight (aliases outlive the night). The singer page shows **🔄 Switch singer** (with a confirm) on search and My songs; it clears the phone's stored request ids too.

**Editable venue notices + Contact us + search auto-correct + community folding (2026-09-26, v0.119.0):**
- **Notices:** `footer_settings.notice_defs` = `{key: {icon, text}}`, validated by `SingStore._clean_notice_defs`. A pre-built key (`FOOTER_NOTICE_KEYS`) may override its icon and/or text; blank text keeps the translated default, with its emoji unless the icon is overridden. KJ-authored notices are `c-<id>` keys (max 12) and need text; an emptied or deleted one is also removed from `notices`. `notices` stays the ordered list of switched-on keys (legacy list-of-keys configs load unchanged). KJ UI: an editable list with an on/off tick, emoji, wording, ↑/↓ and ✕ (own notices only), plus "+ Add notice". The highlighted "A note from your host" message is separate.
- **Contact us:** `social.phone` (`_PHONE_RE`, 7–15 digits, `tel:` prefix stripped). The singer footer splits into **Follow us** (left) and **Contact us** (right, email + phone). House rules (Rotation tab) now render directly under the rotation card, above the notices and socials: `#sing-rules-footer` comes before `#sing-event-footer` in `sing.html`.
- **Search auto-correct:** when `/sing/search` returns no songs, `sing.js` calls `GET /sing/search/resolve?q=` (token-gated, 20 per 5 min per device, cached per query). That calls gen `POST /api/kjbox/catalog/resolve` (partner secret; one Gemini call that splits the free text into artist/title and fixes typos). A confident cosmetic or content verdict re-runs `unified_search("<artist> <title>")`, and if that finds songs the singer sees them under "✓ Corrected to X — you typed "…". Undo" (Undo shows the typed search again, with its empty-state triage). An ambiguous verdict shows "Did you mean…?" chips instead. gen being offline or unconfigured changes nothing.
- **Search tidy + make-it pre-fill (2026-09-27, v0.123.0):** gen's resolve now runs its job-flow `judge_match` catalog tidy on the AI's split, so the singer sees gen's own wording: "Tidied to X · keep what I typed" (`kind: cosmetic`) or "Corrected to X — you typed … · Undo" (`content`). `/sing/search/resolve` returns `{corrected, kind, typed, songs, split}` even when the corrected search finds nothing (`songs: []`; a case-only tidy skips the re-search), or `{split}` when gen only split the query. `sing.js` pre-fills the make-it form (`state.makeArtist/makeTitle`) from the active correction, or the typed split, and only overwrites fields still holding the last pre-fill.
- **Community release already on the SSD:** `routes._fold_community_into_local` runs after `_suppress_mastered_kn_tracks` and generalises it from NOMAD to every brand. It drops a KN **community** YouTube track when exactly one local **video** file has the same normalised song key and the same `canonical_brand_for_match` (e.g. KN `KARAR` == `KARAR-093 - The Strokes - The Adults Are Talking.mp4`). The file gets `is_community` (so it ranks in the community tier instead of "unknown", which had put the YouTube copy first and re-downloaded it) and `alt_youtube_url`. Commercial tracks, mirror rows, CDGs and ambiguous matches never fold. At design time about 24k of 63k KN community rows had such a same-brand file on the SSD.
- **Song cards:** a collapsed multi-version card now shows the auto-pick's version, i.e. `versions[0]` in the compact row with Best, pills, brand, availability and a prominent ▶ Preview. "Searching…" is an animated row of colour-cycling notes, and becomes "Checking the spelling…" while resolving.
- **Compact results + filters (2026-10-29, v0.143.0):** song cards became compact rows (title; artist · N versions; 🎵 Original / 🎸 Cover band · brand; Request over ▶ Preview). Tapping a row opens the card detail above. Lists of 6+ songs get single-choice All / Original / Cover band pills and a Best match / A–Z sort; for an artist search (`_searchedArtist`: the most-credited artist whose name is in the query), other artists' songs are grouped behind a collapsed toggle. "Community"/"Commercial" are labelled "Original"/"Cover band" across the singer UI. A "lana del rey" search (83 songs) went from ~24,300px to ~8,700px at 390px wide.

**Footer social links + social-media photo consent (2026-09-24, v0.112.0):** `footer_settings` (the `sing_footer_settings` `rotation_meta` blob) gained `social` (a whole-set-replace map over `SingStore.FOOTER_SOCIAL_KEYS`; URLs must be http(s) — a bare `instagram.com/x` gets `https://` prepended, any other scheme is a 400 — and `email` becomes a `mailto:` link) and `ask_photo_consent`. The singer footer renders the links as an icon row (inline simple-icons SVGs; `sing.js` re-checks the scheme before writing `href`). With `ask_photo_consent` on, the singer is asked once per device (since v0.145.0 on My songs, whose Social media section stays open until answered; before that on the confirm step) ("OK to post photos/videos of you on social media?" — optional), the answer lives in `localStorage: sing_photo_consent` and rides on every `/sing/submit` as `photo_consent`, and My songs offers a change control (`POST /sing/photo-consent`, edit_token-gated). Storage is a `singer_photo_consent` table keyed on the folded singer **name** (rotation identity is the name string), read **night-scoped** (`updated_at >= night_started_at`, fails closed) so a same-name walk-in on a later night never inherits someone's choice. The device re-sends its choice with each night's first request. `routes._add_photo_consent` (part of `_decorate_rotation_entries`) attaches `photo_consent: {name: "yes"|"no"|null}` per entry — one key per duet partner — and the KJ rotation shows a 📷 marker beside each name (green = OK, red struck-through = no; since v0.112.1 unknown is treated as **no consent**; since v0.128.2 it is drawn as an un-struck camera with a dashed amber outline and an amber "?" badge so it can't be mistaken for an explicit no). Clicking it toggles OK ⇄ no (unknown → OK) via `POST /rotation/singer/photo-consent {singer, consent}`. Renames/merges carry the choice (`carry_photo_consent`, called from `persist_rename` and the self-rename path); on a conflict **"no" wins**.

### Singer Web Push (sub-project #4)

- `push_dispatcher.py` hooks into `RotationManager._after_mutation()`. Every rotation mutation triggers a 500ms-debounced dispatch that scans active subscriptions in `sing_push_subscriptions` (scoped to the current event token) and sends `up_in_2` / `up_next` / `now_singing` pushes via `pywebpush` on a 2-worker thread pool.
- Dedup is via a `last_sent_state` JSON column on each subscription — the same `(entry_id, ladder_step)` pair never fires twice. When the target entry changes (previous Done'd, next-closest becomes the new target), the ladder resets cleanly.
- Approve/reject from admin routes bypass the rotation scan and call `notify_request_decision(...)` for immediate singer feedback.
- VAPID keypair auto-generates on first boot in `_bootstrap_vapid_keys` (app.py) and persists to `config.json` (gitignored). Public key is exposed to the singer page via `<meta name="vapid-public-key">`.
- Client registers the SW at a runtime-detected base (`/sw.js?t=<token>` with scope `/` on the public host; `/sing/sw.js?t=<token>` with scope `/sing/` on the admin host) so the SW has the token for constructing `notificationclick` URLs. Dynamic manifest also carries the token in `start_url`.
- Offline events (no internet): singer's page surfaces an honest banner via `navigator.onLine` + consecutive-poll-failure detection. Push itself can't work without internet (FCM/APNS round-trip); the held-tab polling flow remains the fallback.
- iOS Safari requires Add-to-Home-Screen (installed PWA) before push works. The confirmation page detects iOS non-standalone and renders an instructional card explaining the install flow.
- Housekeeping: on event-token regeneration, `cleanup_stale_push_subscriptions` deletes subs on other tokens older than 7 days. Keeps the table bounded.

### Singer submission download fallback

When an approved singer submission's YouTube download fails, the download worker auto-heals instead of surfacing a dead ❌ the KJ must fix by hand (motivated by the 2026-07-09 live incident where a picked "Say My Name" version was a *private video*).

- **The download attempt is the probe.** `media.download_video` swallows yt-dlp errors and returns `(None, None)`, so it now records the reason on `media._last_error`. On failure the single-threaded `_download_worker` reads it and calls `sing_resolve.classify_error`.
- **Advance vs retry.** `unavailable` (private/removed/blocked) → advance to the next ranked candidate version; `transient` (timeout/429/`bgutil`/network, and any *unknown* error) → retry the same candidate up to `MAX_TRANSIENT_RETRIES`, then advance. Bounded by `MAX_CANDIDATES` (3). Because the worker is sequential, retries re-queue (back of line) rather than sleep-blocking.
- **Candidate list.** `approve_sing_request` attaches a ranked YouTube candidate list to the queue item, built from the `versions[]` snapshot via the existing `_pick_version_from_kj_pick` translator + `_ranked_version_indices`. Since binding a `kj_pick` version rewrites `source_meta`, `_preserve_versions_meta` re-attaches the snapshot at both binding sites so the list survives. When the YouTube candidates are exhausted (or YouTube is down, below), `_attempt_cross_source_fallback` rebinds the request to the best local or Divebar version in the snapshot: a local file (or an already-mirrored Divebar copy) completes the item at once; otherwise the item is re-queued as a Divebar download.
- **YouTube breaker** (`youtube_breaker.py`, v0.146.0). Singers are never told a YouTube version "might fail". Instead, a candidate that still fails with a *transient* error after its retries (yt-dlp broken, bot check) trips a breaker, persisted in `rotation_meta.youtube_breaker`. A video-gone error never trips it. While it is open: `/sing/search` and `/sing/search/resolve` (and app v1 through them) drop YouTube-only versions and songs left with none; `resolve_kj_pick_best` prefers local/Divebar; the worker skips the yt-dlp attempt for a sing request that has a local/Divebar version. A daemon thread re-tries a real download of the tripping URL every 30 min (`youtube_breaker_probe_interval_s`); any successful YouTube download closes the breaker. The KJ sees it in YouTube settings (`/youtube/status` → `breaker`, "Retry now" = `POST /youtube/breaker/probe`) and the YouTube health dot turns red.
- **Outcome.** On a successful fallback the request source is rebound (`update_request_source`) so `/my-requests` reflects the version that landed, and the singer gets a `resolved_alt` push. When every candidate is exhausted the entry surfaces the normal terminal ❌ for the KJ plus an `unavailable` push. Non-sing downloads (KJ manual, Divebar) are untouched.

## VNC Screen Preview

The KJ Controller web UI includes a live thumbnail of the Pi's screen via an embedded VNC viewer. This lets the KJ see what's on the HDMI output without a direct line of sight to the display.

```
┌──────────────┐   WebSocket   ┌─────────────┐   TCP    ┌──────────────┐
│  Browser     │◄─────────────►│ websockify  │◄────────►│  RealVNC     │
│  (noVNC)     │   :6080       │ (Python)    │          │  Server      │
│              │               │ Pi-only     │          │  :5900       │
└──────────────┘               └─────────────┘          └──────────────┘
```

### How It Works

1. **websockify** (Python package, added to `requirements.txt`) runs on the Pi as a WebSocket-to-TCP proxy. It listens on port 6080 and forwards traffic to RealVNC on port 5900.
2. **noVNC** v1.6.0 (vendored ES6 library in `static/novnc/`) runs in the browser as an `<script type="module">` import. It connects to websockify via WebSocket and renders the VNC framebuffer into a `<canvas>` element.
3. The thumbnail is **200px wide**, **view-only**, and positioned in the left column of the web UI.
4. The VNC password is entered once and stored in `localStorage` for subsequent sessions.
5. On disconnect, the client auto-reconnects after a 5-second delay.

### Configuration

| Config Key | Default | Description |
|------------|---------|-------------|
| `websockify_port` | `6080` | Port websockify listens on (WebSocket) |
| `vnc_target` | `localhost:5900` | RealVNC host:port to proxy to |
| `websockify_enabled` | `true` | Set `false` to disable websockify |
| `tls_cert` | `certs/cert.pem` | TLS certificate path (enables HTTPS + WSS) |
| `tls_key` | `certs/key.pem` | TLS private key path |

### TLS / HTTPS

When `tls_cert` and `tls_key` point to valid files, both Flask and websockify serve over TLS:
- Flask auto-switches from port 80 to 443 (HTTPS)
- websockify gets `--cert` and `--key` flags (WSS on port 6080)
- The browser uses `wss://` instead of `ws://` (auto-detected from `location.protocol`)

TLS is required because RealVNC's RA2ne authentication uses `crypto.subtle`, which browsers only expose in secure contexts (HTTPS). Certificates are generated via `mkcert` for locally-trusted development/LAN use.

### Platform Behavior

- **Pi (`is_pi()` = true):** websockify is started as a subprocess during app startup. If the `websockify` binary is not found, a warning is logged and the VNC preview is unavailable.
- **Dev mode (`is_pi()` = false):** websockify is not started. The VNC preview section appears in the UI but cannot connect.

### RealVNC Compatibility

- `Encryption=PreferOff` must be set in RealVNC config (`/root/.vnc/config.d/vncserver-x11`) — websockify handles TLS termination, so the VNC-level connection between websockify and RealVNC is unencrypted localhost traffic.
- RealVNC uses RA2ne (RSA-AES, auth type 6) even with `Authentication=VncAuth` set — the setting doesn't remove RA2ne from the offered auth types. The noVNC client handles this via a `serververification` event handler that auto-approves the server's RSA key (similar to SSH host key acceptance on a trusted LAN).

## Frontend Architecture

Single-page vanilla JavaScript app (`templates/index.html`). No build step, no framework. Communicates with the backend via `fetch()` REST calls. Polls `/status` for live player state updates. The VNC screen preview uses noVNC (ES6 module imported from `static/novnc/core/rfb.js`) to render a live thumbnail of the Pi's display.

**Per-song media consent (2026-10-14, v0.131.0):** consent now resolves per performance (`media_consent.py`). For each performer, explicit per-song overrides come first: the requester's own (`sing_requests.media_consent`, via `POST /sing/song-consent`) and the KJ's (`song_media_consent`, keyed `(entry_id, entry_created_at, name_key)` with `'*'` = whole song, via `POST /rotation/entry/media-consent {entry_id, consent, name?}`). If any override says no, the result is no; otherwise any yes means yes. Next comes the night default, and if there's none the answer is unknown, which is treated as no. A song is `postable` only if every performer resolves to yes. The KJ's night-wide `private` choice (film them, send the clips, don't post; v0.161.0) beats all of these: it always resolves to no with reason `private_clips`, reads back from `get_photo_consents` as `consent: "no"` plus `private: True`, and singer-side writes can't replace it. Composite singer labels ("A & B") with no answer of their own are resolved part by part. `_add_photo_consent` also attaches `song_consent: {name|'*': yes|no}` per rotation entry. Every consent and handle change is appended to `photo_consent_events (night, scope, …)`, and `SingStore.get_night_consent_defaults(night)` replays it: the source is `'events'` for nights covered by the log and `'legacy'` (the `singer_photo_consent` rows last updated that night) for earlier ones. `GET /history/night-media?night=` combines this with the Night Log for the `tools/night-clips` Instagram tool. Each song carries `started_at` (play start from `play_events`) and `sung_at` (when it was marked Done, i.e. its end); clips are matched on `started_at` (v0.134.1).
