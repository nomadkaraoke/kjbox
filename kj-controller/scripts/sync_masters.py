"""
GCS master-catalog rsync + reconcile + /rescan poke.

Keeps the local NOMAD-720p mirror in sync with its GCS source: an additive
`gcloud storage rsync` copies new/changed masters, then a *guarded* reconcile step
removes local masters that no longer exist in GCS, so upstream deletes/renames
propagate to the box (the latest published cut wins). Authed by a read-only
service-account key. On any change (copy or delete), poke local /rescan so the index
updates immediately. Designed for a 5-minute systemd timer; failures are reported,
never raised, so flaky network can't wedge the timer.

SAFETY: the reconcile NEVER deletes on an empty or failed source listing (a transient
auth/network/path failure must not wipe the mirror) and never deletes more than
`master_sync_max_deletes` files in one run (a partial listing would look like a mass
deletion — refuse and stay additive). `master_sync_delete_removed` (default True) is a
kill switch; `master_sync_delete_dry_run` logs the delete set without acting.
"""

import fcntl
import json
import os
import subprocess
import sys
import unicodedata

import requests

# Allow running module (systemd) script.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import load_config  # noqa: E402

LOCK_PATH = "/tmp/nomad-master-sync.lock"


def _dest(config):
    dest = config.get("master_sync_dest") or ""
    if dest:
        return dest
    return os.path.join(config.get("download_folder", ""), "NOMAD-720p")


def _snapshot(dest):
    """Map of filename -> size for files directly in dest. Filesystem-based
    change detection, independent of gcloud's rsync output format."""
    snap = {}
    try:
        for entry in os.scandir(dest):
            if entry.is_file():
                try:
                    snap[entry.name] = entry.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return snap


def _reconcile_deletions(config, src, dest, env, gcloud_bin):
    """Remove local masters that no longer exist in the GCS source, so upstream
    deletes/renames propagate to the box. Returns the number of files deleted.

    HARD SAFETY — a transient failure must never wipe the mirror:
      * never deletes if the source listing FAILS (gcloud ls returncode != 0),
      * never deletes on an EMPTY source listing,
      * never deletes more than ``master_sync_max_deletes`` in one run (a partial
        listing would look like a mass deletion — refuse and stay additive),
      * ``master_sync_delete_removed`` (default True) is a kill switch,
      * ``master_sync_delete_dry_run`` logs the would-delete set without acting.

    `gcloud storage ls` returns a complete listing or a non-zero exit, so a successful
    non-empty listing is authoritative — a file present locally but absent from it was
    genuinely removed upstream.
    """
    if not config.get("master_sync_delete_removed", True):
        return 0
    # Flat listing via the `**` wildcard — gcloud's documented form for scripting.
    # It emits one object URL per line with NO per-directory header lines. `--recursive`
    # instead prints `gs://.../prefix/:` header lines (and a header for any pseudo-dir
    # like the truncated "… /" artifacts), whose basename is ":" — that would pollute the
    # source set and, in a header-only listing, defeat the empty-listing guard below.
    listing_target = src.rstrip("/") + "/**"
    try:
        proc = subprocess.run(
            [gcloud_bin, "storage", "ls", listing_target],
            env=env, capture_output=True, text=True, timeout=600,
        )
    except Exception:  # noqa: BLE001
        return 0
    if proc.returncode != 0:
        return 0
    source_names = set()
    for line in proc.stdout.splitlines():
        line = line.strip()
        # Skip blanks and any prefix/"directory" header lines (defensive: `--recursive`
        # headers end in ":", pseudo-dirs end in "/") so they can never enter the set.
        if not line or line.endswith("/") or line.endswith(":"):
            continue
        source_names.add(unicodedata.normalize("NFC", os.path.basename(line)))
    if not source_names:
        return 0  # empty/unparseable listing -> never delete
    # Compare NFC-normalized names: a local file that differs from its GCS object ONLY
    # by unicode normalization (NFD vs NFC of accented chars — common for names like
    # "Curicó", "Beyoncé", "Việt Nhân") must NOT be treated as "removed upstream" and
    # wrongly deleted (then re-downloaded, churning every run). Deletion still uses the
    # real on-disk filename.
    to_delete = [
        name for name in _snapshot(dest)
        if unicodedata.normalize("NFC", name) not in source_names
    ]
    if not to_delete:
        return 0
    cap = config.get("master_sync_max_deletes", 50)
    if len(to_delete) > cap:
        print(
            f"master-sync: {len(to_delete)} local files absent from source exceeds cap "
            f"{cap}; refusing to delete (additive-only this run). Sample: {sorted(to_delete)[:5]}"
        )
        return 0
    if config.get("master_sync_delete_dry_run"):
        print(f"master-sync: DRY RUN would delete {len(to_delete)}: {sorted(to_delete)}")
        return 0
    deleted = 0
    for name in to_delete:
        try:
            os.remove(os.path.join(dest, name))
            deleted += 1
        except OSError:
            pass
    if deleted:
        print(f"master-sync: deleted {deleted} local master(s) removed upstream: {sorted(to_delete)}")
    return deleted


def _replacements_source(config, src):
    """gs://.../files/Nomad Karaoke/release-replacements.json (next to the MP4-720p folder)."""
    explicit = config.get("release_replacements_source")
    if explicit:
        return explicit
    parent = src.rstrip("/").rsplit("/", 1)[0]
    return f"{parent}/release-replacements.json" if parent.startswith("gs://") else ""


def _sync_replacements_manifest(config, src, env, gcloud_bin):
    """Download gen's list of replaced releases. Returns True when it changed.

    Missing or unreadable -> keep the previous copy (never treat a failed read as
    "no replacements"). Written atomically so the app never reads half a file."""
    from release_replacements import manifest_path
    source = _replacements_source(config, src)
    if not source:
        return False
    try:
        proc = subprocess.run([gcloud_bin, "storage", "cat", source], env=env,
                              capture_output=True, text=True, timeout=120)
    except Exception:  # noqa: BLE001
        return False
    if proc.returncode != 0:
        return False
    try:
        data = json.loads(proc.stdout)
        if not isinstance(data.get("replacements"), list):
            return False
    except (ValueError, AttributeError):
        return False
    path = manifest_path(config)
    try:
        with open(path, encoding="utf-8") as fh:
            if fh.read() == proc.stdout:
                return False
    except OSError:
        pass
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(proc.stdout)
    os.replace(tmp, path)
    return True


def run_sync(config, *, gcloud_bin="gcloud", requests_lib=requests):
    if not config.get("master_sync_enabled"):
        return {"changed": False, "copied": 0, "deleted": 0, "rescanned": False, "error": "disabled"}

    src = config.get("master_sync_source", "")
    dest = _dest(config)
    key = config.get("master_sync_credentials_file", "")
    try:
        os.makedirs(dest, exist_ok=True)
    except OSError as exc:
        return {"changed": False, "copied": 0, "deleted": 0, "rescanned": False, "error": str(exc)}

    before = _snapshot(dest)

    env = dict(os.environ)
    if key:
        # Use the SA key for THIS invocation only; never mutate global gcloud auth.
        env["CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE"] = key

    cmd = [gcloud_bin, "storage", "rsync", "--recursive", src, dest]
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=1800)
    except Exception as exc:  # noqa: BLE001
        return {"changed": False, "copied": 0, "deleted": 0, "rescanned": False, "error": str(exc)}

    if proc.returncode != 0:
        return {"changed": False, "copied": 0, "deleted": 0, "rescanned": False,
                "error": (proc.stderr or "gcloud rsync failed").strip()[:500]}

    # Reconcile removals AFTER the additive copy so the local mirror tracks GCS exactly
    # (deletes/renames propagate to the box). Guarded so a transient failure can't wipe it.
    deleted = _reconcile_deletions(config, src, dest, env, gcloud_bin)

    replacements_changed = False
    if config.get("release_replacements_enabled", True):
        try:
            replacements_changed = _sync_replacements_manifest(config, src, env, gcloud_bin)
        except Exception:  # noqa: BLE001 - never fail the master sync over it
            replacements_changed = False

    after = _snapshot(dest)
    # Change detection is filesystem-based (new/resized/removed files), NOT parsed from
    # gcloud stdout/stderr (whose format is not a stable contract).
    copied = len(set(after) - set(before))
    changed = after != before
    rescanned = False
    if changed and requests_lib is not None:
        # Poke the app's INTERNAL bind port (app_bind_port, default 5001), NOT the
        # public flask_port — on Caddy-fronted devices flask_port is the proxy (80),
        # which 301-redirects and never reaches the app's /rescan.
        rescan_url = config.get("master_sync_rescan_url") or (
            f"http://127.0.0.1:{config.get('app_bind_port', 5001)}/rescan"
        )
        try:
            requests_lib.post(rescan_url, timeout=30)
            rescanned = True
        except Exception:  # noqa: BLE001
            rescanned = False  # rescan will happen on the next natural scan anyway
    relinked = None
    if (changed or replacements_changed) and requests_lib is not None:
        # A replacement can be published before its new master arrives: re-check on
        # either change so queued singers move as soon as the new file is here.
        apply_url = config.get("release_replacements_apply_url") or (
            f"http://127.0.0.1:{config.get('app_bind_port', 5001)}/library/replacements/apply"
        )
        try:
            resp = requests_lib.post(apply_url, timeout=30)
            relinked = len((resp.json() or {}).get("changes") or [])
        except Exception:  # noqa: BLE001
            relinked = None
    return {"changed": changed, "copied": copied, "deleted": deleted, "rescanned": rescanned,
            "replacements_changed": replacements_changed, "relinked": relinked, "error": None}


def _vocals_config_view(config):
    """A config view that points ``run_sync`` at the original-vocals guide prefix/dir.

    Reuses the master sync's SA key + safety machinery, but overrides source/dest and
    defaults to ADDITIVE-ONLY (``delete_removed`` defaults False): the device already holds
    the retro-fit guides, which are absent from the initially near-empty GCS prefix, so a
    reconcile would try to delete them. The ``vocals_sync_delete_removed`` key is a
    deliberate escape hatch — flip it True only AFTER the existing guides are backfilled to
    the GCS prefix, so reconcile-deletes are safe. Dest defaults to the
    ``NOMAD-vocals-padded`` sibling of the masters, exactly where ``_resolve_vocals_guide``
    looks. Run with ``requests_lib=None`` so it skips the /rescan poke — guides are
    glob-resolved at play time, never indexed.
    """
    view = dict(config)
    view["master_sync_enabled"] = config.get("vocals_sync_enabled", False)
    view["master_sync_source"] = config.get("vocals_sync_source", "")
    view["master_sync_dest"] = config.get("vocals_sync_dest") or os.path.join(
        config.get("download_folder", ""), "NOMAD-vocals-padded"
    )
    view["master_sync_delete_removed"] = config.get("vocals_sync_delete_removed", False)
    view["release_replacements_enabled"] = False
    return view


def resolve_gcloud_bin(config):
    """Absolute gcloud path for IN-PROCESS callers (the "Sync Masters" button).

    The systemd timer unit sets ``Environment=PATH=.../google-cloud-sdk/bin:...``
    so a bare ``gcloud`` resolves there. The kj-controller service does NOT put the
    Cloud SDK on PATH, so an in-app call must use an absolute path or the rsync
    fails with FileNotFoundError. Order: explicit config override → the standard SDK
    location if present → bare ``gcloud`` (dev/test, where it's on PATH)."""
    explicit = (config.get("master_sync_gcloud_bin") or "").strip()
    if explicit:
        return explicit
    sdk = "/opt/nomad/google-cloud-sdk/bin/gcloud"
    return sdk if os.path.exists(sdk) else "gcloud"


def run_master_sync_now(config=None, *, gcloud_bin=None):
    """On-demand master-mirror sync for the in-app "Sync Masters" button.

    Master-mirror only (skips the vocals-guide sync — a manual trigger is about
    getting a just-published karaoke track onto the box fast, and vocals guides
    are glob-resolved at play time, never indexed). Shares the timer's flock so a
    manual run and the periodic timer can never overlap; returns
    ``{"error": "busy"}`` if the lock is held. On any change, ``run_sync`` pokes
    ``/rescan`` so the media index — and therefore link/search results — updates
    immediately."""
    if config is None:
        config = load_config()
    if gcloud_bin is None:
        gcloud_bin = resolve_gcloud_bin(config)
    lock = open(LOCK_PATH, "w")
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {"changed": False, "copied": 0, "deleted": 0,
                    "rescanned": False, "error": "busy"}
        try:
            return run_sync(config, gcloud_bin=gcloud_bin)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    finally:
        # Always close the fd — including the "busy" early return — so repeated
        # rejected clicks can't leak descriptors until GC.
        lock.close()


def main():
    lock = open(LOCK_PATH, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another sync running; skipping")
        return 0
    config = load_config()
    result = run_sync(config)
    print(result)
    rc = 0 if not result.get("error") or result["error"] == "disabled" else 1

    # Original-vocals guide sync, isolated from the master sync above: it runs additive-only
    # and its outcome NEVER changes this timer's exit status (a guide-sync hiccup must not
    # look like a master-mirror failure). No /rescan poke (requests_lib=None).
    try:
        vocals_result = run_sync(_vocals_config_view(config), requests_lib=None)
        print({"vocals_sync": vocals_result})
    except Exception as exc:  # noqa: BLE001 - never let the guide sync affect the master run
        print({"vocals_sync": {"error": str(exc)}})

    return rc


if __name__ == "__main__":
    raise SystemExit(main())
