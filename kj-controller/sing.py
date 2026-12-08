"""Public singer request blueprint (`/sing/*`).

Serves the QR-reachable request form. The companion admin endpoints at
`/rotation/requests/*` live on the KJ controller's main blueprint.

Design doc: docs/archive/2026-04-18-public-request-form-design.md
"""

from urllib.parse import quote
import contextlib
import hashlib
import ipaddress
import json
import math
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from functools import wraps

from flask import (
    Blueprint,
    abort,
    current_app,
    g,
    jsonify,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from singer_names import fold_name
from sing_store import SingStore
from wait_estimate import compute_all_estimates, compute_estimate
from youtube_breaker import drop_youtube_only

_normalize_instagram = SingStore.normalize_instagram


sing_bp = Blueprint(
    "sing",
    __name__,
    url_prefix="/sing",
    template_folder="templates",
    static_folder="static-sing",
    static_url_path="/static",
)


# --- Rate limiter --------------------------------------------------------

# Separate buckets per concern: guessing the event token (`/validate`) should
# not eat into the legit-submission budget, and vice versa. Both are keyed by
# client IP within the same lock since contention is minimal.
_rate_limit_state = defaultdict(deque)
_validate_rate_limit_state = defaultdict(deque)
_rate_limit_lock = threading.Lock()


def _safe_int(value, default):
    """Best-effort int conversion, falling back to ``default`` on any error.

    Guards against malformed values in config.json (e.g. a string that won't
    parse) crashing the submission path.
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# Peers we're willing to trust when they send CF-Connecting-IP / X-Forwarded-For.
# In production, both cloudflared and the Caddy reverse proxy terminate on
# loopback — other remote addresses must NOT be able to spoof these headers to
# bypass rate limiting.
_TRUSTED_PROXIES = frozenset({"127.0.0.1", "::1"})


def _client_ip(req):
    """Best-effort client IP.

    Only honours forwarded headers when the immediate peer is a trusted
    reverse proxy (cloudflared, Caddy) — otherwise an internet-origin request
    could spoof CF-Connecting-IP to escape the per-IP rate limit.
    """
    peer = req.remote_addr or ""
    if peer in _TRUSTED_PROXIES:
        forwarded = (
            req.headers.get("CF-Connecting-IP")
            or req.headers.get("X-Forwarded-For", "")
        )
        if forwarded:
            return forwarded.split(",")[0].strip()
    return peer or "unknown"


def _rate_limit_exceeded(ip, limit, window_s, state=_rate_limit_state):
    """Slide a window over timestamps in ``state[ip]``, mutate in place."""
    now = time.monotonic()
    with _rate_limit_lock:
        q = state[ip]
        cutoff = now - window_s
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= limit:
            return True
        q.append(now)
        return False


# Singer self-service mutations (submit / cancel / change / reorder /
# update-phone / rename) share one budget. It used to be keyed purely by client
# IP, which on venue wifi is ONE address for the whole crowd — a group of six
# friends signing up together could lock the bar out for five minutes. Budget
# per device first (the SPA's localStorage device_id rides on every mutation),
# with a much looser per-IP ceiling as the backstop against a scripted flood
# that mints a new device_id per call.
#
# Sized from every recorded night (action logs 2026-09-24 → 2026-12-07, 207
# phones): the busiest REAL phone did 8 successful actions in 5 minutes
# (queueing 7 songs in a burst, cancelling 6 at once) and the busiest IP 21.
# The old 8-per-device budget sat exactly on real behaviour and 429'd singers
# (Alanna, 2026-12-03). Nothing here limits how many songs a singer queues —
# the rotation is round-robin, so extra songs only lengthen their own list —
# so these are only a runaway-client / script backstop, far above any human.
_DEVICE_RATE_DEFAULT = 60
_IP_RATE_DEFAULT = 150


def _singer_rate_limited(req, data=None):
    """True when this request should 429. Consumes one slot on success."""
    cfg = current_app.kj_config or {}
    window = _safe_int(cfg.get("sing_rate_limit_window_s"), 300)
    ip_limit = _safe_int(cfg.get("sing_rate_limit_per_ip"), _IP_RATE_DEFAULT)
    dev_limit = _safe_int(cfg.get("sing_rate_limit_per_device"), _DEVICE_RATE_DEFAULT)
    if data is None:
        data = req.get_json(force=True, silent=True) or {}
    device_id = ""
    if isinstance(data, dict):
        device_id = str(data.get("device_id") or "").strip()[:64]
    ip = _client_ip(req)
    # Check BOTH budgets before recording either slot: a phone that has hit
    # its own limit must not keep burning the shared per-IP budget with every
    # rejected retry (that would eventually 429 everyone else at the venue).
    now = time.monotonic()
    cutoff = now - window
    keys = [(f"ip:{ip}", ip_limit)]
    if device_id:
        keys.append((f"dev:{device_id}", dev_limit))
    with _rate_limit_lock:
        for key, limit in keys:
            q = _rate_limit_state[key]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= limit:
                return True
        for key, _limit in keys:
            _rate_limit_state[key].append(now)
    if device_id:
        # Remember exactly which slot this request took so a later 400 can
        # refund it without touching a concurrent request's timestamp.
        g.sing_rl_device_slot = (f"dev:{device_id}", now)
    return False


def _singer_retry_after(req, data=None):
    """Seconds until this phone (or its IP) may make a singer mutation again."""
    cfg = current_app.kj_config or {}
    window = _safe_int(cfg.get("sing_rate_limit_window_s"), 300)
    if data is None:
        data = req.get_json(force=True, silent=True) or {}
    device_id = str(data.get("device_id") or "").strip()[:64] if isinstance(data, dict) else ""
    budgets = [(f"ip:{_client_ip(req)}",
                _safe_int(cfg.get("sing_rate_limit_per_ip"), _IP_RATE_DEFAULT))]
    if device_id:
        budgets.append((f"dev:{device_id}",
                        _safe_int(cfg.get("sing_rate_limit_per_device"), _DEVICE_RATE_DEFAULT)))
    now = time.monotonic()
    waits = []
    with _rate_limit_lock:
        for key, limit in budgets:
            live = [ts for ts in _rate_limit_state.get(key, ()) if ts >= now - window]
            if limit > 0 and len(live) >= limit:
                waits.append(live[len(live) - limit] + window - now)
    # Nothing exhausted any more (a slot aged out since the 429): retry now-ish,
    # never "wait the whole window".
    return max(1, math.ceil(max(waits))) if waits else 1


def _singer_rate_limited_response(req, data=None):
    """The 429 for a singer mutation: how long to wait, so the phone can say
    "try again in N seconds" instead of a dead end."""
    retry_after = _singer_retry_after(req, data)
    resp = jsonify({"error": "rate_limited", "retry_after": retry_after})
    resp.status_code = 429
    resp.headers["Retry-After"] = str(retry_after)
    return resp


def _refund_device_rate_slot():
    """Give back the device slot a rejected (400) mutation consumed.

    A singer whose request fails validation will naturally retry; without this
    each retry burns their per-device budget and they end up locked out with
    "too many attempts" for a bug that isn't theirs. The per-IP slot is kept
    so a scripted flood of invalid payloads still hits the IP ceiling.
    """
    slot = g.pop("sing_rl_device_slot", None)
    if not slot:
        return
    key, ts = slot
    with _rate_limit_lock:
        q = _rate_limit_state.get(key)
        if q:
            try:
                q.remove(ts)
            except ValueError:
                pass  # already aged out of the window


@sing_bp.after_request
def _refund_device_slot_on_client_error(response):
    """A singer mutation the server refused (400/403/404/409…) gives its
    per-device slot back. Live 2026-12-03 a phone offered "Change" on a request
    the server then refused six times ("not a song request"); each refusal
    spent a slot, so her next real submit got "You've submitted a lot". Only
    successful mutations should count toward a phone's budget; the per-IP slot
    is kept so a scripted flood still hits the venue ceiling."""
    if 400 <= response.status_code < 500 and response.status_code != 429:
        _refund_device_rate_slot()
    return response


def _safe_call(fn, default=None):
    """Call a store accessor that may not exist / may raise (older stores,
    test fixtures); template context must never 500 the singer page."""
    try:
        return fn()
    except Exception:
        return default


def _display_names(singer):
    """Every first name in a rotation singer string — "José Álvarez & Maria G."
    → "José & Maria" — so a duet partner can find themselves in the public
    rotation instead of seeing only the lead's name."""
    parts = [p.strip() for p in (singer or "").split("&")]
    firsts = [p.split()[0] for p in parts if p]
    return " & ".join(firsts)


# --- Token gate ----------------------------------------------------------

def _is_private_ip(ip):
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return addr.is_private and not addr.is_loopback


def _is_tokenless_lan_request(req=None):
    """True for a phone on the KJ box's own wifi hitting the local short host.

    ``l.kjbox.cc`` resolves (router DNS, + a DNS-only Cloudflare record) to the
    box's LAN IP, so being able to load it at all proves you're at the venue —
    the 4-digit code adds nothing. Belt and braces: the name never reaches the
    tunnel (no ingress rule), but a tunnel-borne request (CF-Connecting-IP) or a
    non-private client address is refused anyway."""
    req = req or request
    cfg = getattr(current_app, "kj_config", None) or {}
    host = (cfg.get("sing_local_short_host") or "").strip().lower()
    if not host or (req.host or "").split(":")[0].lower() != host:
        return False
    if req.headers.get("CF-Connecting-IP") or req.headers.get("CF-Ray"):
        return False
    return _is_private_ip(_client_ip(req))


def _extract_token():
    """Pull token from query string, form, JSON body, or session cookie.

    On the tokenless LAN host the current token is implied."""
    if _is_tokenless_lan_request():
        store = getattr(current_app, "sing_store", None)
        return store.get_token() if store is not None else None
    t = request.args.get("t")
    if t:
        return t
    if request.is_json:
        body = request.get_json(silent=True) or {}
        t = body.get("t")
        if t:
            return t
    t = request.form.get("t") if request.form else None
    if t:
        return t
    return session.get("sing_token")


def _is_token_valid(store, token):
    if not store.is_enabled():
        return False
    current = store.get_token()
    return bool(current) and current == token


def _belongs_to_current_night(store, req):
    """True if ``req`` was created during the current night.

    Token-match alone is NOT enough to scope a singer-facing read to "tonight":
    the event token is reused across nights — a New Rotation does not rotate it,
    and KJs pin a memorable code — so a returning singer's device still holds
    prior-night request ids that resolve under the still-current token. Mirror
    the night-scoping defense applied to phone/push resolution: only requests
    with ``created_at >= night_started_at`` count as tonight's. Fails CLOSED when
    the marker is unset (``ensure_night_started()`` guarantees it on boot)."""
    night_started = store.get_night_started_at()
    if not night_started:
        return False
    return (req.get("created_at") or "") >= night_started


def _unauthorised_response():
    """Return a 403 page for browsers, JSON for AJAX calls."""
    if request.accept_mimetypes.best == "application/json" or request.path != "/sing/":
        return jsonify({"error": "not_open"}), 403
    return (
        render_template(
            "sing_closed.html" if _template_exists("sing_closed.html") else "sing.html",
            closed=True,
        ),
        403,
    )


def _template_exists(name):
    try:
        current_app.jinja_env.get_template(name)
        return True
    except Exception:
        return False


def require_token(view):
    """Decorator that rejects requests without a valid enabled token."""

    @wraps(view)
    def wrapper(*args, **kwargs):
        store = getattr(current_app, "sing_store", None)
        if store is None:
            return jsonify({"error": "not_configured"}), 503
        token = _extract_token()
        if not token or not _is_token_valid(store, token):
            return _unauthorised_response()
        session["sing_token"] = token  # remember for subsequent AJAX calls
        return view(*args, **kwargs)

    return wrapper


# --- Helpers for event URL -----------------------------------------------

def get_event_url(cfg, token, scope="public"):
    """Build the event URL (QR target) for the given scope.

    Public scope serves the singer UI at the host root via WSGI path rewrite
    (see ``install_public_host_rewriter``), so we emit ``<base>/?t=TOK`` — no
    ``/sing/`` segment for singers to read or type. Local scope still uses
    ``/sing/`` because the admin device serves its KJ controller at ``/``.
    """
    if scope == "local":
        # Tokenless LAN short host (l.kjbox.cc): served at the root, no code.
        short_host = (cfg.get("sing_local_short_host") or "").strip().lower()
        if short_host:
            return f"http://{short_host}/"
        base = (cfg.get("sing_local_url_base") or "").rstrip("/")
        if not base:
            # Fall back to the request's host if available (e.g. http://<lan-ip>)
            try:
                base = f"{request.scheme}://{request.host}"
            except RuntimeError:  # outside request context
                base = ""
        if not token:
            return f"{base}/sing/"
        return f"{base}/sing/?t={token}"

    # Short-link domain (kjbox.cc): a Cloudflare edge redirect turns
    # ``kjbox.cc/1234`` into ``<public base>/?t=1234``, so singers still land on
    # the same origin (localStorage identity, push subs, installed PWA). "" opts
    # out and emits the full URL.
    short = (cfg.get("sing_short_url_base") or "").rstrip("/")
    if short:
        return f"{short}/{token}" if token else f"{short}/"
    base = cfg.get("sing_public_url_base", "https://sing.nomadkaraoke.com").rstrip("/")
    if not token:
        return f"{base}/"
    return f"{base}/?t={token}"


def display_url(url):
    """Human form of an event URL for on-screen text: no scheme, no bare trailing slash."""
    s = re.sub(r"^https?://", "", url or "", flags=re.IGNORECASE)
    return s[:-1] if s.endswith("/") else s


# QR alphanumeric mode (0-9 A-Z space $%*+-./:) packs 5.5 bits/char vs 8 for
# byte mode, so "HTTP://KJBOX.CC/1234" fits a 21x21 version-1 code where the
# lowercase form needs 25x25 — bigger modules, scannable from further away.
# Mirrored in desktop/overlay_painters.py (separate process, no shared import).
_QR_ALNUM = set("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:")


def qr_data(url):
    """Uppercase ``url`` for a denser QR when that can't change its meaning.

    Scheme and host are case-insensitive; the rest of the URL is not, so we only
    uppercase when everything after the host has no letters and every character
    is QR-alphanumeric (e.g. ``http://kjbox.cc/1234``)."""
    m = re.match(r"^(https?://[^/?#]+)(.*)$", url or "", flags=re.IGNORECASE)
    if not m:
        return url
    head, rest = m.groups()
    if any(c.isalpha() for c in rest):
        return url
    upper = head.upper() + rest
    return upper if set(upper) <= _QR_ALNUM else url


def sync_event_url_overlays(overlay_manager, url):
    """Update any qr_code overlay with `config.follow_event_url=True` to point at `url`,
    and publish its display form for the `{url}` text placeholder.

    Returns number of overlays updated (unchanged ones are skipped so a startup
    sync doesn't churn overlays.json). Swallows errors — best-effort.
    """
    if overlay_manager is None:
        return 0
    updated = 0
    try:
        # Feeds the `{url}` placeholder in overlay text (ticker, labels, ...).
        overlay_manager.set_event_url(display_url(url))
        for overlay in overlay_manager.list_overlays():
            if overlay.get("type") != "qr_code":
                continue
            cfg = overlay.get("config") or {}
            if not cfg.get("follow_event_url") or cfg.get("url") == url:
                continue
            new_cfg = dict(cfg)
            new_cfg["url"] = url
            overlay_manager.update_overlay(overlay["id"], {"config": new_cfg})
            updated += 1
    except Exception:
        pass
    return updated


# --- Host guard ----------------------------------------------------------

def _public_hosts(cfg):
    hosts = set()
    primary = (cfg.get("sing_public_host") or "").strip().lower()
    if primary:
        hosts.add(primary)
    # The LAN short host gets the same sing-only guard + root mount.
    local_short = (cfg.get("sing_local_short_host") or "").strip().lower()
    if local_short:
        hosts.add(local_short)
    aliases = cfg.get("sing_public_host_aliases") or []
    for h in aliases:
        if h:
            hosts.add(h.strip().lower())
    return hosts


# Paths outside the sing blueprint that the public host still serves: the
# app-facing API (sing_api_v1, its own blueprint) and well-known files.
_PUBLIC_HOST_PATH_PREFIXES = ("/sing/api/v1/", "/sing/.well-known/")


def install_host_guard(flask_app):
    """Register a before_request hook that blocks non-`sing.*` endpoints on the public host."""

    @flask_app.before_request
    def _sing_host_guard():
        cfg = getattr(flask_app, "kj_config", None) or {}
        hosts = _public_hosts(cfg)
        if not hosts:
            return None
        incoming = (request.host or "").split(":")[0].lower()
        if incoming not in hosts:
            return None
        endpoint = request.endpoint or ""
        if endpoint.startswith("sing."):
            return None
        if request.endpoint and request.path.startswith(_PUBLIC_HOST_PATH_PREFIXES):
            return None
        abort(404)

    return _sing_host_guard


# NOTE for anyone touching the singer SPA's asset URLs: on the public host the
# blueprint is mounted at `/` (see the rewriter below) but its static files are
# still served under `/sing/static/`. Derive asset paths from the running
# script's own URL (`import.meta.url`), never from the mount base — v0.108.0
# fetched `/static/messages/...` there and rendered raw i18n keys.
def install_public_host_rewriter(flask_app):
    """Mount the sing blueprint at the ROOT of the public host.

    Internally the blueprint stays at ``/sing/`` so the admin host (nomadpc.local,
    kjbox.nomadkaraoke.com) keeps working unchanged — but on ``sing.nomadkaraoke.com``
    the ``/sing/`` prefix is ugly on a printed QR target and impossible to type. A
    tiny WSGI middleware prepends ``/sing`` to incoming paths on the public host so
    both ``/`` and ``/sing/`` hit the same routes.

    Must be installed BEFORE routing — hence a WSGI middleware rather than a
    ``before_request`` hook (those run after routing and can't change dispatch).
    """
    original_wsgi = flask_app.wsgi_app

    def _rewritten(environ, start_response):
        cfg = getattr(flask_app, "kj_config", None) or {}
        hosts = _public_hosts(cfg)
        if hosts:
            incoming = (environ.get("HTTP_HOST") or "").split(":")[0].lower()
            if incoming in hosts:
                path = environ.get("PATH_INFO", "/")
                if not (path == "/sing" or path.startswith("/sing/")):
                    environ["PATH_INFO"] = "/sing" + (path if path != "/" else "/")
        return original_wsgi(environ, start_response)

    flask_app.wsgi_app = _rewritten
    return _rewritten


# --- Routes --------------------------------------------------------------

_PHONE_RE = re.compile(r"^\+?[0-9 \-()]{7,20}$")
_ALLOWED_SOURCES = {"local", "divebar", "kn", "youtube", "make", "kj_pick"}
# Each "make" request starts a real karaoke-gen job the moment it's submitted,
# so cap them per device per night (config: sing_make_max_per_device).
_MAKE_MAX_PER_DEVICE_DEFAULT = 3
_SIMPLE_MODE_SOURCES = {"local", "divebar", "kn"}
# Popular songs legitimately exceed 50 versions now that search surfaces every
# local copy (e.g. "I Want It That Way" = 60) — so an oversized snapshot is
# TRIMMED to its best-ranked _KJ_PICK_MAX_VERSIONS, never refused. Only a truly
# pathological payload (> _KJ_PICK_HARD_LIMIT) is rejected.
_KJ_PICK_MAX_VERSIONS = 50
_KJ_PICK_HARD_LIMIT = 1000


def _validate_kj_pick_payload(data):
    """Return an error string for a malformed kj_pick payload, or None.

    A kj_pick request defers version selection to the KJ at approval time — so
    the singer must submit the full candidate snapshot in ``source_meta.versions``
    and the server must round-trip it faithfully (stored as JSON on the
    ``sing_requests`` row). This validates the shape without introspecting
    individual version objects; the admin approval path (Phase A §4c) is
    responsible for translating a picked version into a concrete source ref.
    """
    meta = data.get("source_meta") or {}
    versions = meta.get("versions") or []
    if not isinstance(versions, list) or not versions:
        return "kj_pick requires source_meta.versions[]"
    if not all(isinstance(v, dict) for v in versions):
        return "kj_pick source_meta.versions[] entries must be objects"
    if len(versions) > _KJ_PICK_HARD_LIMIT:
        return (
            f"kj_pick too many versions ({len(versions)} > "
            f"{_KJ_PICK_HARD_LIMIT}) — refusing"
        )
    return None


def _trim_kj_pick_versions(meta, cfg):
    """Keep only the best-ranked ``_KJ_PICK_MAX_VERSIONS`` of a kj_pick snapshot.

    Uses the same ranking as auto-approve / the admin picker's ⭐ BEST, so the
    versions a KJ would actually choose are always the ones kept. Surviving
    versions stay in their original (search-time) order.
    """
    versions = meta.get("versions") or []
    if len(versions) <= _KJ_PICK_MAX_VERSIONS:
        return meta
    from routes import _ranked_version_indices

    keep = sorted(_ranked_version_indices(versions, cfg)[:_KJ_PICK_MAX_VERSIONS])
    return {**meta, "versions": [versions[i] for i in keep]}


_MAX_ADDITIONAL_SINGERS = 3


def _validate_additional_singers(raw):
    """Return (normalised_list, error_message). One of the two is None.

    `None` raw → (None, None) — solo request, no partners.
    `[]`        → ([], None) — explicit clear (treated as solo).
    Otherwise: list of dicts, each `{"name": <required>, "phone": <opt>}`.
    Length must be ≤ _MAX_ADDITIONAL_SINGERS. Names are .strip()-ed and
    must be non-empty. Phones, when present, must match _PHONE_RE.
    """
    if raw is None:
        return None, None
    if not isinstance(raw, list):
        return None, "additional_singers must be a list"
    if len(raw) > _MAX_ADDITIONAL_SINGERS:
        return None, (
            f"additional_singers: max {_MAX_ADDITIONAL_SINGERS} extras "
            f"(got {len(raw)})"
        )
    out = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            return None, f"additional_singers[{i}]: must be an object"
        name = (item.get("name") or "").strip()
        phone = (item.get("phone") or "").strip()
        if not name:
            return None, f"additional_singers[{i}]: name is required"
        if len(name) > 100:
            return None, f"additional_singers[{i}]: name too long"
        if phone and not _PHONE_RE.match(phone):
            return None, f"additional_singers[{i}]: phone format invalid"
        out.append({"name": name, "phone": phone})
    return out, None


@sing_bp.route("/", methods=["GET"])
def landing():
    """Singer-facing SPA entry point.

    Three states, same template:

    * ``closed=True`` — the KJ has disabled public requests entirely.
    * ``code_entry=True`` — requests are open, but the visitor hasn't supplied
      a valid event token. Shows the 4-digit code entry form.
    * default — valid token, render the main SPA.
    """
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return render_template("sing.html", closed=True), 503

    if not store.is_enabled():
        return render_template("sing.html", closed=True), 403

    token = _extract_token()
    if not token or not _is_token_valid(store, token):
        # Requests are open; invite the singer to enter the code shown on the
        # venue screen. Invalid-token paths flow here too, so brute-force
        # scanners don't learn anything from this response.
        bad_code = bool(token) and token != ""
        return render_template(
            "sing.html",
            code_entry=True,
            bad_code=bad_code,
        ), (400 if bad_code else 200)

    session["sing_token"] = token
    cfg = current_app.kj_config
    try:
        kj_name = _tip_settings(cfg, store).get("kj_name") or ""
    except Exception:
        kj_name = ""
    return render_template(
        "sing.html",
        closed=False,
        token=token,
        request_id=request.args.get("r", ""),
        vapid_public_key=cfg.get("vapid_public_key", ""),
        make_requests_enabled=_make_enabled(store),
        simple_mode=store.is_simple_mode(),
        # Venue context for copy: phone-number example + branding strip.
        sms_region=(_safe_call(store.get_sms_default_region) or "US"),
        kj_name=kj_name,
    )


@sing_bp.route("/validate", methods=["POST"])
def validate_code():
    """Check a singer-entered event code without leaking a response time signal.

    Rate-limited per IP (10 attempts per 5 minutes) so the 10 000-combo token
    space isn't brute-forceable from a single attacker. Legitimate singers who
    mistype one or two codes won't hit the limit.
    """
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return jsonify({"ok": False, "error": "not_configured"}), 503

    ip = _client_ip(request)
    if _rate_limit_exceeded(ip, 10, 300, state=_validate_rate_limit_state):
        return jsonify({"ok": False, "error": "rate_limited"}), 429

    data = request.get_json(silent=True) or {}
    code = (data.get("t") or "").strip()
    if not code or not _is_token_valid(store, code):
        return jsonify({"ok": False}), 400
    return jsonify({"ok": True})


@sing_bp.route("/manifest.json", methods=["GET"])
@require_token
def manifest():
    """Dynamic PWA manifest — start_url carries the current event token.

    On the public host (``sing.nomadkaraoke.com``) the singer UI lives at the
    host root, so ``start_url`` and ``scope`` are root-relative. On the admin
    host the same page is under ``/sing/``; detect which by inspecting the
    inbound request host.
    """
    token = _extract_token()
    cfg = getattr(current_app, "kj_config", None) or {}
    on_public_host = (request.host or "").split(":")[0].lower() in _public_hosts(cfg)
    base = "/" if on_public_host else "/sing/"
    return jsonify({
        "name": "Nomad Karaoke",
        "short_name": "Nomad",
        "description": "Request a song at the karaoke night.",
        "start_url": f"{base}?t={token}",
        "scope": base,
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#0a0a0a",
        "theme_color": "#ff4dcf",
        "icons": [
            {
                "src": url_for("sing.static", filename="icon-192.png"),
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any maskable",
            },
            {
                "src": url_for("sing.static", filename="icon-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
        ],
    })


def _well_known_response(payload):
    resp = current_app.response_class(
        json.dumps(payload, separators=(",", ":")), mimetype="application/json")
    resp.headers["Cache-Control"] = "max-age=3600"
    return resp


@sing_bp.route("/.well-known/assetlinks.json", methods=["GET"])
def assetlinks():
    """Android App Links: which app (package + signing cert) may open sing links.

    Public, unauthenticated, no event code. With no fingerprints configured the
    answer is a valid empty list.
    """
    cfg = getattr(current_app, "kj_config", None) or {}
    prints = [str(p).strip().upper() for p in (cfg.get("app_android_sha256_fingerprints") or []) if p]
    if not prints:
        return _well_known_response([])
    return _well_known_response([{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {
            "namespace": "android_app",
            "package_name": cfg.get("app_bundle_id") or "com.nomadkaraoke.mobile",
            "sha256_cert_fingerprints": prints,
        },
    }])


@sing_bp.route("/.well-known/apple-app-site-association", methods=["GET"])
def apple_app_site_association():
    """iOS Universal Links. Served as application/json with no extension."""
    cfg = getattr(current_app, "kj_config", None) or {}
    app_id = f"{cfg.get('app_ios_team_id') or '55B76HN73D'}.{cfg.get('app_bundle_id') or 'com.nomadkaraoke.mobile'}"
    return _well_known_response({"applinks": {"details": [{
        "appIDs": [app_id],
        # `/` with a ?t= event code (the QR/landing link); `/*` covers the
        # kjbox.cc-style short paths.
        "components": [{"/": "/", "?": {"t": "?*"}}, {"/": "/*"}],
    }]}})


@sing_bp.route("/sw.js", methods=["GET"])
def service_worker():
    """Serve sw.js with the app version injected as the cache key.

    Bumping APP_VERSION (via the version file) automatically invalidates
    the shell cache so singers don't run stale assets after a deploy.

    Not token-gated — browsers fetch updates independent of token state.
    """
    import os
    from flask import make_response
    sw_path = os.path.join(sing_bp.static_folder, "sw.js")
    with open(sw_path, "r") as f:
        body = f.read()
    version = current_app.config.get("APP_VERSION", "dev")
    body = body.replace("__APP_VERSION__", version)
    resp = make_response(body)
    resp.headers["Content-Type"] = "application/javascript"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@sing_bp.route("/search", methods=["GET"])
@require_token
def search():
    """Thin wrapper over the shared unified search helper.

    Returns the grouped shape (``{songs: [...], karaoke_nerds_timeout}``) —
    one entry per unique song, each carrying a ``versions[]`` snapshot of all
    available candidates. See
    ``docs/archive/2026-04-23-song-selection-phase-a-design.md`` §1.
    """
    query = (request.args.get("q") or "").strip()
    if len(query) < 3:
        return jsonify({"error": "Query must be at least 3 characters"}), 400

    # Lazy import avoids a circular dependency at module import time.
    from routes import unified_search

    # A wider local-catalog cap than the KJ picker's 10: the grouped view ranks
    # songs by how many versions exist, and capping the FTS rows at 10 used to
    # truncate exactly the popular songs (10 local "Hallelujah" files for Jeff
    # Buckley alone) that singers are looking for. The local FTS is fast.
    data = unified_search(
        query, current_app._get_current_object(), grouped=True,
        catalog_limit=_safe_int(current_app.kj_config.get("sing_search_catalog_limit"), 60),
    )
    # Phase C — carries the KJ's current "accept make requests" flag alongside
    # the results so the empty-state triage can show/hide card 2 without a
    # second round-trip. Cheap: one SQLite read already hot in the connection.
    store = current_app.sing_store
    songs = _offerable(data["songs"])
    response = {
        "songs": songs,
        "make_requests_enabled": _make_enabled(store),
        "simple_mode": store.is_simple_mode(),
    }
    if data.get("karaoke_nerds_timeout"):
        response["karaoke_nerds_timeout"] = True
    _search_log("search", query, {
        "songs": len(songs),
        "top": [f'{s.get("artist", "")} — {s.get("title", "")}' for s in songs[:3]],
        "kn_timeout": bool(data.get("karaoke_nerds_timeout")),
    })
    return jsonify(response)


def _offerable(songs):
    """Search results a singer may pick tonight: no YouTube-only versions while
    the YouTube breaker is open (yt-dlp failing; see youtube_breaker.py)."""
    breaker = getattr(current_app, "youtube_breaker", None)
    if breaker is None or not breaker.is_open():
        return songs
    return drop_youtube_only(songs)


# --- Song identification (question 1 — docs/SONG-IDENTIFICATION.md) --------
# "Which real song does the singer mean?", answered on-device from song_id.db,
# separately from karaoke search ("is there a karaoke version?"). The client
# calls this alongside /sing/search and shows the identified song in its own
# card, never mixed into the karaoke rows.

def _search_log(type_, query, data):
    sl = getattr(current_app, "search_log", None)
    if sl is not None:
        sl.log(type_, search_id=request.values.get("sid"), device_id=request.values.get("device_id"),
               query=query, data=data)


def _identify_kind(query, artist, title):
    """How the identified song relates to what was typed.

    ``same``      typed exactly (nothing to announce)
    ``cosmetic``  the same words, only casing/punctuation/order differ → "Tidied to"
    ``completed`` the typed words are the title (or part of artist + title) and
                  identification added what was missing (usually the artist)
    ``content``   the typed words differ (typos etc.) → "Corrected to"
    """
    from song_identify import song_norm

    def compact(s):
        return song_norm(s).replace(" ", "")
    typed = compact(query)
    full = {compact(f"{artist} {title}"), compact(f"{title} {artist}")}
    if query.strip() in (f"{artist} {title}", f"{title} {artist}", f"{artist} - {title}", f"{title} - {artist}"):
        return "same"
    if typed in full:
        return "cosmetic"
    words = set(song_norm(query).split())
    song_words = set(song_norm(f"{artist} {title}").split())
    if words and words <= song_words:
        return "completed"
    return "content"


@sing_bp.route("/search/identify", methods=["GET"])
@require_token
def search_identify():
    """→ ``{status: confident|candidates|none, song, kind, candidates, typed}``."""
    query = (request.args.get("q") or "").strip()[:200]
    if _resolve_rate_limited((request.args.get("device_id") or "").strip()[:64], "identify",
                             _IDENTIFY_RATE_PER_DEVICE, _IDENTIFY_RATE_PER_IP):
        return jsonify({"error": "rate_limited"}), 429
    ident = getattr(current_app, "song_identifier", None)
    if len(query) < 3 or ident is None or not ident.available:
        return jsonify({"status": "none", "unavailable": ident is None or not ident.available})
    t0 = time.monotonic()
    r = ident.identify(query)
    ms = round((time.monotonic() - t0) * 1000)
    best = r.get("best")
    out = {"status": r["status"], "typed": query,
           "candidates": [{"artist": c["artist"], "title": c["title"], "karaoke": c["karaoke"]}
                          for c in r.get("candidates", [])[:5]]}
    if best and r["status"] != "none":
        out["song"] = {"artist": best["artist"], "title": best["title"], "karaoke": best["karaoke"]}
        out["kind"] = _identify_kind(query, best["artist"], best["title"])
    _search_log("identify", query, {
        "status": r["status"], "ms": ms, "kind": out.get("kind"),
        "best": out.get("song"), "score": best and best.get("score"),
        "candidates": [f'{c["artist"]} — {c["title"]}' for c in out["candidates"][:3]],
    })
    return jsonify(out)


@sing_bp.route("/search/event", methods=["POST"])
@require_token
def search_event():
    """Client-side choice events for the search log (see search_log.CHOICE_ACTIONS)."""
    from search_log import CHOICE_ACTIONS
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "expected a JSON object"}), 400
    if _resolve_rate_limited(str(body.get("device_id") or "").strip()[:64], "event",
                             _EVENT_RATE_PER_DEVICE, _EVENT_RATE_PER_IP):
        return jsonify({"error": "rate_limited"}), 429
    action = str(body.get("action") or "")
    if action not in CHOICE_ACTIONS:
        return jsonify({"error": "unknown action"}), 400
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    if len(data) > 30 or len(json.dumps(data, default=str)) > 4000:
        return jsonify({"error": "payload too large"}), 413   # SearchLog also caps; reject early
    sl = getattr(current_app, "search_log", None)
    if sl is not None:
        sl.log("choice", search_id=str(body.get("sid") or ""), device_id=str(body.get("device_id") or ""),
               query=str(body.get("q") or "")[:300], data={**data, "action": action})
    return jsonify({"ok": True})


# --- Search auto-correct (gen's free-text resolver) -------------------------
# Only asked after the catalogue search found NOTHING: gen splits the one-line
# query into artist/title and fixes typos ("the strokes max picu" → The Strokes
# — Machu Picchu); if the corrected search finds songs the singer sees them
# with gen's "Corrected to … — you typed …  Undo". Cached per query; its own
# per-device budget so it can't eat the submit/search limits.
_RESOLVE_CACHE_MAX = 500
_resolve_cache = {}
_resolve_rate_state = defaultdict(deque)
_RESOLVE_RATE_WINDOW_S = 300
_RESOLVE_RATE_PER_DEVICE = 20
# Venue-wide ceiling a phone can't reset by inventing device ids.
_RESOLVE_RATE_PER_IP = 200
_resolve_rate_lock = threading.Lock()
# Identification runs once per (debounced) search; choice events a few per search.
# Generous for a real singer, but a script can't hammer the matcher or fill the log.
_IDENTIFY_RATE_PER_DEVICE = 120
_IDENTIFY_RATE_PER_IP = 1500
_EVENT_RATE_PER_DEVICE = 120
_EVENT_RATE_PER_IP = 1500


_CLAIM_RATE_PER_DEVICE = 20
_CLAIM_RATE_PER_IP = 60   # claims can return edit tokens: keep the old venue ceiling


def _resolve_rate_limited(device_id, bucket="resolve", per_device=None, per_ip=None):
    """Sliding-window limiter per device id AND per IP (the venue ceiling a phone
    can't reset by inventing device ids). ``bucket`` keeps endpoints' budgets apart."""
    now = time.monotonic()
    per_device = per_device or _RESOLVE_RATE_PER_DEVICE
    per_ip = per_ip or _RESOLVE_RATE_PER_IP
    keys = [(f"{bucket}:ip:{_client_ip(request)}", per_ip)]
    if device_id:
        keys.append((f"{bucket}:dev:{device_id}", per_device))
    with _resolve_rate_lock:
        # Drop idle identities so made-up device ids can't grow memory.
        for k in [k for k, q in _resolve_rate_state.items()
                  if not q or q[-1] < now - _RESOLVE_RATE_WINDOW_S]:
            del _resolve_rate_state[k]
        for key, limit in keys:
            q = _resolve_rate_state[key]
            while q and q[0] < now - _RESOLVE_RATE_WINDOW_S:
                q.popleft()
            if len(q) >= limit:
                return True
        for key, _limit in keys:
            _resolve_rate_state[key].append(now)
    return False


def _resolve_query(query):
    """gen's verdict for ``query`` (cached), or None when unavailable."""
    key = " ".join(query.split()).casefold()
    if key in _resolve_cache:
        return _resolve_cache[key]
    gen = getattr(current_app, "gen_client", None)
    if gen is None or not gen.singer_flow_configured():
        return None
    try:
        verdict = gen.resolve_search(query)
    except Exception as exc:   # offline / gen hiccup: search just stays empty
        current_app.logger.info("search resolve unavailable: %s", exc)
        return None
    # gen answers reason "unavailable" when Gemini timed out / errored (it doesn't
    # cache those either) — don't pin a transient miss here until the next restart.
    if isinstance(verdict, dict) and verdict.get("reason") == "unavailable":
        return verdict
    if len(_resolve_cache) >= _RESOLVE_CACHE_MAX:
        _resolve_cache.pop(next(iter(_resolve_cache)))
    _resolve_cache[key] = verdict
    return verdict


@sing_bp.route("/search/resolve", methods=["GET"])
@require_token
def search_resolve():
    """Auto-correct a search that found nothing.

    → ``{corrected: {artist, title}, kind, typed, songs, split}`` when gen
    confidently names a song — gen's job-flow tidy ("Tidied to …" for a
    formatting-only fix, "Corrected to …" for a real one). ``songs`` is our
    search for the corrected song when its text differs (may be empty: the
    singer still gets the tidied artist/title pre-filled into the make-it form);
    ``{alternatives: [{artist, title}]}`` for an ambiguous query ("Did you
    mean…?"); ``{split: {artist, title}}`` when gen only split the query;
    ``{}`` otherwise (the empty-state triage stays as it is).
    """
    query = (request.args.get("q") or "").strip()[:200]
    if len(query) < 3:
        return jsonify({})
    if _resolve_rate_limited((request.args.get("device_id") or "").strip()[:64]):
        return jsonify({"error": "rate_limited"}), 429
    verdict = _resolve_query(query) or {}
    kind = verdict.get("kind")
    _search_log("resolve", query, {k: verdict.get(k) for k in (
        "kind", "confident", "canonical_artist", "canonical_title", "engine", "typed_artist", "typed_title")})
    typed_artist = (verdict.get("typed_artist") or "").strip()
    typed_title = (verdict.get("typed_title") or "").strip()
    split = {"artist": typed_artist, "title": typed_title} if typed_artist and typed_title else None
    if kind in ("cosmetic", "content") and verdict.get("confident"):
        artist = (verdict.get("canonical_artist") or "").strip()
        title = (verdict.get("canonical_title") or "").strip()
        if artist and title:
            songs = []
            corrected_q = f"{artist} {title}"
            # A case-only tidy searches the same text we just found nothing for.
            if " ".join(corrected_q.split()).casefold() != " ".join(query.split()).casefold():
                from routes import unified_search
                songs = unified_search(
                    corrected_q, current_app._get_current_object(), grouped=True,
                    catalog_limit=_safe_int(current_app.kj_config.get("sing_search_catalog_limit"), 60),
                ).get("songs") or []
                songs = _offerable(songs)
            return jsonify({"corrected": {"artist": artist, "title": title}, "kind": kind,
                            "typed": query, "songs": songs, "split": split})
    if kind == "ambiguous":
        alts = [a for a in (verdict.get("alternatives") or [])
                if isinstance(a, dict) and a.get("artist") and a.get("title")][:4]
        if alts:
            return jsonify({"alternatives": [{"artist": a["artist"], "title": a["title"]} for a in alts]})
    if split:
        return jsonify({"split": split})
    return jsonify({})


# --- Singer-facing version details + preview ------------------------------
# The public host (sing.nomadkaraoke.com) blocks every non-sing endpoint, so
# the version-picker's technical-details modal and preview player need their
# own token-gated routes here. They delegate to the same implementations the
# KJ UI uses (mediainfo probe, PreviewService) — no duplicated logic.

# KJ-static assets the singer preview modal reuses (preview player + CDG
# renderer + hls.js). Whitelist, never a raw path.
_LIB_FILES = {
    "preview.js": ("static", "preview.js"),
    "cdg.js": ("static", "cdg.js"),
    "hls.min.js": (os.path.join("static", "vendor"), "hls.min.js"),
}

# Preview transcodes can be expensive; keep one phone from hammering the box
# during a live show. Distinct bucket so it never eats the submit budget.
_preview_rate_limit_state = defaultdict(deque)

# Descriptor sources a singer can legitimately reach from their search
# results. "make"/"kj_pick" have nothing to stream; anything else is noise.
_SING_PREVIEW_SOURCES = {"local", "divebar", "youtube"}


@sing_bp.route("/lib/<name>", methods=["GET"])
@require_token
def lib_file(name):
    entry = _LIB_FILES.get(name)
    if not entry:
        abort(404)
    folder, fname = entry
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), folder)
    return send_from_directory(base, fname)


@sing_bp.route("/media-info", methods=["POST"])
@require_token
def media_info():
    """Technical details for a library file (format pill → details modal).

    Same path validation + ffprobe as the KJ's /media/info, but the on-disk
    path is withheld from the response — singers get the spec sheet, not the
    server's filesystem layout.
    """
    import mediainfo
    from routes import _resolve_media_path

    data = request.get_json(force=True, silent=True) or {}
    file_path = (data.get("file_path") or "").strip()
    if not file_path:
        return jsonify({"ok": False, "error": "file_path is required"}), 400
    real = _resolve_media_path(file_path)
    if not real:
        return jsonify({"ok": False, "error": "File not found"}), 404
    info = mediainfo.probe_media_info(real)
    info.pop("path", None)
    info["filename"] = os.path.basename(real)
    return jsonify(info)


def _entry_previewable(entry):
    """True when a rotation entry has a linked file present on disk."""
    if not entry:
        return False
    path = entry.get("file_path")
    if not path:
        return False
    try:
        return os.path.exists(path)
    except (TypeError, ValueError):
        return False


def _entry_quick_preview_descriptor(entry_id):
    """Local preview descriptor for a make-it entry's quick (draft) version."""
    try:
        entry_id = int(entry_id)
    except (TypeError, ValueError):
        return None
    rotation_mgr = getattr(current_app, "rotation", None)
    if rotation_mgr is None:
        return None
    entry = rotation_mgr.store.get_entry(entry_id)
    if not entry or not entry.get("gen_job_id"):
        return None
    rec = rotation_mgr.store.get_quick_version(entry["gen_job_id"])
    path = (rec or {}).get("file_path")
    if not rec or rec.get("status") not in ("ready", "chosen", "upgraded") or not path:
        return None
    if not os.path.exists(path):
        return None
    return {"source": "local", "file_path": path, "title": entry.get("song_artist") or ""}


def _entry_preview_descriptor(entry_id):
    """Build a local preview descriptor for a rotation entry, or None."""
    try:
        entry_id = int(entry_id)
    except (TypeError, ValueError):
        return None
    rotation_mgr = getattr(current_app, "rotation", None)
    if rotation_mgr is None:
        return None
    entry = rotation_mgr.store.get_entry(entry_id)
    if not _entry_previewable(entry):
        return None
    return {
        "source": "local",
        "file_path": entry["file_path"],
        "title": entry.get("song_artist") or "",
    }


@sing_bp.route("/preview/resolve", methods=["POST"])
@require_token
def preview_resolve():
    cfg = current_app.kj_config
    limit = _safe_int(cfg.get("sing_preview_rate_limit"), 12)
    window = _safe_int(cfg.get("sing_preview_rate_window_s"), 60)
    if _rate_limit_exceeded(_client_ip(request), limit, window,
                            state=_preview_rate_limit_state):
        return jsonify({"mode": "unavailable",
                        "reason": "Too many previews — wait a moment"}), 429
    descriptor = request.get_json(silent=True) or {}
    if not isinstance(descriptor, dict):
        return jsonify({"mode": "unavailable", "reason": "Invalid request"}), 400
    # "entry" — preview a song already on tonight's rotation by its entry id
    # (My songs / Rotation tab). Resolved server-side so the file path never
    # leaves the box; only entries with a linked, present file qualify.
    if descriptor.get("source") in ("entry", "entry_quick"):
        # "entry_quick" — the make-it entry's quick (draft) version, before the
        # singer decides whether to sing it. Same server-side resolution.
        build = (_entry_quick_preview_descriptor if descriptor.get("source") == "entry_quick"
                 else _entry_preview_descriptor)
        descriptor = build(descriptor.get("entry_id"))
        if descriptor is None:
            return jsonify({"mode": "unavailable",
                            "reason": "Not ready to preview yet"}), 404
    if descriptor.get("source") not in _SING_PREVIEW_SOURCES:
        return jsonify({"mode": "unavailable", "reason": "Invalid request"}), 400
    preview = getattr(current_app, "preview", None)
    if preview is None:
        return jsonify({"mode": "unavailable", "reason": "Preview not available"}), 503
    # Deliberately NOT recording preview stats — the KJ-side play/preview
    # counters mean "the KJ auditioned this file"; singer curiosity would
    # drown that signal.
    return jsonify(preview.resolve(descriptor))


@sing_bp.route("/preview/close", methods=["POST"])
@require_token
def preview_close():
    from routes import preview_close as _impl
    return _impl()


@sing_bp.route("/preview/stream/<tok>", methods=["GET"])
@require_token
def preview_stream(tok):
    from routes import preview_stream as _impl
    return _impl(tok)


@sing_bp.route("/preview/cdg/<tok>/<part>", methods=["GET"])
@require_token
def preview_cdg(tok, part):
    from routes import preview_cdg as _impl
    return _impl(tok, part)


@sing_bp.route("/preview/hls/<tok>/<path:name>", methods=["GET"])
@require_token
def preview_hls(tok, name):
    from routes import preview_hls as _impl
    resp = current_app.make_response(_impl(tok, name))
    t = request.args.get("t")
    if t and name.endswith(".m3u8") and resp.status_code == 200:
        # Native players (AVPlayer/ExoPlayer) fetch the relative segment URLs
        # without our session cookie or the playlist's query, so carry the
        # event code on every segment line. Requests without ?t= (the web
        # player, which has the cookie) get the playlist untouched.
        resp.direct_passthrough = False
        suffix = "t=" + quote(t, safe="")
        lines = []
        for line in resp.get_data(as_text=True).splitlines():
            if line.strip() and not line.startswith("#"):
                line += ("&" if "?" in line else "?") + suffix
            lines.append(line)
        resp.set_data("\n".join(lines) + "\n")
        resp.headers.pop("Content-Length", None)
        resp.headers.pop("ETag", None)
        resp.headers.pop("Last-Modified", None)
    return resp


# --- Tipping (tip-for-heart priority) --------------------------------------
# The KJ configures payment handles in config.json; singers tip through their
# own payment app, then file a claim here. The claim rides the existing
# sing_requests queue (source_type="tip", like the "reorder" meta-request) so
# the KJ confirms it from the normal Requests panel — confirmation hearts the
# singer's entries and, at/above the threshold, applies the same +1 priority
# bump as the KJ-UI "bump up" button. Never auto-approved: the KJ should see
# the money arrive before priority changes.

# Zero-config fallback: the live tips page (Stripe + Cash App + Venmo +
# PayPal + Zelle) that already exists on the public website. Means tipping is
# ON out of the box; the KJ can disable or override from the Public Request
# Form modal.
_DEFAULT_TIP_PAGE_URL = "https://nomadkaraoke.com/tip"

_MAX_TIP_AMOUNT = 500

_tip_rate_limit_state = defaultdict(deque)


def _tip_settings(cfg, store):
    """Effective tip settings: KJ modal (rotation_meta) > config.json > defaults.

    Returns a plain dict with keys: enabled, kj_name, venmo, cashapp, paypal,
    zelle, stripe_url, threshold.
    """
    cfg = cfg or {}
    saved = {}
    if store is not None:
        try:
            saved = store.get_tip_settings()
        except Exception:
            saved = {}

    def pick(key, cfg_key, default=""):
        if key in saved:
            return saved[key]
        return cfg.get(cfg_key, default)

    enabled = saved.get("enabled")
    if enabled is None:
        enabled = cfg.get("sing_tips_enabled")
    threshold = pick("threshold", "sing_tip_priority_threshold", 20)
    try:
        threshold = max(0, float(threshold))
    except (TypeError, ValueError):
        threshold = 20
    return {
        "enabled": enabled,   # None = default-on
        "kj_name": str(pick("kj_name", "sing_tip_kj_name") or "").strip(),
        "venmo": str(pick("venmo", "sing_tip_venmo") or "").strip(),
        "cashapp": str(pick("cashapp", "sing_tip_cashapp") or "").strip(),
        "paypal": str(pick("paypal", "sing_tip_paypal") or "").strip(),
        "zelle": str(pick("zelle", "sing_tip_zelle") or "").strip(),
        "stripe_url": str(pick("stripe_url", "sing_tip_stripe_url") or "").strip(),
        "threshold": int(threshold) if float(threshold).is_integer() else threshold,
    }


def _tip_methods(settings, cfg=None):
    """Build the singer-facing method list from effective settings.

    amount_style tells the client how to deep-link a chosen amount:
    "path" appends /<amount> (Cash App, PayPal.me), "venmo" appends the
    Venmo pay-intent query, "copy" is a copy-to-clipboard value (Zelle),
    "none" opens the URL as-is (Stripe card link, tip page).
    """
    methods = []
    if settings["cashapp"]:
        methods.append({"key": "cashapp", "label": "CashApp",
                        "url": f"https://cash.app/${settings['cashapp'].lstrip('$')}",
                        "amount_style": "path"})
    if settings["venmo"]:
        methods.append({"key": "venmo", "label": "Venmo",
                        "url": f"https://venmo.com/{settings['venmo'].lstrip('@')}",
                        "amount_style": "venmo"})
    if settings["paypal"]:
        methods.append({"key": "paypal", "label": "PayPal",
                        "url": f"https://paypal.me/{settings['paypal']}",
                        "amount_style": "path"})
    if settings["zelle"]:
        methods.append({"key": "zelle", "label": "Zelle",
                        "value": settings["zelle"],
                        "amount_style": "copy"})
    if settings["stripe_url"].startswith("https://"):
        methods.append({"key": "stripe", "label": "Card",
                        "url": settings["stripe_url"],
                        "amount_style": "none"})
    # Legacy custom-URL config key still honoured (config.json only).
    custom = str((cfg or {}).get("sing_tip_url") or "").strip()
    if custom.startswith(("http://", "https://")):
        methods.append({
            "key": "custom",
            "label": str((cfg or {}).get("sing_tip_url_label") or "Tip link").strip(),
            "url": custom,
            "amount_style": "none",
        })
    if not methods:
        methods.append({
            "key": "page",
            "label": "Tip — card, Venmo, Cash App & more",
            "url": _DEFAULT_TIP_PAGE_URL,
            "amount_style": "none",
        })
    return methods


def _tips_enabled(settings):
    if settings["enabled"] is False:
        return False
    return True   # methods list always has at least the page fallback


@sing_bp.route("/tip-info", methods=["GET"])
@require_token
def tip_info():
    cfg = current_app.kj_config
    settings = _tip_settings(cfg, getattr(current_app, "sing_store", None))
    return jsonify({
        "enabled": _tips_enabled(settings),
        "threshold": settings["threshold"],
        "kj_name": settings["kj_name"],
        "methods": _tip_methods(settings, cfg),
    })


@sing_bp.route("/event-info", methods=["GET"])
@require_token
def event_info():
    """Venue context for the singer UI footer: the KJ's free-text message, the
    notices they've switched on (pre-built — phone chargers, wifi, … — or their
    own, with icon), their social/contact links, and whether to ask singers for
    photo/video consent."""
    store = getattr(current_app, "sing_store", None)
    footer = {"message": "", "notices": [], "social": {}, "ask_photo_consent": False}
    if store is not None:
        try:
            footer = store.get_footer_settings()
        except Exception:
            pass
    settings = _tip_settings(current_app.kj_config, store)
    return jsonify({
        "kj_name": settings.get("kj_name") or "",
        "footer_message": footer.get("message") or "",
        "notices": footer.get("notices") or [],
        # Icon/text for the KJ's own notices and their edits to pre-built ones
        # (only the switched-on ones); the rest use the translated defaults.
        "notice_defs": {k: v for k, v in (footer.get("notice_defs") or {}).items()
                        if k in (footer.get("notices") or [])},
        "social": footer.get("social") or {},
        "ask_photo_consent": bool(footer.get("ask_photo_consent")),
        # Make-it jobs also get a quick scrolling-lyrics draft within minutes.
        "make_quick_version": bool((current_app.kj_config or {}).get("make_quick_version_enabled", True)),
    })


@sing_bp.route("/tip-claim", methods=["POST"])
@require_token
def tip_claim():
    cfg = current_app.kj_config
    store = current_app.sing_store
    if not _tips_enabled(_tip_settings(cfg, store)):
        return jsonify({"error": "tips_disabled"}), 400
    if _rate_limit_exceeded(_client_ip(request), 5, 600,
                            state=_tip_rate_limit_state):
        return jsonify({"error": "rate_limited"}), 429

    data = request.get_json(force=True, silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "body must be a JSON object"}), 400
    singer_name = str(data.get("singer_name") or "").strip()
    device_id = str(data.get("device_id") or "").strip()[:64]
    method = str(data.get("method") or "").strip()[:32]
    if not singer_name:
        return jsonify({"error": "singer_name is required"}), 400
    try:
        amount = round(float(data.get("amount")), 2)
    except (TypeError, ValueError):
        return jsonify({"error": "amount must be a number"}), 400
    if not (0 < amount <= _MAX_TIP_AMOUNT):
        return jsonify({"error": f"amount must be between 0 and {_MAX_TIP_AMOUNT}"}), 400

    # Same device-alias override as /submit — a KJ-corrected name wins.
    if device_id:
        canonical = store.get_alias(device_id)
        if canonical:
            singer_name = canonical

    # Phone is optional context for the KJ; silently drop a malformed one
    # rather than failing the claim (the money already moved).
    phone = (data.get("phone") or "").strip()
    if phone and not _PHONE_RE.match(phone):
        phone = ""

    req = store.create_request(
        singer_name=singer_name,
        phone=phone,
        song_artist="",
        song_title="",
        source_type="tip",
        source_ref=None,
        source_meta={"amount": amount, "method": method},
        notes=f"Tip claim: ${amount:g}" + (f" via {method}" if method else ""),
        user_agent=request.headers.get("User-Agent", "")[:500],
        device_id=device_id or None,
    )
    return jsonify({
        "request": {**_public_request_view(req), "edit_token": req.get("edit_token")},
    })


def _auto_approve_failure_reason(req, exc):
    """KJ-facing one-liner for why auto-approve left ``req`` in the panel."""
    if req.get("source_type") == "kj_pick":
        return "No playable version could be picked automatically — choose one below."
    detail = str(exc).strip() or exc.__class__.__name__
    return f"Couldn't add automatically: {detail[:160]}"


def _auto_approve_song(store, req):
    """Approve a singer's song request without the KJ — the one path shared by
    submit, change and edit-while-pending so they all behave the same.

    kj_pick binds to its best version (same pick as the admin picker's ⭐ BEST);
    a superseding change takes over the original's slot. The request is marked
    auto_status='in_progress' while this runs so the KJ panel shows "Adding
    automatically…" instead of an Approve button (and the approve route refuses
    a double-add). On failure it stays pending with auto_status='failed' and a
    reason the KJ panel shows. Returns True if approved.
    """
    from routes import (AUTO_APPROVE_STALE_S, approve_sing_request, apply_supersede,
                        maybe_auto_reorder, resolve_kj_pick_best)

    app = current_app._get_current_object()
    if not store.claim_approval(req["id"], AUTO_APPROVE_STALE_S):
        return False   # someone else (KJ click / another change) is approving it
    try:
        to_approve = req
        if req.get("source_type") == "kj_pick":
            to_approve = resolve_kj_pick_best(app, req, current_app.kj_config or {})
        entry_id = approve_sing_request(app, to_approve)
        store.mark_approved(to_approve["id"], linked_entry_id=entry_id)
        store.set_auto_status(req["id"], None)
        apply_supersede(app, to_approve, entry_id)
    except Exception as exc:
        current_app.logger.exception("Auto-approve failed for request %s; keeping pending", req["id"])
        store.set_auto_status(req["id"], "failed", _auto_approve_failure_reason(req, exc))
        return False
    # Auto-reorder if the KJ enabled it (best-effort; never fail the request).
    maybe_auto_reorder(app)
    return True


# One make submit at a time per device, so a repeat can't race the first
# one's gen call (see submit).
_make_submit_locks = defaultdict(threading.Lock)
_make_submit_locks_guard = threading.Lock()
_NO_LOCK = contextlib.nullcontext()


def _make_submit_lock(device_id):
    with _make_submit_locks_guard:
        return _make_submit_locks[device_id or ""]


@sing_bp.route("/submit", methods=["POST"])
@require_token
def submit():
    """Create a new pending request (or auto-approve if configured).

    Since v0.145.0 the singer UI calls this straight from a search row's
    Request (no confirm step); duet partners arrive later via
    ``/requests/<id>/singers`` unless the make screen sent them.
    """
    cfg = current_app.kj_config
    store = current_app.sing_store

    data = request.get_json(force=True, silent=True) or {}
    if _singer_rate_limited(request, data):
        return _singer_rate_limited_response(request, data)

    def _reject(error):
        _refund_device_rate_slot()
        return jsonify({"error": error}), 400

    singer_name = (data.get("singer_name") or "").strip()
    device_id = (data.get("device_id") or "").strip()[:64]
    phone = (data.get("phone") or "").strip()
    song_artist = (data.get("song_artist") or "").strip()
    song_title = (data.get("song_title") or "").strip()
    source_type = (data.get("source_type") or "").strip()
    source_ref = data.get("source_ref") or None
    source_meta = data.get("source_meta") or None
    notes = (data.get("notes") or "").strip()
    photo_consent = data.get("photo_consent")
    if photo_consent not in (None, "", "yes", "no"):
        return _reject("photo_consent must be 'yes' or 'no'")
    instagram = data.get("instagram")
    if instagram is not None:
        try:
            instagram = _normalize_instagram(instagram)
        except ValueError as e:
            return _reject(str(e))
    additional_raw = data.get("additional_singers")
    additional, additional_err = _validate_additional_singers(additional_raw)
    if additional_err:
        return _reject(additional_err)

    if not singer_name:
        return _reject("singer_name is required")
    # Device alias override — a KJ or the singer themselves may have renamed this
    # device's singer; the typed name (from the device's localStorage) is stale
    # until they refresh, so the canonical name wins. Keeps a renamed singer from
    # re-splitting into their old name every time they add another song.
    # Except a "song for a friend": the typed name is deliberately someone else,
    # so the phone owner's alias must not overwrite it.
    for_friend = data.get("for_friend") is True
    if device_id and not for_friend:
        canonical = store.get_alias(device_id)
        if canonical:
            singer_name = canonical
    # Phone is optional — KJs use it to text singers when they're up, but
    # singers can opt out. If supplied, the format must still parse so the
    # KJ doesn't waste time trying to dial garbage.
    if phone and not _PHONE_RE.match(phone):
        return _reject("phone format invalid")
    if source_type not in _ALLOWED_SOURCES:
        return _reject(f"source_type must be one of {sorted(_ALLOWED_SOURCES)}")
    if store.is_simple_mode() and source_type not in _SIMPLE_MODE_SOURCES:
        return _reject("simple_mode_disabled_source")
    if source_type in {"local", "divebar", "kn", "youtube"} and not source_ref:
        return _reject("source_ref is required for this source_type")
    if source_type == "make":
        # Phase C — the KJ can turn this feature off per-event when they're
        # too busy to do same-night lyrics reviews. Defence-in-depth against
        # a stale sing.js from before the toggle flipped.
        if not store.is_accepting_make_requests():
            return _reject("make_requests_disabled")
        if not (song_artist and song_title):
            return _reject("song_artist and song_title are required for make")
    if source_type == "kj_pick":
        err = _validate_kj_pick_payload(data)
        if err:
            return _reject(err)
        source_meta = _trim_kj_pick_versions(source_meta, cfg)
        if not (song_artist and song_title):
            return _reject("song_artist and song_title are required for kj_pick")

    # Duet-partner dedup: fold typed partner names onto tonight's canonical
    # singer spellings ("sara" → "Sarah B.") so the rotation's exact-string
    # identity doesn't sprout near-duplicate singers.
    if additional:
        additional = _canonicalize_partners(
            current_app._get_current_object(), additional, singer_name)

    # Make-it: the singer's own karaoke-gen job is created right now, on their
    # verified gen account (see sing_make) — before the request row exists, so
    # a gen refusal (expired sign-in, stale search) leaves nothing behind.
    # A repeat submit of the same audio choice from the same device (a double
    # tap, a retry) returns the request it already made: gen's search session
    # is single-use, so asking again would 409 after a success (live 2026-10-22).
    gen_job_id = None
    with _make_submit_lock(device_id) if source_type == "make" else _NO_LOCK:
        if source_type == "make":
            # Tag the make with the signed-in gen account (hashed), so after "not
            # you?" + another sign-in the same song is that account's own make.
            acct = store.get_gen_account(device_id) if device_id else None
            if isinstance(source_meta, dict):
                source_meta = {**source_meta, "gen_account": hashlib.sha256(
                    (acct["email"] if acct else "").encode()).hexdigest()[:16]}
            existing = store.find_make_request(device_id, singer_name, song_artist, song_title,
                                               source_meta)
            if existing:
                _refund_device_rate_slot()
                return jsonify({
                    "request": {**_public_request_view(existing), "edit_token": existing.get("edit_token")},
                    "auto_approved": existing.get("status") == "approved",
                })
            if _make_limit_reached(store, cfg, device_id):
                _refund_device_rate_slot()
                return jsonify({"error": "make_limit"}), 429
            import sing_make
            gen_job_id, make_err = sing_make.create_job(
                current_app._get_current_object(), device_id, song_artist, song_title, source_meta)
            if make_err:
                _refund_device_rate_slot()
                return make_err

        req = store.create_request(
            singer_name=singer_name,
            phone=phone,
            song_artist=song_artist,
            song_title=song_title,
            source_type=source_type,
            source_ref=source_ref,
            source_meta=source_meta,
            notes=notes,
            additional_singers=additional,
            user_agent=request.headers.get("User-Agent", "")[:500],
            device_id=device_id or None,
        )

        if gen_job_id:
            req = store.set_request_gen(req["id"], gen_job_id, "submitted")

    # Social-media photo consent rides along with each request (the device
    # remembers the singer's choice), recorded against the canonical name so
    # the KJ's rotation shows it. Best-effort — never fail a song request.
    # The phone owner's choice is theirs alone — never apply it to a friend.
    if photo_consent and not for_friend:
        try:
            if photo_consent == "yes" and "instagram" in data:
                store.set_photo_consent(singer_name, photo_consent, source="singer",
                                        instagram=instagram)
            else:
                store.set_photo_consent(singer_name, photo_consent, source="singer")
        except Exception:
            current_app.logger.exception("submit: photo consent write failed")

    auto_approved = False
    # Auto-approve also handles kj_pick: rather than deferring to the KJ, bind
    # the request to its highest-priority version (the same one the admin picker
    # marks ⭐ BEST) so a rotation entry with a real file is created. Any failure
    # to resolve a version keeps the request pending for manual review.
    # Make-its ALWAYS go straight in (as "Being Made (!)"): the job is already
    # running and there's nothing for the KJ to decide — a song too hard to
    # review live just stays at the bottom un-reviewed.
    if store.is_auto_approve() or gen_job_id:
        auto_approved = _auto_approve_song(store, req)
        req = store.get_request(req["id"])

    return jsonify(
        {
            # edit_token is returned ONCE here so the submitting device can store
            # it for self-service (cancel/edit). It is intentionally absent from
            # _public_request_view (used by /my-requests and /status).
            "request": {**_public_request_view(req), "edit_token": req.get("edit_token")},
            "auto_approved": auto_approved,
        }
    )


@sing_bp.route("/push/subscribe", methods=["POST"])
@require_token
def push_subscribe():
    """Persist a Web Push subscription for the current event token + singer."""
    store = current_app.sing_store
    token = _extract_token()
    data = request.get_json(force=True, silent=True) or {}
    phone = (data.get("phone") or "").strip()
    device_id = str(data.get("device_id") or "").strip()[:64]
    singer_name = (data.get("singer_name") or "").strip()
    sub = data.get("subscription") or {}
    endpoint = (sub.get("endpoint") or "").strip()
    keys = sub.get("keys") or {}
    p256dh = (keys.get("p256dh") or "").strip()
    auth_key = (keys.get("auth") or "").strip()

    # Phone is optional at signup, so a sub is keyed by phone OR device_id
    # (the device that made the singer's requests). 2026-09-24: a phone-less
    # singer got 6 × 400 here and silently never received a push.
    if not ((phone or device_id) and singer_name and endpoint and p256dh and auth_key):
        return jsonify({"error": "missing fields"}), 400
    if phone and not _PHONE_RE.match(phone):
        return jsonify({"error": "phone format invalid"}), 400

    user_agent = request.headers.get("User-Agent", "")[:500]
    store.insert_push_subscription(
        token=token, phone=phone, singer_name=singer_name,
        endpoint=endpoint, p256dh=p256dh, auth=auth_key,
        user_agent=user_agent, device_id=device_id or None,
    )
    return ("", 204)


@sing_bp.route("/push/unsubscribe", methods=["POST"])
@require_token
def push_unsubscribe():
    """Soft-disable a subscription by endpoint for the current event token."""
    store = current_app.sing_store
    token = _extract_token()
    data = request.get_json(force=True, silent=True) or {}
    endpoint = (data.get("endpoint") or "").strip()
    if not endpoint:
        return jsonify({"error": "endpoint required"}), 400
    store.disable_push_subscription_by_endpoint(token, endpoint)
    return ("", 204)


@sing_bp.route("/telnyx/webhook", methods=["POST"])
def telnyx_webhook():
    """Inbound Telnyx webhook: delivery receipts + STOP/HELP opt-outs.

    Lives on the sing blueprint because the public host (sing.nomadkaraoke.com)
    only routes `sing.*` endpoints — this is the one publicly-reachable surface.
    Unauthenticated but Ed25519 signature-verified against TELNYX_PUBLIC_KEY
    (``sms_config['public_key']``); if that's unset the check fails closed.

    Always 200-acks recognised events so Telnyx won't retry. 401 only on a
    signature failure. Carrier-side STOP responses are auto-sent by Telnyx; we
    mirror the opt-out locally so the KJ send path refuses opted-out numbers.
    """
    import sms as sms_mod

    sms_cfg = getattr(current_app, "sms_config", None) or {}
    sms_store = getattr(current_app, "sms_store", None)

    raw_body = request.get_data(as_text=True)
    signature = request.headers.get("telnyx-signature-ed25519", "")
    timestamp = request.headers.get("telnyx-timestamp", "")

    if not sms_mod.verify_webhook_signature(
        sms_cfg.get("public_key"), signature, timestamp, raw_body,
    ):
        return jsonify({"error": "invalid signature"}), 401

    try:
        payload = json.loads(raw_body) if raw_body else {}
    except ValueError:
        return ("", 200)  # acked; malformed body, nothing to act on

    evt = sms_mod.parse_webhook_event(payload)
    if sms_store is None:
        return ("", 200)

    if evt["kind"] == "dlr" and evt["message_id"]:
        sms_store.update_status_by_telnyx_id(
            evt["message_id"], evt["status"] or "unknown", error=evt["error"],
        )
    elif evt["kind"] == "inbound":
        keyword = sms_mod.classify_inbound_keyword(evt["text"])
        phone = evt["from"]
        if phone and keyword == "stop":
            sms_store.record_opt_out(phone, keyword=(evt["text"] or "").strip()[:32])
        elif phone and keyword == "start":
            sms_store.clear_opt_out(phone)

    return ("", 200)


@sing_bp.route("/now", methods=["GET"])
@require_token
def now_playing():
    """Lightweight 'what's playing now' payload for the landing page widget."""
    rotation = getattr(current_app, "rotation", None)
    if rotation is None:
        return jsonify({"now_singing": None, "up_next": None, "queued_count": 0})
    _entries, _active, now_playing_dict = _build_now_playing(rotation)
    return jsonify(now_playing_dict)


@sing_bp.route("/rotation", methods=["GET"])
@require_token
def rotation():
    """Full active rotation with cumulative wait estimates per entry.

    Singer-facing landing page expander. Token-gated like /sing/now.
    Returns first-name + song + status + (expected_s, range_low_s,
    range_high_s) for every active (non-done/non-left) entry.
    """
    rotation_mgr = getattr(current_app, "rotation", None)
    if rotation_mgr is None:
        return jsonify({"entries": [], "spread_source": "fallback"})

    entries, active, _np = _build_now_playing(rotation_mgr)
    estimates, spread_source = compute_all_estimates(entries, current_app.kj_config)

    out = []
    for entry, est in zip(active, estimates):
        singer = entry.get("singer") or ""
        out.append({
            "position": est["position"],
            "first_name": singer.split()[0] if singer else "",
            "display_name": _display_names(singer),
            "song_artist": entry.get("song_artist") or "",
            "status": entry.get("status") or "",
            # Singers can ▶ preview any song that's already on the box (the
            # path itself is never exposed — see /preview/resolve "entry").
            "entry_id": entry.get("id"),
            "previewable": _entry_previewable(entry),
            "now_singing": est["now_singing"],
            "expected_s": est["expected_s"],
            "range_low_s": est["range_low_s"],
            "range_high_s": est["range_high_s"],
        })
    return jsonify({"entries": out, "spread_source": spread_source})


# --- Known-singer matching (duet partner dedup) ----------------------------
# Rotation identity is the exact singer-name string (fairness weave, stats,
# bias all match on it), so a partner typed as "sara" when "Sarah B." already
# sings tonight creates a phantom duplicate. Submissions canonicalize partner
# names against tonight's known singers; the confirm screen offers the same
# list as tap-to-add chips (the names are already public on the venue screen).

def _known_singer_names(app):
    """Every singer name known to tonight's event, first-seen casing kept.

    Sources: rotation entries (primary ``singer`` + every ``singers_json``
    member, any status — a Done singer is still a known person) and active
    sing requests (pending/approved primaries + their partners).
    """
    names = []
    seen = set()

    def add(name):
        n = (name or "").strip()
        if not n:
            return
        key = _fold_name(n)
        if key and key not in seen:
            seen.add(key)
            names.append(n)

    rotation_mgr = getattr(app, "rotation", None)
    if rotation_mgr is not None:
        try:
            # include_done: get_rotation() drops Done/Left rows, but a singer
            # who has already sung is still tonight's singer.
            for entry in rotation_mgr.store.get_entries(include_done=True):
                for n in _entry_members(entry):
                    add(n)
        except Exception:
            current_app.logger.exception("known-singers: rotation scan failed")
    store = getattr(app, "sing_store", None)
    if store is not None:
        try:
            for status_filter in ("pending", "approved"):
                for req in store.list_requests(status=status_filter):
                    if not _belongs_to_current_night(store, req):
                        continue
                    add(req.get("singer_name"))
                    for p in (req.get("additional_singers") or []):
                        add(p.get("name"))
        except Exception:
            current_app.logger.exception("known-singers: request scan failed")
    return names


def _entry_members(entry):
    """Every person singing a rotation entry: its ``singers_json`` members, or
    the primary ``singer`` split on '&'/'+' when the KJ typed a duet as one
    name ("Anya & Celeste") — so a pair is never treated as one person."""
    raw = entry.get("singers_json")
    members = None
    if raw:
        try:
            members = json.loads(raw) if isinstance(raw, str) else raw
        except (ValueError, TypeError):
            members = None
    if not members:
        members = _split_duet_name(entry.get("singer"))
    return [str(m) for m in members if m]


def _split_duet_name(name):
    """Split a KJ-typed duet label ("Anya & Celeste", "Cam + Taylor") into
    member names. Only '&' and '+' separate — 'and' can be part of a name."""
    parts = re.split(r"\s*[&+]\s*", (name or "").strip())
    return [p for p in (x.strip() for x in parts) if p]


def _fold_name(name):
    """Casefolded, accent-stripped, alnum+space form for name comparison."""
    return fold_name(name)


def match_known_singer(typed, known_names, exclude=None):
    """Return the canonical known-singer spelling for ``typed``, or None.

    Match ladder (conservative — a wrong merge is worse than a duplicate):
      1. Exact folded equality.
      2. Typed name equals the FIRST NAME of exactly one known singer
         ("sarah" → "Sarah B.", but ambiguous across "Sarah B."/"Sarah K."
         stays unmatched).
      3. Whole-name typo: Damerau-Levenshtein distance within a
         length-scaled budget (1 edit for 4-6 chars, 2 for 7+; short names
         must match exactly) with the same first letter, against exactly one
         known singer.
    ``exclude`` (the requester's own name) never matches — a partner "who is
    the requester" is user error, not a dedup target.
    """
    typed_fold = _fold_name(typed)
    if not typed_fold:
        return None
    exclude_fold = _fold_name(exclude) if exclude else None
    candidates = [
        (n, _fold_name(n)) for n in known_names
        if _fold_name(n) and _fold_name(n) != exclude_fold
    ]
    for name, fold in candidates:
        if fold == typed_fold:
            return name
    first_name_hits = [
        name for name, fold in candidates
        if " " not in typed_fold and fold.split()[0] == typed_fold
    ]
    if len(first_name_hits) == 1:
        return first_name_hits[0]
    if len(first_name_hits) > 1:
        # Ambiguous first name ("sarah" with Sarah B. AND Sarah C.) — stop
        # here; the typo pass could otherwise "uniquely" pick whichever
        # variant happens to sit within edit distance. Wrong merge > dup.
        return None
    try:
        from rapidfuzz.distance import DamerauLevenshtein

        def _budget(n):
            if n < 4:
                return 0
            return 1 if n < 7 else 2

        typo_hits = [
            name for name, fold in candidates
            if fold[:1] == typed_fold[:1]
            and DamerauLevenshtein.distance(typed_fold, fold)
                <= _budget(max(len(typed_fold), len(fold)))
        ]
        if len(typo_hits) == 1:
            return typo_hits[0]
    except Exception:
        pass
    return None


def _canonicalize_partners(app, partners, self_name):
    """Rewrite each partner's name to tonight's canonical spelling when an
    unambiguous known singer matches. Unmatched names pass through verbatim."""
    if not partners:
        return partners
    known = _known_singer_names(app)
    out = []
    for p in partners:
        matched = match_known_singer(p.get("name"), known, exclude=self_name)
        out.append({**p, "name": matched} if matched else p)
    return out


@sing_bp.route("/singers", methods=["GET"])
@require_token
def known_singers():
    """Tonight's known singer names for the confirm screen's partner chips."""
    return jsonify({
        "singers": _known_singer_names(current_app._get_current_object()),
    })


@sing_bp.route("/my-stats", methods=["GET"])
@require_token
def my_stats():
    """Song-history inspiration for the search screen.

    Returns the named singer's past songs (from the KJ's play-stats DB,
    matched on normalized singer name — same matching the KJ Song Stats
    panel uses) plus the venue's overall top songs. Both are "what gets sung
    here" data that's already public on the venue screen; no phone numbers
    or per-person data beyond song titles and counts.
    """
    stats = getattr(current_app, "stats", None)
    if stats is None:
        return jsonify({"my_songs": [], "top_songs": []})
    name = (request.args.get("name") or "").strip()

    def slim(rows, with_last=False):
        out = []
        for r in rows or []:
            item = {
                "artist": r.get("artist") or "",
                "title": r.get("title") or "",
                "plays": r.get("plays") or 0,
            }
            if with_last:
                item["last_sung"] = r.get("last_sung")
            out.append(item)
        return out

    my_songs = []
    if name:
        try:
            my_songs = stats.singer_songs(name, limit=50)
        except Exception:
            current_app.logger.exception("my-stats: singer_songs failed")
    try:
        top = stats.top_songs(limit=10)
    except Exception:
        current_app.logger.exception("my-stats: top_songs failed")
        top = []
    return jsonify({
        "my_songs": slim(my_songs, with_last=True),
        "top_songs": slim(top),
    })


@sing_bp.route("/status/<int:request_id>", methods=["GET"])
def status(request_id):
    """Return the singer's own request status.

    Requires a valid enabled event token AND the request row must belong to
    the current event (i.e. its stored token must match the active one).
    This prevents ID-guessing attacks and cross-event leakage after the KJ
    archives a rotation.
    """
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return jsonify({"error": "not_configured"}), 503

    token = _extract_token()
    if not token or not _is_token_valid(store, token):
        return jsonify({"error": "not_open"}), 403

    req = store.get_request(request_id)
    if req is None:
        return jsonify({"error": "not_found"}), 404

    # Scope the lookup to the current event — an old request from last week's
    # event must not be readable via today's token, even if the id is known.
    # Token-match is necessary but not sufficient: the token is reused across
    # nights, so also night-scope by created_at (see _belongs_to_current_night).
    if req.get("token") != token or not _belongs_to_current_night(store, req):
        return jsonify({"error": "not_found"}), 404

    response = {"request": _public_request_view(req)}

    rotation = getattr(current_app, "rotation", None)
    if rotation is not None:
        entries, _active, now_playing_dict = _build_now_playing(rotation)
        response["now_playing"] = now_playing_dict

        if req.get("linked_entry_id"):
            estimate = compute_estimate(entries, req["linked_entry_id"], current_app.kj_config)
            response["estimate"] = estimate
            response["queue"] = _public_queue_view(entries)

    return jsonify(response)


_MY_REQUESTS_MAX_IDS = 20


# Requests that are not songs the singer can see, change or cancel. Tips live
# on the Tip tab; a reorder is the KJ-facing record of a singer's reorder.
_NOT_A_SONG_SOURCES = frozenset({"tip", "reorder"})


def _my_request_items(store, ids, token, rotation_mgr, entries):
    """The /my-requests item for each of ``ids`` (in order) that exists, carries
    event code ``token`` and belongs to tonight. ``entries`` is the rotation as
    ``_build_now_playing`` returns it (the active queue). Shared with the app
    API's ``GET /sing/api/v1/me``."""
    # A sing_request stays 'approved' even after its rotation entry has been
    # sung, so the done screen needs to know which songs are already performed
    # (Done/Left) to move them out of the active list. `entries` is the ACTIVE
    # queue only (get_rotation drops done/left), so a linked id that isn't in
    # it is either performed or gone — resolve those with a targeted lookup.
    active_ids = {e["id"] for e in entries}
    # Host-cancelled entries stay in the rotation (visible to the KJ) but are
    # not the singer's queue slot any more — report them as removed, never
    # with a "#N in line" estimate.
    cancelled_ids = {e["id"] for e in entries
                     if (e.get("status") or "").lower() == "cancelled"}

    out = []
    for rid in ids:
        req = store.get_request(rid)
        # Drop unknown ids, foreign-token rows, and prior-night rows. The token
        # is reused across nights, so night-scope by created_at as well — else a
        # returning singer's stale localStorage ids leak into "tonight".
        if req is None or req.get("token") != token:
            continue
        if not _belongs_to_current_night(store, req):
            continue
        # A reorder meta-request is not a song: listing it gave the singer a
        # card whose Change/Cancel the server refuses (2026-12-03).
        if req.get("source_type") == "reorder":
            continue
        item = {"request": _public_request_view(req)}
        linked = req.get("linked_entry_id")
        performed = False
        if req.get("source_type") == "make":
            entry = None
            if linked and rotation_mgr is not None:
                entry = next((e for e in entries if e["id"] == linked), None)
            item["make"] = _make_progress(req, entry)
            quick = _make_quick_state(req, entry, rotation_mgr)
            if quick:
                item["quick"] = quick
        if linked:
            if linked in cancelled_ids:
                item["removed"] = True
            elif linked in active_ids:
                item["estimate"] = compute_estimate(
                    entries, linked, current_app.kj_config,
                )
                active_entry = next((e for e in entries if e["id"] == linked), None)
                item["previewable"] = _entry_previewable(active_entry)
            elif rotation_mgr is not None:
                # Not in the active queue — check whether it was sung (Done) or
                # the singer left, so the done screen files it under "Already
                # sung tonight" rather than showing a stale "in the queue".
                entry = rotation_mgr.store.get_entry(linked)
                status = ((entry or {}).get("status") or "").lower()
                if status in ("done", "left"):
                    performed = True
                else:
                    # Approved, but its entry is gone from the queue without
                    # being sung — the host cancelled or deleted it. Say so
                    # (the phone used to show "Added to the queue." forever).
                    item["removed"] = True
        # A song still being made can't be sung yet — a queue position would
        # tell the singer "you're next" for a video that doesn't exist.
        if item.get("make"):
            item.pop("estimate", None)
        item["performed"] = performed
        out.append(item)
    return out


@sing_bp.route("/my-requests", methods=["GET"])
@require_token
def my_requests():
    """Multi-id status feed for the singer's 'your night' done screen.

    Returns the requested ids in order, dropping unknown ids, ids whose stored
    token differs from the current event token, AND prior-night ids (the token
    is reused across nights, so token-match alone leaks yesterday's songs into
    "tonight" — see _belongs_to_current_night). Matches /sing/status.
    `now_playing` is included once at the top level so the done screen doesn't
    need a second round trip to populate the header.
    """
    store = current_app.sing_store
    raw = request.args.get("ids", "") or ""
    pieces = [p for p in raw.split(",") if p.strip()]
    if len(pieces) > _MY_REQUESTS_MAX_IDS:
        return jsonify({"error": f"max {_MY_REQUESTS_MAX_IDS} ids per call"}), 400
    try:
        ids = [int(p) for p in pieces]
    except ValueError:
        return jsonify({"error": "ids must be integers"}), 400

    token = _extract_token()
    rotation_mgr = getattr(current_app, "rotation", None)

    entries = []
    now_playing_dict = {"now_singing": None, "up_next": None, "queued_count": 0}
    if rotation_mgr is not None:
        entries, _active, now_playing_dict = _build_now_playing(rotation_mgr)

    out = _my_request_items(store, ids, token, rotation_mgr, entries)

    # Songs this device never submitted but the singer IS in — the KJ typed
    # them in from the KJ UI (picking the singer from tonight's list keeps the
    # spelling exact), or a duet partner submitted them from their own phone.
    # Who "the singer" is comes from the server's own records for this
    # device_id — never a name the phone claims — so another phone can't
    # pose as them. Offered for reordering only, never cancel/change.
    identity = _device_identity_folds(store, request.args.get("device_id"))
    if identity and entries:
        out.extend(_identity_matched_items(
            store, entries, identity, token,
            already_linked={it["request"].get("linked_entry_id") for it in out},
        ))

    return jsonify({"now_playing": now_playing_dict, "requests": out})


def _identity_display_name(rotation_mgr, entry_ids, identity):
    """The singer's own spelling, read off the first entry they're a member of
    (the reorder meta-request's display name for the KJ)."""
    for eid in entry_ids:
        entry = rotation_mgr.store.get_entry(eid) if rotation_mgr is not None else None
        for m in _entry_members(entry or {}):
            if _fold_name(m) in identity:
                return m
    return ""


def _device_identity_folds(store, device_id):
    """Folded singer names this device is known as tonight: every name it has
    submitted under since the night started, plus its rename alias. Empty for
    an unknown/blank device — which then sees only its own requests."""
    device_id = str(device_id or "").strip()[:64]
    if not device_id:
        return set()
    names = list(store.device_singer_names(device_id, store.get_night_started_at()))
    try:
        alias = store.get_alias(device_id)
    except Exception:
        alias = None
    if alias:
        names.append(alias)
    return {f for f in (_fold_name(n) for n in names) if f}


def _identity_matched_items(store, entries, identity, token, already_linked,
                            requester_by_entry=None):
    """My-songs items for queued rotation entries naming this singer that no
    request of theirs links to. Each carries a synthetic request view (id None,
    status approved) so the phone renders it like any queued song, plus
    ``entry_id`` for reordering, ``added_by_host`` and ``added_by`` (the
    partner who requested it). ``requester_by_entry`` ({entry_id: requester
    singer_name} for tonight's approved requests) is looked up when not given."""
    if requester_by_entry is None:
        requester_by_entry = {}
        try:
            for req in store.list_requests(status="approved"):
                if (req.get("linked_entry_id") and req.get("token") == token
                        and _belongs_to_current_night(store, req)):
                    requester_by_entry[req["linked_entry_id"]] = req.get("singer_name")
        except Exception:
            current_app.logger.exception("my-requests: requester lookup failed")
    items = []
    for entry in entries:
        eid = entry.get("id")
        if eid in already_linked:
            continue
        if (entry.get("status") or "").lower() in ("done", "left", "cancelled"):
            continue
        members = _entry_members(entry)
        if not any(_fold_name(m) in identity for m in members):
            continue
        requester = requester_by_entry.get(eid)
        items.append({
            "request": {
                "id": None,
                "singer_name": entry.get("singer") or "",
                # Rotation stores one "Title - Artist" string.
                "song_artist": "",
                "song_title": entry.get("song_artist") or "",
                "source_type": "rotation",
                "status": "approved",
                "created_at": entry.get("created_at"),
                "linked_entry_id": eid,
                "additional_singers": [
                    {"name": m} for m in members if _fold_name(m) not in identity
                ] or None,
                "supersedes_request_id": None,
            },
            "entry_id": eid,
            # No request links it → the host typed it in. A request by this
            # same singer (an older one past the phone's id window) names no one.
            "added_by_host": eid not in requester_by_entry,
            "added_by": requester if requester and _fold_name(requester) not in identity else None,
            "estimate": compute_estimate(entries, eid, current_app.kj_config),
            "previewable": _entry_previewable(entry),
            "performed": False,
        })
    return items


@sing_bp.route("/requests/<int:req_id>/cancel", methods=["POST"])
def cancel_request(req_id):
    """Singer cancels their own request (proven by the per-request edit_token).

    Pending → marked cancelled (nothing downstream). Approved → the linked
    rotation entry is set to 'Cancelled' (visible to the KJ, excluded from the
    active queue selection) and the request is marked cancelled. The KJ can
    dismiss (delete) or restore (→ Waiting) from the rotation row.
    """
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return jsonify({"error": "not_configured"}), 503

    if _singer_rate_limited(request):
        return _singer_rate_limited_response(request)

    token = _extract_token()
    if not token or not _is_token_valid(store, token):
        return jsonify({"error": "not_open"}), 403

    req = store.get_request(req_id)
    # Night-scope + event-token match (mirror status()): a prior-night or
    # foreign request must be indistinguishable from a missing one.
    if req is None or req.get("token") != token or not _belongs_to_current_night(store, req):
        return jsonify({"error": "not_found"}), 404

    data = request.get_json(silent=True) or {}
    provided = data.get("edit_token") or ""
    stored = req.get("edit_token") or ""
    # Constant-time compare; empty stored token (legacy rows) can never match.
    if not stored or not secrets.compare_digest(str(provided), str(stored)):
        return jsonify({"error": "forbidden"}), 403

    if req["status"] in ("cancelled", "rejected"):
        return jsonify({"error": f"already {req['status']}"}), 409

    # If it reached the rotation, soft-cancel the linked entry (visible to KJ).
    # A sing_request stays 'approved' even after its entry is sung, so guard
    # against cancelling a finished song: flipping a Done/Left entry to
    # 'Cancelled' would resurrect it in the queue and corrupt sung-counts.
    if req["status"] == "approved" and req.get("linked_entry_id"):
        rotation = getattr(current_app, "rotation", None)
        if rotation is not None:
            entry = rotation.store.get_entry(req["linked_entry_id"])
            entry_status = ((entry or {}).get("status") or "").lower()
            if entry_status in ("done", "left"):
                # Already performed / gone — nothing to cancel.
                return jsonify({"error": "already_sung"}), 409
            try:
                rotation.update_status(req["linked_entry_id"], "Cancelled")
            except Exception:
                current_app.logger.exception("cancel: failed to soft-cancel entry")

    store.mark_cancelled(req_id)
    return jsonify({"success": True, "request": _public_request_view(store.get_request(req_id))})


@sing_bp.route("/requests/<int:req_id>/change", methods=["POST"])
def change_request(req_id):
    """Singer changes the SONG of their own request (edit_token-gated).

    Pending original → updated in place (stays pending). Approved original →
    a new pending request is created carrying supersedes_request_id so the KJ
    can approve the swap (see approve_sing_request_route)."""
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return jsonify({"error": "not_configured"}), 503
    if _singer_rate_limited(request):
        return _singer_rate_limited_response(request)
    token = _extract_token()
    if not token or not _is_token_valid(store, token):
        return jsonify({"error": "not_open"}), 403
    req = store.get_request(req_id)
    if req is None or req.get("token") != token or not _belongs_to_current_night(store, req):
        return jsonify({"error": "not_found"}), 404
    data = request.get_json(silent=True) or {}
    stored = req.get("edit_token") or ""
    if not stored or not secrets.compare_digest(str(data.get("edit_token") or ""), str(stored)):
        return jsonify({"error": "forbidden"}), 403
    if req["status"] not in ("pending", "approved"):
        return jsonify({"error": f"cannot change a {req['status']} request"}), 409
    # Only real song requests can be changed — never a meta-request (reorder).
    if req["source_type"] == "reorder":
        return jsonify({"error": "not a song request"}), 400
    # A sing_request stays 'approved' even after its entry is sung. Refuse to
    # change a finished/gone song (mirrors the cancel-after-sung guard): the
    # supersede takeover would delete the Done entry and corrupt sung-counts.
    if req["status"] == "approved" and req.get("linked_entry_id"):
        rotation = getattr(current_app, "rotation", None)
        if rotation is not None:
            entry = rotation.store.get_entry(req["linked_entry_id"])
            if entry and (entry.get("status") or "").lower() in ("done", "left"):
                return jsonify({"error": "already_sung"}), 409

    # Validate the new song's source (subset of submit()'s rules).
    source_type = (data.get("source_type") or "").strip()
    source_ref = data.get("source_ref") or None
    source_meta = data.get("source_meta") or None
    song_artist = (data.get("song_artist") or "").strip()
    song_title = (data.get("song_title") or "").strip()
    if source_type not in _ALLOWED_SOURCES:
        return jsonify({"error": f"source_type must be one of {sorted(_ALLOWED_SOURCES)}"}), 400
    if store.is_simple_mode() and source_type not in _SIMPLE_MODE_SOURCES:
        return jsonify({"error": "simple_mode_disabled_source"}), 400
    if source_type in {"local", "divebar", "kn", "youtube"} and not source_ref:
        return jsonify({"error": "source_ref is required for this source_type"}), 400
    if source_type == "make":
        # A make-it is a whole flow (email code, audio choice) that starts a
        # real gen job — swap by cancelling and making a new one instead.
        return jsonify({"error": "make_not_changeable"}), 400
    if source_type == "kj_pick":
        err = _validate_kj_pick_payload(data)
        if err:
            return jsonify({"error": err}), 400
        source_meta = _trim_kj_pick_versions(source_meta, current_app.kj_config or {})

    if req["status"] == "pending":
        # update_request keeps existing values when a field is None, which would
        # preserve a stale source_ref when changing TO a null-ref source (e.g.
        # kj_pick). Set song fields via update_request, then overwrite the
        # source_* fields verbatim (incl. None) via update_request_source.
        store.update_request(req_id, song_artist=song_artist, song_title=song_title)
        updated = store.update_request_source(req_id, source_type, source_ref, source_meta)
        # Still pending with auto-approve on means the last attempt failed (or
        # it predates auto-approve) — the new song gets a fresh try rather than
        # sitting in the KJ's panel.
        auto_approved = False
        if store.is_auto_approve():
            auto_approved = _auto_approve_song(store, updated)
            updated = store.get_request(req_id)
        # edit_token echoed back (owner already holds it) so the device keeps
        # the same self-service capability after the change.
        return jsonify({"success": True, "auto_approved": auto_approved, "request": {
            **_public_request_view(updated), "edit_token": updated.get("edit_token")}})

    # Approved → create a superseding pending request the KJ approves (or that
    # auto-approve applies right away). Return its fresh edit_token so the
    # device can manage the new request too.
    new_req = store.create_request(
        singer_name=req["singer_name"], phone=req.get("phone") or "",
        song_artist=song_artist, song_title=song_title,
        source_type=source_type, source_ref=source_ref, source_meta=source_meta,
        token=req["token"], additional_singers=req.get("additional_singers"),
        supersedes_request_id=req_id,
        user_agent=request.headers.get("User-Agent", "")[:500],
        device_id=req.get("device_id"),
    )
    edit_token = new_req.get("edit_token")

    # Auto-approve applies the swap immediately, same as a fresh submit: the new
    # song takes over the original's slot. Without this, every song change sat
    # in the KJ's Requests panel waiting for a manual approve even with
    # auto-approve on.
    auto_approved = False
    if store.is_auto_approve():
        auto_approved = _auto_approve_song(store, new_req)
        new_req = store.get_request(new_req["id"])

    return jsonify({"success": True, "auto_approved": auto_approved, "request": {
        **_public_request_view(new_req), "edit_token": edit_token}})


@sing_bp.route("/requests/<int:req_id>/singers", methods=["POST"])
def edit_request_singers(req_id):
    """Singer adds/removes duet partners on their own request (edit_token-gated).

    Body: ``{edit_token, additional_singers: [{name, phone?}, ...]}`` — the
    full new partner list (``[]`` = solo). Pending → stored on the request.
    Approved → also rewrites the queued rotation entry's singers in place, so
    the song keeps its slot (no KJ approval: who sings it is the singer's call,
    and the KJ sees the change on the rotation row and can undo it)."""
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return jsonify({"error": "not_configured"}), 503
    if _singer_rate_limited(request):
        return _singer_rate_limited_response(request)
    token = _extract_token()
    if not token or not _is_token_valid(store, token):
        return jsonify({"error": "not_open"}), 403
    req = store.get_request(req_id)
    if req is None or req.get("token") != token or not _belongs_to_current_night(store, req):
        return jsonify({"error": "not_found"}), 404
    data = request.get_json(silent=True) or {}
    stored = req.get("edit_token") or ""
    if not stored or not secrets.compare_digest(str(data.get("edit_token") or ""), str(stored)):
        return jsonify({"error": "forbidden"}), 403
    if req["status"] not in ("pending", "approved"):
        return jsonify({"error": f"cannot change a {req['status']} request"}), 409
    if req["source_type"] == "reorder":
        return jsonify({"error": "not a song request"}), 400
    if "additional_singers" not in data:
        return jsonify({"error": "additional_singers is required"}), 400
    partners, err = _validate_additional_singers(data.get("additional_singers"))
    if err:
        return jsonify({"error": err}), 400
    partners = partners or []

    entry = None
    rotation = getattr(current_app, "rotation", None)
    if req["status"] == "approved" and req.get("linked_entry_id") and rotation is not None:
        entry = rotation.store.get_entry(req["linked_entry_id"])
        # Same guards as cancel/change: a performed song is history, and
        # rewriting who sang it would corrupt tonight's sung-counts.
        if entry and (entry.get("status") or "").lower() in ("done", "left"):
            return jsonify({"error": "already_sung"}), 409

    # The entry's own primary wins over the request's: the KJ may have
    # renamed the singer since the request went in.
    members = _entry_members(entry) if entry else []
    primary = members[0] if members else req["singer_name"]
    partners = _canonicalize_partners(current_app._get_current_object(), partners, primary)
    # Drop the singer themselves and repeats — a duet with yourself is a typo.
    seen = {_fold_name(primary)}
    deduped = []
    for p in partners:
        key = _fold_name(p["name"])
        if key and key not in seen:
            seen.add(key)
            deduped.append(p)

    # Rotation first: if that fails, the request still matches what the KJ sees.
    if entry is not None:
        try:
            rotation.update_entry(entry["id"], singers=[primary] + [p["name"] for p in deduped])
        except Exception:
            current_app.logger.exception("edit-singers: rotation entry update failed")
            return jsonify({"error": "update_failed"}), 500
    updated = store.update_request(req_id, additional_singers=deduped)
    return jsonify({"success": True, "request": _public_request_view(updated)})


@sing_bp.route("/requests/reorder", methods=["POST"])
def reorder_requests():
    """Singer reorders their OWN approved songs. Creates a pending 'reorder'
    request (KJ approves → move_entry). Every item must be owned (edit_token)."""
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return jsonify({"error": "not_configured"}), 503
    if _singer_rate_limited(request):
        return _singer_rate_limited_response(request)
    token = _extract_token()
    if not token or not _is_token_valid(store, token):
        return jsonify({"error": "not_open"}), 403
    data = request.get_json(silent=True) or {}
    items = data.get("items")
    if not isinstance(items, list) or len(items) < 2:
        return jsonify({"error": "at least two items required"}), 400

    # Items are either an owned request ({id, edit_token}) or a queued entry
    # the singer is named on but never submitted from this device ({entry_id}
    # — KJ-added, or requested by a duet partner). The latter are proven by the
    # device's server-side identity (names it submitted under tonight), and a
    # reorder only shuffles songs within the singer's own slots anyway.
    device_id = str(data.get("device_id") or "").strip()[:64]
    identity = _device_identity_folds(store, device_id)
    rotation_mgr = getattr(current_app, "rotation", None)
    ordered_entry_ids = []
    first_req = None
    seen_ids = set()
    seen_entries = set()
    for it in items:
        if not isinstance(it, dict):
            return jsonify({"error": "each item must be an object"}), 400
        if it.get("id") is None and it.get("entry_id") is not None:
            try:
                eid = int(it.get("entry_id"))
            except (TypeError, ValueError):
                return jsonify({"error": "each item needs an integer id"}), 400
            if eid in seen_entries:
                return jsonify({"error": "duplicate id"}), 400
            seen_entries.add(eid)
            entry = rotation_mgr.store.get_entry(eid) if rotation_mgr is not None else None
            if entry is None:
                return jsonify({"error": "not_found"}), 404
            if not any(_fold_name(m) in identity for m in _entry_members(entry)):
                return jsonify({"error": "forbidden"}), 403
            if (entry.get("status") or "").lower() in ("done", "left", "cancelled"):
                return jsonify({"error": "each item must be an approved queued song"}), 409
            ordered_entry_ids.append(eid)
            continue
        try:
            rid = int(it.get("id"))
        except (TypeError, ValueError):
            return jsonify({"error": "each item needs an integer id"}), 400
        if rid in seen_ids:
            return jsonify({"error": "duplicate id"}), 400
        seen_ids.add(rid)
        req = store.get_request(rid)
        if req is None or req.get("token") != token or not _belongs_to_current_night(store, req):
            return jsonify({"error": "not_found"}), 404
        stored = req.get("edit_token") or ""
        if not stored or not secrets.compare_digest(str(it.get("edit_token") or ""), str(stored)):
            return jsonify({"error": "forbidden"}), 403
        if req["status"] != "approved" or not req.get("linked_entry_id"):
            return jsonify({"error": "each item must be an approved queued song"}), 409
        if req["linked_entry_id"] in seen_entries:
            return jsonify({"error": "duplicate id"}), 400
        seen_entries.add(req["linked_entry_id"])
        ordered_entry_ids.append(req["linked_entry_id"])
        if first_req is None:
            first_req = req

    rr = store.create_request(
        singer_name=first_req["singer_name"] if first_req else _identity_display_name(
            rotation_mgr, ordered_entry_ids, identity), phone="",
        source_type="reorder", source_ref=None,
        source_meta={"ordered_entry_ids": ordered_entry_ids},
        token=token,
        device_id=(first_req.get("device_id") if first_req else None) or device_id or None,
    )

    # Auto-approve applies the singer's reorder immediately — it only shuffles
    # their OWN entries within slots they already hold, so there's nothing for
    # the KJ to vet. Any failure keeps the reorder pending for manual review.
    auto_approved = False
    from routes import AUTO_APPROVE_STALE_S
    if store.is_auto_approve() and store.claim_approval(rr["id"], AUTO_APPROVE_STALE_S):
        try:
            from routes import apply_reorder_request

            apply_reorder_request(current_app._get_current_object(), rr)
            store.mark_approved(rr["id"], linked_entry_id=None)
            store.set_auto_status(rr["id"], None)
            auto_approved = True
        except Exception as exc:
            current_app.logger.exception("Auto-approve reorder failed; keeping pending")
            store.set_auto_status(rr["id"], "failed", _auto_approve_failure_reason(rr, exc))
        rr = store.get_request(rr["id"])

    return jsonify({
        "success": True,
        "request": _public_request_view(rr),
        "auto_approved": auto_approved,
    })


_MAX_SINGER_NAME_LEN = 100


@sing_bp.route("/update-phone", methods=["POST"])
def update_phone():
    """Singer adds/changes their contact number after submitting.

    The "you're up" SMS resolves the phone from the singer's own request rows
    (newest non-empty wins — see routes._resolve_sms_target), so writing the
    new number onto every request this device proves ownership of (via each
    request's edit_token) makes texting work retroactively for songs already
    in the queue. Future submissions carry the number via the client's stored
    state; the push subscription re-syncs client-side after this call.

    Body: ``{phone, device_id, items: [{id, edit_token}, ...]}``.
    """
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return jsonify({"error": "not_configured"}), 503

    if _singer_rate_limited(request):
        return _singer_rate_limited_response(request)

    token = _extract_token()
    if not token or not _is_token_valid(store, token):
        return jsonify({"error": "not_open"}), 403

    data = request.get_json(silent=True) or {}
    phone = (data.get("phone") or "").strip()
    if not phone or not _PHONE_RE.match(phone):
        return jsonify({"error": "phone format invalid"}), 400
    items = data.get("items") or []
    if not isinstance(items, list):
        return jsonify({"error": "items must be a list"}), 400

    updated = 0
    for item in items[:_MY_REQUESTS_MAX_IDS]:
        if not isinstance(item, dict):
            continue
        req = store.get_request(item.get("id"))
        if req is None or req.get("token") != token:
            continue
        if not _belongs_to_current_night(store, req):
            continue
        supplied = (item.get("edit_token") or "").strip()
        if not supplied or supplied != (req.get("edit_token") or ""):
            continue
        store.set_request_phone(req["id"], phone)
        updated += 1

    return jsonify({"success": True, "updated": updated})


@sing_bp.route("/photo-consent", methods=["POST"])
def photo_consent():
    """Singer changes their social-media photo/video consent after submitting.

    Ownership is proven the same way as /update-phone (each item's
    edit_token); the choice is recorded for the singer name on every verified
    tonight request. A device with no requests yet gets ``updated: 0`` — its
    choice is sent with its first /submit instead.

    Body: ``{consent: "yes"|"no", items: [{id, edit_token}, ...]}``.
    """
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return jsonify({"error": "not_configured"}), 503

    if _singer_rate_limited(request):
        return _singer_rate_limited_response(request)

    token = _extract_token()
    if not token or not _is_token_valid(store, token):
        return jsonify({"error": "not_open"}), 403

    data = request.get_json(silent=True) or {}
    consent = data.get("consent")
    if consent not in ("yes", "no"):
        return jsonify({"error": "consent must be 'yes' or 'no'"}), 400
    instagram = None
    if "instagram" in data:
        try:
            instagram = _normalize_instagram(data.get("instagram"))
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
    items = data.get("items") or []
    if not isinstance(items, list):
        return jsonify({"error": "items must be a list"}), 400

    names = []
    for item in items[:_MY_REQUESTS_MAX_IDS]:
        if not isinstance(item, dict):
            continue
        req = store.get_request(item.get("id"))
        if req is None or req.get("token") != token:
            continue
        if not _belongs_to_current_night(store, req):
            continue
        stored = req.get("edit_token") or ""
        if not stored or not secrets.compare_digest(str(item.get("edit_token") or ""), str(stored)):
            continue
        key = store.photo_consent_key(req.get("singer_name"))
        if key and key not in {store.photo_consent_key(n) for n in names}:
            names.append(req["singer_name"])

    for name in names:
        if "instagram" in data and consent == "yes":
            store.set_photo_consent(name, consent, source="singer", instagram=instagram)
        else:
            store.set_photo_consent(name, consent, source="singer")
    return jsonify({"success": True, "updated": len(names)})


@sing_bp.route("/song-consent", methods=["POST"])
def song_consent():
    """Singer sets/clears media consent for ONE of their songs tonight
    ("don't post this one") without touching their night-wide choice.

    Ownership is proven with the request's edit_token, like /photo-consent.
    Body: ``{consent: "yes"|"no"|null, item: {id, edit_token}}``.
    The singer reaches this from the 📷 panel under a song card, which also
    shows their night-wide answer (POST /photo-consent) and links to it.
    """
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return jsonify({"error": "not_configured"}), 503
    if _singer_rate_limited(request):
        return _singer_rate_limited_response(request)
    token = _extract_token()
    if not token or not _is_token_valid(store, token):
        return jsonify({"error": "not_open"}), 403
    data = request.get_json(silent=True) or {}
    consent = data.get("consent")
    if consent not in ("yes", "no", None):
        return jsonify({"error": "consent must be 'yes', 'no' or null"}), 400
    item = data.get("item")
    if not isinstance(item, dict):
        return jsonify({"error": "item is required"}), 400
    req = store.get_request(item.get("id"))
    stored = (req or {}).get("edit_token") or ""
    if (req is None or req.get("token") != token or not stored
            or not _belongs_to_current_night(store, req)
            or not secrets.compare_digest(str(item.get("edit_token") or ""), str(stored))):
        return jsonify({"error": "not_found"}), 404
    updated = store.set_request_media_consent(req["id"], consent)
    return jsonify({"success": True, "request": _public_request_view(updated)})


@sing_bp.route("/rename", methods=["POST"])
def rename_me():
    """Singer renames THEMSELVES from the portal, persistently.

    Unlike the landing "switch" (which forgets the device identity and starts
    fresh), this keeps the device's ownership of its songs: it rewrites the
    singer's name on the rotation entries + requests it proves ownership of (via
    each request's edit_token), and records a device alias so EVERY future
    submission from this device resolves to the new name too. That's what makes
    the rename stick — the singer stops re-appearing under their old typed name.

    Body: ``{new_name, device_id, items: [{id, edit_token}, ...]}``. ``items``
    is the device's own request list (id + per-request secret) from localStorage;
    an empty list is valid (a singer with no live songs still sets their alias
    for future submissions).
    """
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return jsonify({"error": "not_configured"}), 503

    if _singer_rate_limited(request):
        return _singer_rate_limited_response(request)

    token = _extract_token()
    if not token or not _is_token_valid(store, token):
        return jsonify({"error": "not_open"}), 403

    data = request.get_json(silent=True) or {}
    new_name = (data.get("new_name") or "").strip()
    if not new_name:
        return jsonify({"error": "new_name is required"}), 400
    if len(new_name) > _MAX_SINGER_NAME_LEN:
        return jsonify({"error": "new_name too long"}), 400
    device_id = (data.get("device_id") or "").strip()[:64]
    # A persistent rename is meaningless without the device id — the alias is
    # what makes it stick to future submissions. The singer UI always sends one;
    # reject the request rather than silently doing a one-off (non-sticky) rename.
    if not device_id:
        return jsonify({"error": "device_id is required"}), 400

    items = data.get("items") or []
    if not isinstance(items, list):
        return jsonify({"error": "items must be a list"}), 400

    rotation = getattr(current_app, "rotation", None)
    # Group the entries we're allowed to rewrite by their current name so a
    # duet name is replaced precisely (rename_singer_in_entries is case-
    # insensitive on the old name). Only edit_token-verified, tonight, own-token
    # requests count — a device can never rename someone else's entries.
    entry_ids_by_old = {}
    verified_request_ids = []
    verified_old_names = set()
    for it in items:
        if not isinstance(it, dict):
            continue
        try:
            rid = int(it.get("id"))
        except (TypeError, ValueError):
            continue
        req = store.get_request(rid)
        if req is None or req.get("token") != token or not _belongs_to_current_night(store, req):
            continue
        stored = req.get("edit_token") or ""
        provided = it.get("edit_token") or ""
        if not stored or not secrets.compare_digest(str(provided), str(stored)):
            continue
        verified_request_ids.append(rid)
        old = (req.get("singer_name") or "").strip()
        if old and old.lower() != new_name.lower():
            verified_old_names.add(old)
            if req.get("status") == "approved" and req.get("linked_entry_id"):
                entry_ids_by_old.setdefault(old, []).append(req["linked_entry_id"])

    # Rewrite the rotation entries. Two modes, decided per old-name:
    #
    #  • Established identity (a KJ merged/renamed this singer into ``old``):
    #    the singer is deliberately asserted to be ONE person, so a rename must
    #    carry the WHOLE name-group across the rotation — not just the songs this
    #    one device owns — else she re-splits under the stale name (the reported
    #    "Jasmine" / "Jasmine!" bug). We also migrate every device aliased to
    #    ``old`` and rewrite tonight's requests so no session reverts later.
    #  • Otherwise (a plain typed name, no merge): stay scoped to edit_token-owned
    #    entries so two coincidental same-name walk-ins never rename each other.
    night_started = None
    try:
        night_started = store.get_night_started_at()
    except Exception:
        current_app.logger.exception("self-rename: night lookup failed")

    for old in verified_old_names:
        try:
            # Escalate to a whole-group rename ONLY for a KJ-established identity
            # AND only when we have a night marker to scope the request rewrite —
            # without one, persist_rename would touch every historical request
            # under this name, so we fail closed to the safe edit_token-scoped
            # path rather than risk clobbering prior nights.
            if store.is_canonical_identity(old) and night_started:
                if rotation is not None:
                    rotation.rename_singer(old, new_name)
                store.persist_rename(old, new_name, night_started=night_started)
                store.remap_aliases(old, new_name)
            elif rotation is not None and old in entry_ids_by_old:
                rotation.rename_singer_in_entries(
                    old, new_name, entry_ids_by_old[old]
                )
        except Exception:
            current_app.logger.exception("self-rename: entry rewrite failed")

    # The singer's photo-consent choice follows them to the new name.
    for old in verified_old_names:
        try:
            store.carry_photo_consent(old, new_name)
        except Exception:
            current_app.logger.exception("self-rename: photo consent carry failed")

    # Rewrite the verified requests' stored name (keeps provenance + the done
    # screen consistent, and means a pending request is approved under the new
    # name).
    for rid in verified_request_ids:
        try:
            store.update_request(rid, singer_name=new_name)
        except Exception:
            current_app.logger.exception("self-rename: request rewrite failed")

    # Alias the device so future submissions resolve to the new name even before
    # the singer's localStorage catches up. The singer's own choice always wins
    # over any earlier KJ-set alias for this device. Best-effort — the entry and
    # request rewrites above already succeeded, so an alias-write failure must
    # not turn the whole rename into a 500.
    try:
        store.set_alias(device_id, new_name)
    except Exception:
        current_app.logger.exception("self-rename: alias write failed")

    return jsonify({"success": True, "new_name": new_name})


@sing_bp.route("/forget", methods=["POST"])
@require_token
def forget_me():
    """Drop this device's canonical-name alias.

    Called when a device declares a NEW identity via the landing "switch" link —
    a different person on the same phone must not inherit the previous singer's
    KJ-corrected name. Best-effort; always 204 so the client never blocks on it.
    """
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return ("", 204)
    data = request.get_json(silent=True) or {}
    device_id = (data.get("device_id") or "").strip()[:64]
    if device_id:
        try:
            store.clear_alias(device_id)
        except Exception:
            current_app.logger.exception("forget_me: clear_alias failed")
    return ("", 204)


def _phone_digits(phone):
    """Last 10 digits of a phone number, or '' when there are fewer than 7."""
    digits = re.sub(r"\D", "", str(phone or ""))
    return digits[-10:] if len(digits) >= 7 else ""


@sing_bp.route("/identity/claim", methods=["POST"])
def claim_identity():
    """A phone that has just been given a name joins that singer's night.

    Live 2026-11-05 a singer in Safari private tabs (fresh storage per tab) got a
    new device id with each tab, so My songs showed nothing until she submitted
    again. Called whenever the phone saves a name (and once per load):

    - The name matches (exact fold) a singer in tonight's rotation or requests
      → the device is aliased to that singer's spelling, so My songs lists their
      queued songs (reorder only). That is the trust a phone already gets by
      submitting one song under the name.
    - The phone number ALSO matches one on that singer's request tonight → the
      requests' edit tokens come back too, restoring Cancel / Change.

    Body ``{device_id, name, phone?, strict?}``. Never errors on "no match"; returns
    ``{matched: false}``.
    """
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return jsonify({"error": "not_configured"}), 503
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "body must be a JSON object"}), 400
    # Own bucket, not the singer-mutation budget: the phone calls this on every
    # load and name save, so sharing the budget locked singers out of submitting
    # (2026-12-03). Still per device + IP to keep phone-number guessing bounded.
    if _resolve_rate_limited(str(data.get("device_id") or "").strip()[:64], "claim",
                             per_device=_CLAIM_RATE_PER_DEVICE, per_ip=_CLAIM_RATE_PER_IP):
        return jsonify({"error": "rate_limited"}), 429
    token = _extract_token()
    if not token or not _is_token_valid(store, token):
        return jsonify({"error": "not_open"}), 403

    name = str(data.get("name") or "").strip()
    device_id = str(data.get("device_id") or "").strip()[:64]
    if not name or not device_id or len(name) > _MAX_SINGER_NAME_LEN:
        return jsonify({"error": "name and device_id are required"}), 400
    folded = _fold_name(name)
    if not folded:
        return jsonify({"matched": False})

    # Tonight's requests under this name (the primary singer; tips excluded).
    mine = []
    try:
        for req in store.list_requests(token=token):
            if (req.get("source_type") != "tip"
                    and _belongs_to_current_night(store, req)
                    and _fold_name(req.get("singer_name")) == folded):
                mine.append(req)
    except Exception:
        current_app.logger.exception("identity claim: request lookup failed")

    # The KJ's spelling wins: a rotation member whose name folds the same.
    canonical = None
    songs = 0   # their songs still to sing tonight (the phone opens My songs when > 0)
    rotation_mgr = getattr(current_app, "rotation", None)
    entries = []
    if rotation_mgr is not None:
        try:
            entries, _active, _np = _build_now_playing(rotation_mgr)
        except Exception:
            entries = []
    for entry in entries:
        hit = next((m for m in _entry_members(entry) if _fold_name(m) == folded), None)
        if not hit:
            continue
        canonical = canonical or hit
        if (entry.get("status") or "").lower() not in ("done", "left", "cancelled"):
            songs += 1
    songs += sum(1 for r in mine if (r.get("status") or "") == "pending"
                 and r.get("source_type") != "reorder")
    if canonical is None and mine:
        canonical = (mine[0].get("singer_name") or "").strip()
    if not canonical:
        return jsonify({"matched": False})

    typed_phone = _phone_digits(data.get("phone"))
    phone_ok = bool(typed_phone) and any(_phone_digits(r.get("phone")) == typed_phone for r in mine)
    # ``strict`` (the automatic claim on page load) needs the phone to match: a
    # name saved on the phone last week must not join tonight's same-name singer.
    if data.get("strict") and not phone_ok:
        return jsonify({"matched": False})

    try:
        if (store.get_alias(device_id) or "") != canonical:
            store.set_alias(device_id, canonical)
    except Exception:
        current_app.logger.exception("identity claim: alias write failed")
        return jsonify({"matched": False})

    items = []
    if phone_ok:
        items = [{"id": r["id"], "edit_token": r.get("edit_token") or ""}
                 for r in mine
                 if r.get("source_type") != "reorder"
                 and r.get("edit_token") and (r.get("status") or "") not in ("cancelled", "rejected")]
    return jsonify({"matched": True, "name": canonical, "items": items, "songs": songs})


def _own_request_items(store, token, name):
    """{id, edit_token} for tonight's live requests under ``name`` (tips excluded)."""
    folded = _fold_name(name)
    items = []
    if not folded:
        return items
    for req in store.list_requests(token=token):
        if (req.get("source_type") not in _NOT_A_SONG_SOURCES
                and _belongs_to_current_night(store, req)
                and _fold_name(req.get("singer_name")) == folded
                and req.get("edit_token")
                and (req.get("status") or "") not in ("cancelled", "rejected")):
            items.append({"id": req["id"], "edit_token": req["edit_token"]})
    return items


@sing_bp.route("/link-code", methods=["GET"])
def link_code():
    """This phone's code for the host to link it to a singer ("Link a phone" in
    the KJ UI), and — once the host has — who it is now, with that singer's
    requests' edit tokens so Cancel/Change work from this phone too.

    ``{code, linked: null | {name, items: [{id, edit_token}]}}``.
    """
    store = getattr(current_app, "sing_store", None)
    if store is None:
        return jsonify({"error": "not_configured"}), 503
    token = _extract_token()
    if not token or not _is_token_valid(store, token):
        return jsonify({"error": "not_open"}), 403
    device_id = str(request.args.get("device_id") or "").strip()[:64]
    if not device_id:
        return jsonify({"error": "device_id is required"}), 400
    try:
        code = store.link_code_for(device_id)
        alias = store.get_alias_row(device_id)
    except Exception:
        current_app.logger.exception("link-code failed")
        return jsonify({"error": "unavailable"}), 503
    linked = None
    # Only a link the host made tonight: aliases outlive the night, and a phone
    # linked to last week's "Mike" must not get tonight's Mike's edit tokens.
    night = store.get_night_started_at() or ""
    if alias and alias[1] == "kj" and night and (alias[2] or "") >= night:
        try:
            items = _own_request_items(store, token, alias[0])
        except Exception:
            items = []
        linked = {"name": alias[0], "items": items}
    return jsonify({"code": code, "linked": linked})


# --- Response shaping ----------------------------------------------------

def _build_now_playing(rotation):
    """Return (entries, active, now_playing_dict) for the /sing/now response body.

    `entries` is the full rotation list (useful to the caller for estimate
    computation). `active` is entries filtered to non-done/non-left (useful
    for `queued_count` and any further filtering). `now_playing_dict` has
    the three keys `now_singing`, `up_next`, `queued_count` matching the
    /sing/now response shape and ready to embed as a sub-object of any
    response.
    """
    entries = rotation.get_rotation()
    active = [
        e for e in entries
        # 'cancelled' stays visible to the KJ but must not appear in the
        # singer-facing now/next/queue counts.
        if (e.get("status") or "").lower() not in ("done", "left", "cancelled")
    ]
    now = next(
        (e for e in active if (e.get("status") or "").lower() == "now singing"),
        None,
    )
    nxt = next((e for e in active if e is not now), None)
    return entries, active, {
        "now_singing": _now_view(now),
        "up_next": _now_view(nxt),
        "queued_count": len(active),
    }


def _now_view(entry):
    """Minimal singer/song view for now_playing payloads."""
    if not entry:
        return None
    singer = entry.get("singer") or ""
    return {
        "first_name": singer.split()[0] if singer else "",
        "display_name": _display_names(singer),
        "song_artist": entry.get("song_artist") or "",
    }


def _make_limit_reached(store, cfg, device_id, exclude_request_id=None):
    limit = int((cfg or {}).get("sing_make_max_per_device", _MAKE_MAX_PER_DEVICE_DEFAULT))
    if limit <= 0 or not device_id:
        return False
    return store.count_make_requests_for_device(
        device_id, exclude_request_id=exclude_request_id) >= limit


def _make_enabled(store):
    """Make-it is offered only when the KJ allows it AND gen's singer flow is set up."""
    import sing_make
    return store.is_accepting_make_requests() and sing_make.make_flow_ready(
        current_app._get_current_object())


# Rotation gen_status → the singer-facing make phase:
#   making       gen is working unattended (audio, separation, transcription)
#   review       lyrics sync review needed — the singer can do it (review link)
#                or the host will
#   review_self  review in progress, opened by the singer (or unknown)
#   review_host  review in progress, the host opened it first
#   rendering    review done — rendering / syncing the video (~10 min)
#   needs_host   the host has to step in (audio pick / trim, or the job failed)
# None = nothing to add (ready / not a job).
_MAKE_PHASE_BY_GEN_STATUS = {
    "processing": "making",
    "rendering": "rendering",
    "syncing": "rendering",
    "awaiting_review": "review",
    "in_review": "review_self",
    "host_review": "review_host",
    "needs_input": "needs_host",
    "failed": "needs_host",
}


def _make_quick_state(req, entry, rotation_mgr):
    """Singer-facing state of a make request's quick (draft) version:

    ``ready``     on the box, not chosen — offer Preview / Sing it now
    ``chosen``    the singer (or KJ) is singing the draft; the full version may
                  still replace it before they're up
    ``upgraded``  the full version replaced the draft
    None          nothing to show (no draft, feature off, entry gone)."""
    if entry is None or rotation_mgr is None:
        return None
    if not (current_app.kj_config or {}).get("make_quick_version_enabled", True):
        return None
    job_id = entry.get("gen_job_id") or req.get("gen_job_id")
    try:
        rec = rotation_mgr.store.get_quick_version(job_id)
    except Exception:
        return None
    if not rec:
        return None
    status = rec.get("status")
    linked = entry.get("file_path")
    draft = rec.get("file_path")
    if status not in ("ready", "chosen", "upgraded") or not draft:
        return None
    # Judge by what's actually linked, not the stored status: the KJ may have
    # linked the draft by hand, or unlinked it again.
    if linked and linked == draft:
        return "chosen"
    if not linked:
        return "ready"
    return "upgraded" if status in ("chosen", "upgraded") else None


def _make_progress(req, entry):
    """Singer-facing phase of a make request's video, or None once ready."""
    if entry is not None:
        if entry.get("file_path"):
            return None
        phase = _MAKE_PHASE_BY_GEN_STATUS.get(entry.get("gen_status") or "")
        if phase:
            return phase
        # Approved but the job never started (the KJ has to start it from the
        # rotation row).
        return "needs_host"
    if req.get("status") == "pending" and req.get("gen_job_id"):
        return "making"
    return None


def _public_request_view(req):
    """Hide internal/PII fields from singer-facing responses."""
    view = {
        "id": req["id"],
        "singer_name": req["singer_name"],
        "song_artist": req["song_artist"],
        "song_title": req["song_title"],
        "source_type": req["source_type"],
        "status": req["status"],
        "created_at": req["created_at"],
        "linked_entry_id": req.get("linked_entry_id"),
        "additional_singers": req.get("additional_singers"),
        # A pending "change" names the request it will replace so the singer's
        # list can say "replaces X" instead of showing two unrelated songs.
        "supersedes_request_id": req.get("supersedes_request_id"),
        # The singer's own per-song media-consent override ('yes'|'no'|None).
        "media_consent": req.get("media_consent"),
    }
    # Tip claims: surface the claimed amount/method so the Tip tab can show
    # "$25 via Venmo — waiting for KJ" without exposing raw source_meta.
    if req.get("source_type") == "tip":
        meta_raw = req.get("source_meta")
        try:
            meta = meta_raw if isinstance(meta_raw, dict) else json.loads(meta_raw or "{}")
        except (TypeError, ValueError):
            meta = {}
        view["tip_amount"] = meta.get("amount")
        view["tip_method"] = meta.get("method")
    return view


def _public_queue_view(entries):
    """First-name-only view of the rotation for the expandable 'show upcoming' list."""
    out = []
    for entry in entries:
        if entry.get("status", "").lower() in {"done", "left", "cancelled"}:
            continue
        singer = entry.get("singer") or ""
        first_name = singer.split()[0] if singer else ""
        out.append(
            {
                "first_name": first_name,
                "song_artist": entry.get("song_artist", ""),
                "status": entry.get("status", ""),
            }
        )
    return out
