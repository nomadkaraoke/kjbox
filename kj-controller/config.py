"""Configuration loading, constants, and platform detection."""

import json
import os
import tempfile

# --- Constants ---
MEDIA_EXTENSIONS = {'.mp4', '.mkv', '.avi', '.webm', '.mov', '.mp3', '.wav', '.flac', '.ogg', '.zip', '.cdg'}
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config.json')
APP_DIR = os.path.dirname(os.path.abspath(__file__))

# Karaoke renderer modes — keys accepted by PlaybackCoordinator.switch_renderer
RENDER_MODE_MPV = 'mpv'
RENDER_MODE_VLC = 'vlc'
RENDER_MODES = (RENDER_MODE_MPV, RENDER_MODE_VLC)
DEFAULT_RENDER_MODE = RENDER_MODE_MPV


def is_pi():
    """Detect if running on NomadPi (DietPi on Linux ARM)."""
    return os.path.exists('/boot/dietpi.txt')


def load_config(config_file=None):
    """Loads config from config.json, falling back to platform-appropriate defaults."""
    if config_file is None:
        config_file = CONFIG_FILE
    defaults = {
        "download_folder": os.path.expanduser("~/kjdata/videos"),
        "media_folders": [os.path.expanduser("~/kjdata/videos")],
        "media_index_path": os.path.join(APP_DIR, 'media_index.json'),
        "filler_music_dir": os.path.expanduser("~/kjdata"),
        "log_file": os.path.expanduser("~/kj-controller.log"),
        "youtube_cookies_file": os.path.expanduser("~/kjdata/youtube_cookies.txt"),
        "karaoke_vlc_port": 8080,
        "filler_vlc_port": 8081,
        "karaoke_vlc_password": "karaoke",
        "filler_vlc_password": "filler",
        "audio_devices": {
            "hdmiout": "HDMI Output",
            "hw:0,0": "Analog / 3.5mm jack",
            "usbmixer": "USB Mixer",
        },
        "default_audio_device": "hdmiout",
        "default_filler_track": "",
        "flask_port": 80,
        "external_catalog_db": os.path.join(APP_DIR, 'external_media.db'),
        "external_file_list": "",
        "external_media_mount": "",
        # Power-cycle a hung library SSD through its USB hub (needs the root
        # helper set up, see docs/MINIPC-SETUP.md). False = banner only.
        "external_media_auto_power_cycle": True,
        "media_db_path": os.path.join(APP_DIR, "media_library.db"),
        # LLM parse confidence gate: >= threshold clears needs_review.
        "parse_confidence_threshold": 0.75,
        "master_sync_source": "gs://nomadkaraoke-divebar-files/files/Nomad Karaoke/MP4-720p/",
        "master_sync_dest": "",
        "master_sync_credentials_file": "",
        "master_sync_enabled": False,
        # "" -> derived as http://127.0.0.1:<app_bind_port>/rescan (the app's internal
        # port); NOT flask_port (the public proxy, e.g. Caddy on 80).
        "master_sync_rescan_url": "",
        # Local catalog mirror (KN community + KN full + Divebar index in one
        # SQLite FTS db) — searches serve locally when the mirror is fresh,
        # falling back to the Divebar Cloud Function otherwise. Synced daily
        # by scripts/sync_catalogs.py (systemd/nomad-catalog-sync.timer).
        "catalog_mirror_enabled": True,
        # "" -> <app dir>/catalog_mirror.db
        "catalog_mirror_db": "",
        "catalog_mirror_max_age_days": 8,
        # "" -> derived as http://127.0.0.1:<app_bind_port>/catalog-mirror/reload
        "catalog_mirror_reload_url": "",
        # Original-vocals guide sync: karaoke-gen pushes a padded guide (silence[intro] +
        # vocals) per new NOMAD master to this sibling prefix; the master-sync timer pulls
        # it into NOMAD-vocals-padded/ (where _resolve_vocals_guide looks) to feed the
        # "Original Vocals" slider. ADDITIVE-ONLY (delete_removed False) so the device's
        # existing retro-fit guides — absent from the initially near-empty GCS prefix —
        # are never reconcile-deleted. "" dest -> {download_folder}/NOMAD-vocals-padded.
        "vocals_sync_enabled": False,
        "vocals_sync_source": "gs://nomadkaraoke-divebar-files/files/Nomad Karaoke/vocals-padded/",
        "vocals_sync_dest": "",
        "vocals_sync_delete_removed": False,
        # Master switch for ALL mpv audio processing: rubberband pitch shift AND
        # the original-vocals guide mix. Default False = mpv plays ONLY the raw
        # selected audio track (launched without the rubberband filter, guide never
        # attached, no lavfi-complex), and both UIs (pitch controls, Original Vocals
        # slider) hide. Set True to re-enable both. Disabled for now while the
        # guide mix is being reworked (wrong-track + out-of-sync playback issues).
        "audio_processing_enabled": False,
        "websockify_port": 6080,
        "websockify_listen": "",
        "vnc_target": "localhost:5900",
        "websockify_enabled": True,
        "tls_cert": os.path.join(APP_DIR, 'certs', 'cert.pem'),
        "tls_key": os.path.join(APP_DIR, 'certs', 'key.pem'),
        "kn_preferred_brands": ["KV", "KFN"],
        "divebar_api_url": "",
        "gen_api_url": "",
        "gen_api_token": "",
        "gen_poll_interval": 60,
        # Partner secret for the singer make-it flow (gen /api/kjbox/*,
        # Secret Manager kjbox-partner-secret). Empty = make-it not offered.
        "gen_kjbox_secret": "",
        # One-tap sign-in on the singer page (public IDs, not secrets). Google: the
        # gen "server audience" Web client (sing.nomadkaraoke.com is an authorised
        # JS origin); Apple: the web Services ID. Empty = that button is hidden.
        "sing_google_client_id": "718638054799-fush0smd1e4icq9pt0immp8n59jjlebh.apps.googleusercontent.com",
        "sing_apple_client_id": "com.nomadkaraoke.sing",
        "render_mode": DEFAULT_RENDER_MODE,
        # Pin the iGPU to its max clock while a song plays (unpin when idle) to give
        # 4K decode+composite headroom. No-op on devices without the sudo helper.
        "auto_pin_gpu_during_playback": True,
        # Reserve a top strip (px) for the scrolling ticker and render the karaoke
        # video BELOW it, so the animated ticker no longer composites over the
        # changing 4K frame (the measured 4K frame-drop lever — see
        # docs/archive/2026-07-07-perf-layout-fix-plan.md). 0 => old fullscreen
        # behaviour (clean rollback). Keep >= the ticker bar height so the ticker's
        # damage region never overlaps the (lowered) video window.
        "video_top_margin_px": 80,
        # Physical display size. The OREI splitter fixes NomadPC at 1080p (see
        # docs/HDMI.md); override for other rigs. Used to size the lowered video.
        "screen_width": 1920,
        "screen_height": 1080,
        # NB: both renderers honour video_top_margin_px. mpv places its window at
        # launch (--no-border --geometry); VLC ignores its geometry flags and maps
        # the window only when a song plays, so it's positioned per-play with
        # wmctrl (see VlcKaraokePlayer._position_window).
        "sing_public_url_base": "https://sing.nomadkaraoke.com",
        # Short link used for QR targets + on-screen text: kjbox.cc/<token>.
        # Cloudflare (zone kjbox.cc, redirect rules) 302s it to
        # sing_public_url_base/?t=<token>. http:// (not https) + uppercased in
        # the QR = smallest 21x21 code; the edge hop lands on https. "" = off.
        "sing_short_url_base": "http://kjbox.cc",
        "sing_public_host": "sing.nomadkaraoke.com",
        "sing_local_url_base": "",
        # Venue-wifi short host for the Local QR: http://l.kjbox.cc/ with NO
        # event code (only reachable on the KJ box's LAN). Needs: router DNS
        # l.kjbox.cc -> box LAN IP + static lease, the Caddy http site, and a
        # DNS-only Cloudflare record. "" = off (falls back to <lan-ip>/sing/?t=).
        "sing_local_short_host": "l.kjbox.cc",
        # Singer mutations are budgeted per DEVICE first; per-IP is only the
        # loose backstop against a device_id-minting flood, because every phone
        # on venue wifi shares one IP. (Was 5 — a leftover from the IP-only
        # limiter — which let a 6th action per 5 min 429 the whole bar,
        # 2026-09-24.) Must match sing._IP_RATE_DEFAULT / _DEVICE_RATE_DEFAULT.
        "sing_rate_limit_per_ip": 150,
        "sing_rate_limit_per_device": 60,
        "sing_rate_limit_window_s": 300,
        "sing_estimate_transition_s": 30,
        "sing_estimate_default_song_s": 240,
        "sing_estimate_min_spread_s": 120,
        # App-facing singer API (v1). box_id scopes night_id/history_id hashes;
        # decide_* is where the history outbox pushes sung songs (secret is
        # per-box, from config.json only).
        "box_id": "nomadpc",
        "decide_api_url": "",
        "decide_kjbox_secret": "",
        "history_outbox_interval_s": 20,
        # App links (served under /.well-known on the public sing host).
        # Android: SHA-256 cert fingerprints allowed to open sing links; EMPTY
        # until the mobile task fills in the real keystore fingerprint (then
        # assetlinks.json is just `[]`). iOS: team id + bundle id for the AASA.
        "app_android_sha256_fingerprints": [],
        "app_ios_team_id": "55B76HN73D",
        "app_bundle_id": "com.nomadkaraoke.mobile",
        # Browser preview playback (audition files in the KJ browser; never the
        # device A/V output). Cache transcodes once, ever.
        "preview_cache_dir": "",  # "" -> resolve_preview_cache_dir(): sibling "preview-cache" of download_folder
        "preview_cache_max_bytes": 8 * 1024 * 1024 * 1024,  # 8 GiB LRU cap
        "preview_transcode_height": 480,
        "preview_transcode_preset": "veryfast",
        # Original-vocals guide: directory of 5s-padded isolated-vocals files,
        # mixed UNDER a NOMAD master at the "Original Vocals" slider level (default
        # 0/off). Resolved by brand code (NOMAD-####). "" -> derived at play time as
        # the "NOMAD-vocals-padded" sibling of the playing master's directory
        # (on the device: /opt/nomad/downloads/NOMAD-vocals-padded). mpv only.
        "vocals_guide_dir": "",
        # Folder names kept OUT of the library/search index: original-audio and
        # isolated/padded vocals-guide stems that share a master's brand identity
        # and would otherwise show as duplicate rows for the same song. Only the
        # playable master (NOMAD-720p) should appear. See media.py.
        "non_library_dirnames": ["NOMAD-audio", "NOMAD-vocals", "NOMAD-vocals-padded"],
    }
    if os.path.exists(config_file):
        try:
            with open(config_file, 'r') as f:
                user_config = json.load(f)
            defaults.update(user_config)
            print(f"Loaded config from {config_file}")
        except Exception as e:
            print(f"Error loading config file, using defaults: {e}")
    else:
        print(f"No config file at {config_file}, using defaults.")
    return defaults


def resolve_preview_cache_dir(config):
    """Resolve the browser-preview cache directory.

    An explicit ``preview_cache_dir`` wins. Otherwise the cache lives in a
    ``preview-cache`` directory that is a *sibling* of the download folder, NOT a
    child of it — so its artifacts (transcodes, extracted CDG halves) fall outside
    every indexed media path and can never be re-indexed as library/download items.
    On the device ``dirname(/opt/nomad/YTDownloads)`` -> ``/opt/nomad/preview-cache``.
    """
    configured = (config or {}).get("preview_cache_dir")
    if configured:
        return configured
    download_folder = (config or {}).get("download_folder")
    if download_folder:
        base_dir = os.path.dirname(os.path.realpath(download_folder))
    else:
        # No download folder configured: fall back to a writable temp location,
        # NOT dirname("/tmp") (which is "/" on Linux).
        base_dir = "/tmp"
    return os.path.join(base_dir, "preview-cache")


def save_config_value(key, value, config_file=None):
    """Persists a runtime setting to a config file (default CONFIG_FILE).

    Uses atomic write (temp file + fsync + rename) so power loss mid-write
    cannot corrupt the config file.

    An optional ``config_file`` path overrides the module-level ``CONFIG_FILE``
    constant — useful in tests that target a temporary path.
    """
    target = config_file or CONFIG_FILE
    try:
        config_data = {}
        if os.path.exists(target):
            with open(target, 'r') as f:
                config_data = json.load(f)
        config_data[key] = value
        dir_name = os.path.dirname(target)
        fd, tmp_path = tempfile.mkstemp(dir=dir_name, suffix='.json')
        try:
            with os.fdopen(fd, 'w') as f:
                json.dump(config_data, f, indent=2)
                f.write('\n')
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, target)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
    except Exception as e:
        print(f"Error saving config value {key}: {e}")
        raise
