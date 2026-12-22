"""KJ Controller - app factory and entry point."""

import os
import shutil
import subprocess
import sys
import threading
import time

from flask import Flask, g, request

import filler_library
from catalog import ExternalCatalog
from catalog_mirror import CatalogMirror
from song_identify import SongIdentifier, default_db_path as song_id_default_db_path
from search_log import SearchLog, default_db_path as search_log_default_db_path
from config import CONFIG_FILE, is_pi, load_config
from media import MediaIndex
from media_library import MediaLibraryStore
from stats_store import StatsStore
from overlay import OverlayManager
from playback import PlaybackCoordinator
from rotation import RotationManager
from routes import routes_bp
from sing import (
    get_event_url,
    install_host_guard,
    install_public_host_rewriter,
    sing_bp,
    sync_event_url_overlays,
)
import sing_make  # noqa: F401 — registers the /sing/make/* routes on sing_bp
from app_identity import GenTokenVerifier
from sing_api_v1 import app_api_bp, install_v1_error_handlers
import kj_make  # noqa: F401 — registers the /rotation/gen/* routes on routes_bp
from sing_store import SingStore
from sms_store import SmsStore
from sleep_mode import SleepManager
from utils import log_message
from action_recorder import install_action_recorder
from audio_monitor import AudioMonitor
from chromium import ChromiumManager
from external_media_monitor import ExternalMediaMonitor
from ssd_power_cycler import SsdPowerCycler
from zip_playback import ZipPlayback


def _init_rotation(cfg):
    """Create a RotationManager with SQLite DB and optional Sheet sync."""
    db_path = cfg.get('rotation_db_path', os.path.expanduser('~/kjdata/rotation.db'))
    sheet_id = cfg.get('rotation_sheet_id')
    creds_file = cfg.get('rotation_credentials_file')
    sync_interval = cfg.get('rotation_sync_interval', 30)
    return RotationManager(db_path, sheet_id, creds_file, sync_interval)


def _restore_wallpaper():
    """Restore custom wallpaper from ~/kjdata/ backup if git overwrote the desktop copy."""
    kjdata_bg = os.path.expanduser('~/kjdata/rotation-bg.png')
    desktop_bg = os.path.join(os.path.dirname(__file__), '..', 'desktop', 'rotation-bg.png')
    desktop_bg = os.path.abspath(desktop_bg)
    if os.path.exists(kjdata_bg):
        try:
            shutil.copy2(kjdata_bg, desktop_bg)
        except OSError:
            pass


def _start_http_redirect_thread():
    """Tiny HTTP listener on :80 that 301-redirects to HTTPS.

    Why: device only listens on 443, but mDNS-resolved clients sometimes try
    HTTP first (bookmarks, prefetch, Happy Eyeballs on IPv6 link-local). With
    no :80 listener those attempts stall for ~75s before failing — users feel
    this as the page "loading slowly".
    """
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import socket

    class _Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            host = (self.headers.get('Host') or 'nomadpc.local').split(':')[0]
            self.send_response(301)
            self.send_header('Location', f'https://{host}{self.path}')
            self.send_header('Connection', 'close')
            self.end_headers()
        do_HEAD = do_POST = do_PUT = do_DELETE = do_PATCH = do_GET
        def log_message(self, *a, **kw):
            pass

    class _DualStack(ThreadingHTTPServer):
        address_family = socket.AF_INET6
        def server_bind(self):
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            super().server_bind()

    def _run():
        try:
            _DualStack(('::', 80), _Redirect).serve_forever()
        except Exception as e:
            log_message(f"HTTP→HTTPS redirect listener not started: {e}")

    threading.Thread(target=_run, daemon=True).start()


def _get_version():
    """Read version from pyproject.toml for cache-busting static assets."""
    try:
        pyproject = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pyproject.toml')
        with open(pyproject) as f:
            for line in f:
                if line.strip().startswith('version'):
                    parts = line.split('"')
                    if len(parts) >= 2:
                        return parts[1]
    except Exception:
        pass
    return str(int(time.time()))


def _bootstrap_vapid_keys(cfg, config_path):
    """Ensure cfg has vapid_public_key + vapid_private_key; generate on first boot.

    Writes the generated pair back to config.json on disk. On write failure
    (read-only FS, missing file), logs an error and proceeds with in-memory
    keys — push still works for this process lifetime, but subscriptions
    invalidate on restart.

    Keys format: raw P-256 scalar (private) and uncompressed point (public),
    both base64url-encoded without padding. This is what pywebpush expects.
    """
    cfg.setdefault("vapid_subject", "mailto:andrew@beveridge.uk")
    if cfg.get("vapid_public_key") and cfg.get("vapid_private_key"):
        return
    import base64
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives import serialization
    priv = ec.generate_private_key(ec.SECP256R1())
    priv_bytes = priv.private_numbers().private_value.to_bytes(32, "big")
    pub_bytes = priv.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    cfg["vapid_private_key"] = base64.urlsafe_b64encode(priv_bytes).decode("ascii").rstrip("=")
    cfg["vapid_public_key"] = base64.urlsafe_b64encode(pub_bytes).decode("ascii").rstrip("=")

    # Persist back to config.json so subsequent restarts re-use the same keypair.
    try:
        from config import save_config_value
        save_config_value("vapid_public_key", cfg["vapid_public_key"], config_path)
        save_config_value("vapid_private_key", cfg["vapid_private_key"], config_path)
        save_config_value("vapid_subject", cfg["vapid_subject"], config_path)
    except Exception as e:
        import logging
        logging.getLogger(__name__).error(
            "VAPID key generation succeeded but persisting to %s failed: %s. "
            "Keys will be regenerated on next restart.",
            config_path, e,
        )


def _get_secret_key(cfg):
    """Load (or create + persist) a per-device secret key for Flask sessions.

    Stored under ~/kjdata/flask_secret so the sing-form session cookie survives
    service restarts on the device. Falls back to an in-memory value for tests.
    """
    path = cfg.get('flask_secret_key_path') or os.path.expanduser('~/kjdata/flask_secret')
    try:
        if os.path.exists(path):
            with open(path, 'rb') as f:
                data = f.read().strip()
                if data:
                    return data
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = os.urandom(32)
        with open(path, 'wb') as f:
            f.write(data)
        os.chmod(path, 0o600)
        return data
    except Exception:
        # For tests / unwritable dirs, fall back to a per-process random key.
        return os.urandom(32)


def _kill_stale_websockify(ws_port, run=subprocess.run):
    """Stop any websockify still serving ws_port before starting a new one.

    kj-controller.service uses KillMode=process, so the websockify child outlives restarts. The new one then
    can't bind the port and exits quietly, leaving the old process (and its old listen address/options)
    running: on NomadPC one from 2026-12-12 survived until 2026-12-22."""
    run(['pkill', '-f', rf'websockify .*(^|[ :]){ws_port} '], capture_output=True)
    time.sleep(0.5)


def _make_on_karaoke_end(overlay_mgr, coordinator):
    """Callback fired by the active renderer when a karaoke track ends naturally.

    Mirrors the /control stop action: hide the overlay and fade the filler back
    in, so the KJ doesn't have to press stop when a song finishes on its own.
    The player calls this AFTER ensure_released(), so ALSA is free when filler
    reclaims it (docs/AUDIO.md § Filler Audio Handoff).
    """
    def _on_end():
        try:
            overlay_mgr.set_karaoke_playing(False)
        except Exception:
            pass
        try:
            coordinator.fade_in_filler()
        except Exception:
            pass
    return _on_end


def _install_history_outbox(flask_app, cfg, start):
    """Sung songs of linked app/web singers -> decide's karaoke log (spec 5.5).

    Rotation mutations trigger a cheap scan; the daemon thread delivers. Inert
    (rows stay queued) until decide_api_url + decide_kjbox_secret are set."""
    from history_outbox import HistoryOutbox
    outbox = HistoryOutbox(
        flask_app.rotation.store, flask_app.sing_store,
        getattr(flask_app, 'stats', None), cfg,
    )
    flask_app.history_outbox = outbox
    flask_app.rotation.history_outbox = outbox
    if start:
        outbox.start()
    return outbox


def _install_perf_monitor(flask_app, cfg, start):
    """Attach the PerfSampler and wire the /status latency timing hook.

    `start` gates the background thread: True on real devices, False under tests
    (the /perf/stream endpoint still works — snapshot() samples on demand). Any
    failure here is swallowed so the monitor can never block app startup.
    """
    try:
        from perf_sampler import PerfSampler
        sampler = PerfSampler(flask_app.vlc, cfg)
        flask_app.perf_sampler = sampler
        if start:
            sampler.start()

        @flask_app.before_request
        def _perf_mark_start():
            g._perf_t0 = time.perf_counter()

        @flask_app.after_request
        def _perf_record_status_latency(resp):
            try:
                if request.path == '/status':
                    ms = (time.perf_counter() - getattr(g, '_perf_t0', time.perf_counter())) * 1000
                    flask_app.perf_sampler.record_status_latency(round(ms, 1))
            except Exception:
                pass
            return resp
    except Exception as e:  # pragma: no cover - defensive
        flask_app.perf_sampler = None
        try:
            log_message(f"PerfSampler init failed (non-fatal): {e}", cfg)
        except Exception:
            pass


def _install_action_recorder(flask_app, cfg, default_enabled):
    """Record KJ/singer actions to per-night JSONL (docs/NIGHT-RECORDING.md). Non-fatal."""
    if not cfg.get('action_log_enabled', default_enabled):
        return
    log_dir = cfg.get('action_log_dir') or os.path.expanduser('~/kjdata/action-logs')
    try:
        install_action_recorder(flask_app, log_dir)
    except Exception as e:  # pragma: no cover - defensive
        log_message(f"ActionRecorder init failed (non-fatal): {e}", cfg)


def _install_external_media_monitor(flask_app, cfg, start):
    """Attach the ExternalMediaMonitor (external SSD health -> KJ banner).

    `start` gates the background thread: True on real devices, False under
    tests. Failure here is swallowed so a broken monitor can never block
    app startup.
    """
    try:
        monitor = ExternalMediaMonitor(
            cfg,
            power_cycler=SsdPowerCycler(cfg),
            # Sleep mode powers the SSD off on purpose: no banner, no recovery.
            paused=lambda: bool(
                getattr(flask_app, 'sleep_manager', None)
                and flask_app.sleep_manager.ssd_away_on_purpose()
            ),
        )
        flask_app.external_media_monitor = monitor
        if start:
            monitor.start()
    except Exception as e:  # pragma: no cover - defensive
        flask_app.external_media_monitor = None
        try:
            log_message(f"ExternalMediaMonitor init failed (non-fatal): {e}", cfg)
        except Exception:
            pass


def _install_youtube_breaker(flask_app, cfg, start):
    """Attach the YouTube breaker (hides YouTube versions from singers while
    yt-dlp is failing; probes every 30 min). ``start`` gates the probe thread."""
    from youtube_breaker import YouTubeBreaker
    breaker = YouTubeBreaker(flask_app.sing_store, cfg)
    flask_app.youtube_breaker = breaker
    if start:
        breaker.start(flask_app.media)
    return breaker


def _sync_event_url_overlays(flask_app):
    """Point follow-event-url QR overlays (and the `{url}` text placeholder) at
    the current event URL on boot, so a URL-scheme change (e.g. the kjbox.cc
    short link) reaches the screen without waiting for a token change."""
    try:
        url = get_event_url(flask_app.kj_config, flask_app.sing_store.get_token(), scope='public')
        sync_event_url_overlays(flask_app.overlay_manager, url)
    except Exception:
        flask_app.logger.exception("event-url overlay sync failed")


def reindex_stale_catalog_async(catalog, cfg):
    """Rebuild a stale catalog FTS index (normalizer / index_text change) on a
    background thread so a deploy brings search up to date by itself.

    The rebuild is one WAL transaction: searches keep reading the previous
    index until it commits (~a minute for the full catalog). Returns the
    started thread, or None when the index is current.
    """
    try:
        stale = catalog.index_is_stale()
    except Exception:  # noqa: BLE001
        return None
    if not stale:
        return None

    def _run():
        log_message("Catalog FTS index is stale (normalizer/index text changed); "
                    "reindexing in the background...", cfg)
        try:
            catalog.init_schema()
            start = time.time()
            total = catalog.rebuild_fts(only_if_stale=True)
            if total is None:
                log_message("Catalog reindex skipped: a full catalog build "
                            "already refreshed the index.", cfg)
            else:
                log_message(f"Catalog reindex done: {total} rows in "
                            f"{time.time() - start:.0f}s.", cfg)
        except Exception as e:  # noqa: BLE001
            log_message(f"WARNING: catalog reindex failed ({e}). "
                        "Run: python scripts/reindex_catalog.py", cfg)

    t = threading.Thread(target=_run, name="catalog-reindex", daemon=True)
    t.start()
    return t


def create_app(config=None):
    """Create and configure the Flask application."""
    flask_app = Flask(__name__)
    flask_app.config['APP_VERSION'] = _get_version()
    cfg = config or load_config()

    # Generate + persist VAPID keys on first boot so Web Push works.
    # Uses the repo-local config.json path from config.py.
    from config import CONFIG_FILE
    _bootstrap_vapid_keys(cfg, CONFIG_FILE)

    flask_app.kj_config = cfg
    filler_library.cleanup_stale_imports(cfg)  # temp dirs from an import cut off by a restart
    flask_app.secret_key = _get_secret_key(cfg)
    flask_app.media_library = MediaLibraryStore(cfg.get('media_db_path'))
    flask_app.stats = StatsStore(cfg.get('media_db_path'))
    flask_app.media = MediaIndex(cfg, media_library=flask_app.media_library)
    from preview import PreviewService
    flask_app.preview = PreviewService(cfg, flask_app.media)
    overlay_path = cfg.get('overlays_path') if config else None
    flask_app.overlay_manager = OverlayManager(config_path=overlay_path)
    # Share the reserved-strip height with the overlay engine (via overlays.json)
    # so a top ticker fills the strip instead of leaving a wallpaper band.
    flask_app.overlay_manager.set_video_top_margin(cfg.get('video_top_margin_px', 0))
    flask_app.vlc = PlaybackCoordinator(
        cfg,
        enabled=False if config else None,
        overlay_manager=flask_app.overlay_manager,
    )
    flask_app.audio_monitor = AudioMonitor(flask_app.vlc, cfg)
    flask_app.catalog = ExternalCatalog(cfg)
    flask_app.catalog_mirror = CatalogMirror(cfg)
    flask_app.song_identifier = SongIdentifier(song_id_default_db_path(cfg))
    flask_app.search_log = SearchLog(search_log_default_db_path(cfg))
    try:
        if flask_app.catalog.is_available() and flask_app.catalog.index_is_stale():
            flask_app.logger.warning(
                "Catalog FTS index is stale (normalizer/index text changed); "
                "start_app reindexes it in the background "
                "(or run: python scripts/reindex_catalog.py)"
            )
    except Exception:
        pass
    flask_app.zip_playback = ZipPlayback(cfg)
    flask_app.chromium = ChromiumManager(cfg)
    flask_app.rotation = _init_rotation(cfg)
    flask_app.rotation.media = flask_app.media
    try:
        # Queued singers on a release that was replaced while the box was off.
        import release_replacements
        release_replacements.relink_rotation(flask_app.rotation, cfg)
    except Exception as exc:  # noqa: BLE001 - never block startup
        log_message(f"Replaced-release relink skipped: {exc}", cfg)
    flask_app.sing_store = SingStore(
        cfg.get('rotation_db_path', os.path.expanduser('~/kjdata/rotation.db'))
    )
    flask_app.sing_store.ensure_token()
    # Guarantee a night_started_at marker exists so the night-scoped phone
    # lookups (SMS + push) work on a device that hasn't run a New Rotation yet.
    flask_app.sing_store.ensure_night_started()
    _sync_event_url_overlays(flask_app)
    flask_app.sms_store = SmsStore(
        cfg.get('rotation_db_path', os.path.expanduser('~/kjdata/rotation.db'))
    )
    # Telnyx credentials live in env (see .envrc). Feature is disabled at
    # runtime if either is missing — the rotation row button hides and the
    # modal shows "⚠ Not configured".
    flask_app.sms_config = {
        "api_key": os.environ.get("TELNYX_API_KEY") or None,
        "from_number": os.environ.get("TELNYX_FROM_NUMBER") or None,
        # Ed25519 public key for verifying inbound Telnyx webhook signatures
        # (delivery receipts + STOP/HELP). None → webhook fails closed (401).
        "public_key": os.environ.get("TELNYX_PUBLIC_KEY") or None,
    }

    # ----------------------------------------------------------------
    # PushDispatcher — Web Push for singer-facing expectations UI
    # ----------------------------------------------------------------
    from push_dispatcher import PushDispatcher

    def _phone_for_rotation_entry(entry):
        """Look up the phone of the sing_request linked to this entry, if any.

        Used by the push dispatcher to find which subscribed singer an entry
        belongs to. Returns None for manual/un-linked KJ entries (those are
        correctly ignored by the dispatcher's lookup).
        """
        entry_id = entry.get("id")
        if entry_id is None:
            return None
        conn = flask_app.sing_store._get_conn()
        # Scope to the current night: a New Rotation resets rotation_entries'
        # autoincrement, so a recycled entry id would otherwise phantom-match a
        # PRIOR night's request and push the "you're up" alert to the wrong
        # singer. Mirrors the SMS path's guard (see _resolve_sms_target). Fails
        # CLOSED if the marker is somehow unset (created_at >= NULL → no rows);
        # ensure_night_started() guarantees it's present on boot.
        night_started = flask_app.sing_store.get_night_started_at()
        row = conn.execute(
            "SELECT phone FROM sing_requests "
            "WHERE linked_entry_id = ? AND created_at >= ? "
            "ORDER BY created_at DESC LIMIT 1",
            (entry_id, night_started),
        ).fetchone()
        return row["phone"] if row else None

    def _device_for_rotation_entry(entry):
        """device_id of the sing_request linked to this entry, if any — how a
        singer who signed up without a phone is matched to their push sub.
        Same current-night scoping as the phone lookup above."""
        entry_id = entry.get("id")
        if entry_id is None:
            return None
        conn = flask_app.sing_store._get_conn()
        row = conn.execute(
            "SELECT device_id FROM sing_requests "
            "WHERE linked_entry_id = ? AND created_at >= ? "
            "ORDER BY created_at DESC LIMIT 1",
            (entry_id, flask_app.sing_store.get_night_started_at()),
        ).fetchone()
        return row["device_id"] if row else None

    def _request_id_for_rotation_entry(entry):
        """id of the sing_request linked to this entry tonight (Expo payload data)."""
        entry_id = entry.get("id")
        if entry_id is None:
            return None
        row = flask_app.sing_store._get_conn().execute(
            "SELECT id FROM sing_requests "
            "WHERE linked_entry_id = ? AND created_at >= ? "
            "ORDER BY created_at DESC LIMIT 1",
            (entry_id, flask_app.sing_store.get_night_started_at()),
        ).fetchone()
        return row["id"] if row else None

    flask_app.rotation.push_dispatcher = PushDispatcher(
        store=flask_app.sing_store,
        rotation=flask_app.rotation,
        cfg=cfg,
        get_current_token=lambda: flask_app.sing_store.get_token(),
        get_linked_phone_for_entry=_phone_for_rotation_entry,
        get_linked_device_for_entry=_device_for_rotation_entry,
        get_linked_request_id_for_entry=_request_id_for_rotation_entry,
    )

    # Thread only in start_app (really serving), never in create_app (tests).
    _install_history_outbox(flask_app, cfg, start=False)

    flask_app.sleep_manager = SleepManager()
    flask_app.download_queue = {'items': [], 'worker_running': False}
    flask_app._download_lock = threading.Lock()

    # Restore custom wallpaper if git pull/reset overwrote it
    _restore_wallpaper()

    # Initialize gen API client and poller (optional — only if configured)
    gen_api_url = cfg.get('gen_api_url', '')
    gen_api_token = cfg.get('gen_api_token', '')
    if gen_api_url and gen_api_token:
        from gen_client import GenClient
        from gen_poller import GenPoller
        flask_app.gen_client = GenClient(gen_api_url, gen_api_token, cfg.get('gen_kjbox_secret', ''))
        # Give the media index best-effort LLM access for download-time refine.
        if getattr(flask_app, "media", None) is not None:
            flask_app.media.gen_client = flask_app.gen_client
        flask_app.gen_poller = GenPoller(
            flask_app.gen_client, flask_app.rotation,
            flask_app.media, cfg.get('download_folder', ''),
            poll_interval=cfg.get('gen_poll_interval', 60),
            quick_enabled=bool(cfg.get('make_quick_version_enabled', True)),
            stats=getattr(flask_app, 'stats', None),
            sing_store=getattr(flask_app, 'sing_store', None),
        )
    else:
        flask_app.gen_client = None
        flask_app.gen_poller = None
    # App API (v1) bearer-token verification against gen's /api/users/me.
    flask_app.app_identity_secret = flask_app.sing_store.app_identity_secret()
    flask_app.gen_verifier = (
        GenTokenVerifier(flask_app.gen_client, secret=flask_app.app_identity_secret)
        if flask_app.gen_client else None
    )

    # Start the background sampler only on a real device (config is None); tests
    # pass a config and get the sampler object without a live thread.
    _install_perf_monitor(flask_app, cfg, start=(config is None))
    _install_action_recorder(flask_app, cfg, default_enabled=(config is None))
    # 'New Rotation' starts the kj-night-capture sidecar (night_capture_launcher.py).
    flask_app.night_capture_enabled = cfg.get('night_capture_enabled', (config is None))
    _install_external_media_monitor(flask_app, cfg, start=(config is None))
    _install_youtube_breaker(flask_app, cfg, start=False)

    flask_app.register_blueprint(routes_bp)
    flask_app.register_blueprint(sing_bp)
    flask_app.register_blueprint(app_api_bp)
    install_v1_error_handlers(flask_app)
    install_host_guard(flask_app)
    install_public_host_rewriter(flask_app)
    return flask_app


def start_app():  # pragma: no cover
    """Initializes and starts the application components."""
    log_message("--- KJ Controller Starting Up ---")

    # Load config
    cfg = load_config()
    # Generate + persist VAPID keys on first boot so Web Push works.
    # Mirrors create_app(); the duplication exists because start_app()
    # builds the Flask app inline rather than delegating to create_app.
    _bootstrap_vapid_keys(cfg, CONFIG_FILE)
    os.makedirs(cfg['download_folder'], exist_ok=True)

    # Create shared overlay manager
    overlay_mgr = OverlayManager()
    # Share the reserved-strip height with the overlay engine (via overlays.json)
    # so a top ticker fills the strip instead of leaving a wallpaper band.
    overlay_mgr.set_video_top_margin(cfg.get('video_top_margin_px', 0))

    # PlaybackCoordinator owns filler + one karaoke player; swappable at runtime.
    vlc = PlaybackCoordinator(cfg, overlay_manager=overlay_mgr)

    # Set default filler track from config, or auto-detect from filler music dir
    configured_filler = cfg.get('default_filler_track', '')
    filler_dir = cfg.get('filler_music_dir', '')
    if configured_filler:
        vlc.current_filler_track = configured_filler
    elif filler_dir and os.path.isdir(filler_dir):
        for f in sorted(os.listdir(filler_dir)):
            if os.path.splitext(f)[1].lower() in {'.mp3', '.wav', '.flac', '.ogg'}:
                vlc.current_filler_track = f
                break
    if vlc.current_filler_track:
        log_message(f"Default filler track: {vlc.current_filler_track}", cfg)
    else:
        log_message("WARNING: No filler music track configured or found.", cfg)

    vlc.on_karaoke_end = _make_on_karaoke_end(overlay_mgr, vlc)

    # Platform-specific setup
    if is_pi():
        log_message("Running on NomadPi - enabling VLC and X11 setup.", cfg)
        subprocess.run(['xhost', '+SI:localuser:dietpi'], env={**os.environ, 'DISPLAY': ':0'}, capture_output=True)
        os.makedirs('/run/user/1000', exist_ok=True)
        subprocess.run(['chown', 'dietpi:dietpi', '/run/user/1000'], capture_output=True)
    elif cfg.get('enable_vlc', False):
        log_message("Running on karaoke device (non-Pi) - VLC enabled via config.", cfg)
    else:
        log_message("Running in local/dev mode - VLC disabled, web UI and media scanning only.", cfg)

    # Start websockify on any karaoke device (Pi or mini PC with enable_vlc)
    if (is_pi() or cfg.get('enable_vlc', False)) and cfg.get('websockify_enabled', True):
        ws_port = cfg.get('websockify_port', 6080)
        vnc_target = cfg.get('vnc_target', 'localhost:5900')
        # Find websockify binary: check venv bin dir first, then system PATH
        venv_bin = os.path.dirname(sys.executable)
        ws_bin = os.path.join(venv_bin, 'websockify')
        if not os.path.isfile(ws_bin):
            ws_bin = shutil.which('websockify')
        if ws_bin:
            # websockify_listen: bind address ("" = all interfaces). NomadPC sets 127.0.0.1: Caddy proxies
            # /websockify to it, and only for localhost (the tunnel), the KJ LAN and the tailnet.
            ws_listen = cfg.get('websockify_listen', '')
            ws_source = f"{ws_listen}:{ws_port}" if ws_listen else str(ws_port)
            _kill_stale_websockify(ws_port)
            log_message(f"Starting websockify on {ws_source} -> {vnc_target}...", cfg)
            ws_cmd = [ws_bin, ws_source, vnc_target]
            tls_cert = cfg.get('tls_cert', '')
            tls_key = cfg.get('tls_key', '')
            if tls_cert and tls_key and os.path.isfile(tls_cert) and os.path.isfile(tls_key):
                ws_cmd[1:1] = ['--cert', tls_cert, '--key', tls_key]
            subprocess.Popen(
                ws_cmd,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        else:
            log_message("WARNING: websockify not found - VNC preview unavailable.", cfg)

    # Create Flask app with services
    flask_app = Flask(__name__)
    flask_app.config['APP_VERSION'] = _get_version()
    flask_app.kj_config = cfg
    flask_app.secret_key = _get_secret_key(cfg)
    flask_app.media_library = MediaLibraryStore(cfg.get('media_db_path'))
    flask_app.stats = StatsStore(cfg.get('media_db_path'))
    media = MediaIndex(cfg, media_library=flask_app.media_library)
    media.load()
    flask_app.media = media
    from preview import PreviewService
    flask_app.preview = PreviewService(cfg, media)
    flask_app.vlc = vlc
    flask_app.audio_monitor = AudioMonitor(vlc, cfg)
    flask_app.catalog = ExternalCatalog(cfg)
    flask_app.catalog_mirror = CatalogMirror(cfg)
    flask_app.song_identifier = SongIdentifier(song_id_default_db_path(cfg))
    flask_app.search_log = SearchLog(search_log_default_db_path(cfg))
    flask_app.zip_playback = ZipPlayback(cfg)
    flask_app.chromium = ChromiumManager(cfg)
    flask_app.overlay_manager = overlay_mgr
    flask_app.rotation = _init_rotation(cfg)
    flask_app.rotation.media = flask_app.media
    log_message("Rotation enabled (SQLite primary).", cfg)
    flask_app.rotation._write_display_cache()  # Refresh cache so conky doesn't show "Offline"
    if flask_app.rotation.sync:
        log_message("Sheet sync enabled.", cfg)
    flask_app.sing_store = SingStore(
        cfg.get('rotation_db_path', os.path.expanduser('~/kjdata/rotation.db'))
    )
    flask_app.sing_store.ensure_token()
    # Guarantee a night_started_at marker exists so the night-scoped phone
    # lookups (SMS + push) work on a device that hasn't run a New Rotation yet.
    flask_app.sing_store.ensure_night_started()
    _sync_event_url_overlays(flask_app)
    flask_app.sms_store = SmsStore(
        cfg.get('rotation_db_path', os.path.expanduser('~/kjdata/rotation.db'))
    )
    # Telnyx credentials live in env (see .envrc). Feature is disabled at
    # runtime if either is missing — the rotation row button hides and the
    # modal shows "⚠ Not configured".
    flask_app.sms_config = {
        "api_key": os.environ.get("TELNYX_API_KEY") or None,
        "from_number": os.environ.get("TELNYX_FROM_NUMBER") or None,
        # Ed25519 public key for verifying inbound Telnyx webhook signatures
        # (delivery receipts + STOP/HELP). None → webhook fails closed (401).
        "public_key": os.environ.get("TELNYX_PUBLIC_KEY") or None,
    }
    log_message("Sing store ready (public request form).", cfg)

    # PushDispatcher — Web Push for singer-facing expectations UI.
    # Mirrors create_app(); duplication tracked for future consolidation.
    from push_dispatcher import PushDispatcher

    def _phone_for_rotation_entry(entry):
        """Look up the phone of the sing_request linked to this entry, if any."""
        entry_id = entry.get("id")
        if entry_id is None:
            return None
        conn = flask_app.sing_store._get_conn()
        # Scope to the current night: a New Rotation resets rotation_entries'
        # autoincrement, so a recycled entry id would otherwise phantom-match a
        # PRIOR night's request and push the "you're up" alert to the wrong
        # singer. Mirrors the SMS path's guard (see _resolve_sms_target). Fails
        # CLOSED if the marker is somehow unset (created_at >= NULL → no rows);
        # ensure_night_started() guarantees it's present on boot.
        night_started = flask_app.sing_store.get_night_started_at()
        row = conn.execute(
            "SELECT phone FROM sing_requests "
            "WHERE linked_entry_id = ? AND created_at >= ? "
            "ORDER BY created_at DESC LIMIT 1",
            (entry_id, night_started),
        ).fetchone()
        return row["phone"] if row else None

    def _device_for_rotation_entry(entry):
        """device_id of the sing_request linked to this entry, if any — how a
        singer who signed up without a phone is matched to their push sub.
        Same current-night scoping as the phone lookup above."""
        entry_id = entry.get("id")
        if entry_id is None:
            return None
        conn = flask_app.sing_store._get_conn()
        row = conn.execute(
            "SELECT device_id FROM sing_requests "
            "WHERE linked_entry_id = ? AND created_at >= ? "
            "ORDER BY created_at DESC LIMIT 1",
            (entry_id, flask_app.sing_store.get_night_started_at()),
        ).fetchone()
        return row["device_id"] if row else None

    def _request_id_for_rotation_entry(entry):
        """id of the sing_request linked to this entry tonight (Expo payload data)."""
        entry_id = entry.get("id")
        if entry_id is None:
            return None
        row = flask_app.sing_store._get_conn().execute(
            "SELECT id FROM sing_requests "
            "WHERE linked_entry_id = ? AND created_at >= ? "
            "ORDER BY created_at DESC LIMIT 1",
            (entry_id, flask_app.sing_store.get_night_started_at()),
        ).fetchone()
        return row["id"] if row else None

    flask_app.rotation.push_dispatcher = PushDispatcher(
        store=flask_app.sing_store,
        rotation=flask_app.rotation,
        cfg=cfg,
        get_current_token=lambda: flask_app.sing_store.get_token(),
        get_linked_phone_for_entry=_phone_for_rotation_entry,
        get_linked_device_for_entry=_device_for_rotation_entry,
        get_linked_request_id_for_entry=_request_id_for_rotation_entry,
    )
    log_message("Push dispatcher ready (Web Push).", cfg)

    _install_history_outbox(flask_app, cfg, start=True)

    flask_app.sleep_manager = SleepManager()
    if flask_app.sleep_manager.is_sleeping():
        log_message("Sleep mode is active (from previous session).", cfg)
    flask_app.download_queue = {'items': [], 'worker_running': False}
    flask_app._download_lock = threading.Lock()

    # Initialize gen API client and poller (optional)
    gen_api_url = cfg.get('gen_api_url', '')
    gen_api_token = cfg.get('gen_api_token', '')
    if gen_api_url and gen_api_token:
        from gen_client import GenClient
        from gen_poller import GenPoller
        flask_app.gen_client = GenClient(gen_api_url, gen_api_token, cfg.get('gen_kjbox_secret', ''))
        # Give the media index best-effort LLM access for download-time refine.
        if getattr(flask_app, "media", None) is not None:
            flask_app.media.gen_client = flask_app.gen_client
        flask_app.gen_poller = GenPoller(
            flask_app.gen_client, flask_app.rotation,
            flask_app.media, cfg.get('download_folder', ''),
            poll_interval=cfg.get('gen_poll_interval', 60),
            quick_enabled=bool(cfg.get('make_quick_version_enabled', True)),
            stats=getattr(flask_app, 'stats', None),
            sing_store=getattr(flask_app, 'sing_store', None),
        )
        flask_app.gen_poller.start()
        # Partner-secret endpoint: only when the singer make-it secret is set.
        if flask_app.gen_client.singer_flow_configured():
            from account_deletions import AccountDeletionPoller
            flask_app.account_deletion_poller = AccountDeletionPoller(
                flask_app.gen_client, flask_app.sing_store,
                interval=cfg.get('account_deletion_poll_interval', 600))
            flask_app.account_deletion_poller.start()
        log_message("Gen API integration enabled.", cfg)
    else:
        flask_app.gen_client = None
        flask_app.gen_poller = None
    # App API (v1) bearer-token verification against gen's /api/users/me.
    flask_app.app_identity_secret = flask_app.sing_store.app_identity_secret()
    flask_app.gen_verifier = (
        GenTokenVerifier(flask_app.gen_client, secret=flask_app.app_identity_secret)
        if flask_app.gen_client else None
    )

    _install_perf_monitor(flask_app, cfg, start=True)
    _install_action_recorder(flask_app, cfg, default_enabled=True)
    # 'New Rotation' starts the kj-night-capture sidecar (night_capture_launcher.py).
    flask_app.night_capture_enabled = cfg.get('night_capture_enabled', True)
    _install_external_media_monitor(flask_app, cfg, start=True)
    _install_youtube_breaker(flask_app, cfg, start=True)

    flask_app.register_blueprint(routes_bp)
    flask_app.register_blueprint(sing_bp)
    flask_app.register_blueprint(app_api_bp)
    install_v1_error_handlers(flask_app)
    install_host_guard(flask_app)
    install_public_host_rewriter(flask_app)

    # Log external catalog status
    if flask_app.catalog.is_available():
        log_message(f"External catalog available: {flask_app.catalog.count()} entries.", cfg)
        reindex_stale_catalog_async(flask_app.catalog, cfg)
    else:
        log_message("External catalog not yet built. Use POST /catalog/build to create.", cfg)

    # Launch playback instances (reconnect + launch + monitor thread + fade-in)
    vlc.init_playback()

    # Start Flask app.
    # behind_proxy=True: a reverse proxy (e.g. Caddy) terminates TLS on :443
    # and forwards to Flask on localhost. Yields HTTP/2 + keep-alive so
    # browsers don't re-handshake TLS per asset/status-poll.
    if cfg.get('behind_proxy', False):
        host = cfg.get('app_bind_host', '127.0.0.1')
        port = cfg.get('app_bind_port', 5001)
        log_message(f"Starting Flask on {host}:{port} (behind reverse proxy)...", cfg)
        flask_app.run(host=host, port=port, threaded=True)
        return

    flask_port = cfg.get('flask_port', 80)
    tls_cert = cfg.get('tls_cert', '')
    tls_key = cfg.get('tls_key', '')
    ssl_ctx = None
    if tls_cert and tls_key and os.path.isfile(tls_cert) and os.path.isfile(tls_key):
        ssl_ctx = (tls_cert, tls_key)
        if flask_port == 80:
            flask_port = 443
        log_message(f"Starting Flask server on port {flask_port} (HTTPS)...", cfg)
        _start_http_redirect_thread()
    else:
        log_message(f"Starting Flask server on port {flask_port}...", cfg)
    # Bind dual-stack (IPv6 + IPv4) so mDNS AAAA hits don't stall Happy Eyeballs.
    flask_app.run(host='::', port=flask_port, ssl_context=ssl_ctx, threaded=True)


if __name__ == '__main__':
    start_app()
