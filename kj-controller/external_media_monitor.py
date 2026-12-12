"""ExternalMediaMonitor: detects when the external media drive (the 4TB USB
SSD on NomadPC) has dropped offline, so the KJ gets an unmissable banner
instead of silently hitting 400 "Invalid or inaccessible file path" on /play.

Deliberately does NOT use smartctl or any NVMe admin passthrough — that is
what hung the SanDisk Extreme Pro's internal ASMedia bridge firmware in the
first place (see docs/TROUBLESHOOTING.md, "4TB USB SSD Drops Offline"). This
only does a plain os.listdir() on the mount root plus one uncached 4 KiB
O_DIRECT read of a small probe file, which fail fast with an immediate
OSError when the bridge is wedged rather than blocking, so it's safe to poll
frequently.
"""

import errno
import mmap
import os
import threading
import time

from utils import log_message

CHECK_INTERVAL_SECONDS = 5
# Require this many consecutive failures before alerting, so a single
# transient hiccup can't flap the banner on and off.
FAILURE_THRESHOLD = 2
# Both incidents observed so far failed fast (immediate SCSI "Not Ready"), but
# a future failure mode of the bridge could block a filesystem call instead of
# erroring — run the probe on its own thread with this deadline so a stuck
# syscall can't stall the poll loop and silently stop producing alerts.
PROBE_TIMEOUT_SECONDS = 3
# Small file at the mount root that every probe reads with O_DIRECT. A
# listdir() of the mount root is served from the kernel's dentry/page cache,
# so it kept "succeeding" for minutes during the 2026-12-04 hang while every
# real read failed with EIO — the KJ got no banner and /play still returned
# the generic 400. O_DIRECT bypasses the page cache, so this read must
# actually reach the device.
PROBE_FILENAME = '.kjbox-health-probe'
PROBE_BLOCK_SIZE = 4096
# Consecutive failed probes (about 5 s apart) before the drive is power-cycled
# automatically. Higher than FAILURE_THRESHOLD so the banner shows first and a
# brief stall under heavy I/O never cuts power to a drive that is working.
AUTO_POWER_CYCLE_THRESHOLD = 4


class ExternalMediaMonitor:
    """Background poller that alerts when `external_media_mount` stops
    responding to plain filesystem reads."""

    def __init__(self, config, power_cycler=None, paused=None):
        self.config = config
        # Optional callable: True while the drive is away on purpose (sleep
        # mode powers it off), so no alert, banner or recovery happens.
        self._paused = paused
        # Optional SsdPowerCycler: power-cycles a hung drive through its USB
        # hub port. None = alert only (the KJ replugs it by hand).
        self.power_cycler = power_cycler
        if power_cycler is not None:
            power_cycler.on_finished = self.check_soon
        # Whether the mount point was still mounted at the last failed probe.
        # A drive someone unmounted on purpose is never power-cycled.
        self._last_failure_mounted = True
        self._seen_healthy = False
        self._lock = threading.Lock()
        self._consecutive_failures = 0
        self._alert = None
        self._thread = None
        self._stop_event = threading.Event()
        # Set to run the next check now instead of after CHECK_INTERVAL_SECONDS
        # (a power-cycle just finished: the banner should clear straight away).
        self._wake_event = threading.Event()
        self._probe_thread = None
        self.probe_timeout = PROBE_TIMEOUT_SECONDS
        # Generous bound for start() to wait out an in-flight stop() before
        # spawning a replacement thread — covers the current check_once()
        # call finishing (bounded by probe_timeout) plus its own processing.
        self.stop_join_timeout = CHECK_INTERVAL_SECONDS + PROBE_TIMEOUT_SECONDS + 1

    def start(self):
        """Start the background poll loop. No-op if no mount is configured,
        or if a previously-started loop is still running and healthy."""
        if not self.config.get('external_media_mount', ''):
            return
        if self._thread is not None and self._thread.is_alive():
            if self._stop_event.is_set():
                # A stop() is already in flight — wait for the old loop to
                # actually exit before spawning its replacement, so a
                # stop()-then-start() pair can't leave monitoring silently off.
                self._thread.join(self.stop_join_timeout)
            if self._thread.is_alive():
                return  # still shutting down — caller can retry start() later
        self._stop_event.clear()
        self._wake_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name='ssd-health')
        self._thread.start()

    def stop(self):
        """Signal the poll loop to exit. Wakes it immediately rather than
        waiting out the current CHECK_INTERVAL_SECONDS sleep."""
        self._stop_event.set()
        self._wake_event.set()

    @property
    def alert(self):
        """Current alert dict ({mount, message, since, recovery}), or None if
        healthy. `recovery` is the automatic power-cycle state: None (not
        available here, or the drive was unmounted on purpose), 'pending',
        'running', 'ok' or 'failed'."""
        with self._lock:
            if not self._alert:
                return None
            alert = dict(self._alert)
        alert['recovery'] = None
        cycler = self.power_cycler
        label = alert.pop('label', None) or alert['mount']
        status = cycler.status() if cycler is not None else {}
        if cycler is not None and cycler.available and (
                status['attempts'] or status['state'] == 'running'
                or self._last_failure_mounted):
            state = status['state']
            alert['recovery'] = state if state != 'idle' else 'pending'
            if cycler.gave_up():
                alert['recovery'] = 'failed'
                what = 'the restart' if status.get('manual') else 'the automatic restart'
                alert['message'] = (
                    f"SSD disconnected ({label}): {what} didn't fix it, "
                    "unplug and replug it now!"
                )
            elif state == 'running' and status.get('manual'):
                alert['message'] = f"Restarting the SSD ({label}): back in about 30 seconds"
            elif state in ('idle', 'running', 'ok'):
                alert['message'] = (
                    f"SSD stopped responding ({label}): restarting it automatically, "
                    "back in about 30 seconds"
                )
            else:
                alert['message'] = (
                    f"SSD disconnected ({label}): automatic restart failed, trying again shortly"
                )
        return alert

    def _loop(self):
        while not self._stop_event.is_set():
            self.check_once()
            self._wake_event.wait(CHECK_INTERVAL_SECONDS)
            self._wake_event.clear()

    def check_soon(self):
        """Run the next health check now (on the poll thread, so it never
        overlaps a running one)."""
        self._wake_event.set()

    def check_once(self):
        """Run a single probe and update alert state. Public for testability."""
        mount = self.config.get('external_media_mount', '')
        if not mount:
            return
        if self._is_paused():
            self._reset_for_pause()
            return
        healthy = self._probe_with_timeout(mount)
        if self._is_paused():
            # Sleep began while that probe ran: its failure is the drive being
            # switched off on purpose.
            self._reset_for_pause()
            return
        cycler = self.power_cycler
        with self._lock:
            if healthy:
                outage_ended = (bool(self._consecutive_failures or self._alert)
                                or not self._seen_healthy)
                if self._consecutive_failures or self._alert:
                    log_message(f"External media mount recovered: {mount}", self.config)
                self._consecutive_failures = 0
                self._alert = None
                self._seen_healthy = True
            else:
                outage_ended = False
        if healthy:
            # Outside the lock: may start the helper's --resume-sync.
            if cycler is not None and outage_ended:
                cycler.outage_ended()
            return
        with self._lock:
            self._consecutive_failures += 1
            failures = self._consecutive_failures
            mounted = self._last_failure_mounted
            if failures >= FAILURE_THRESHOLD and not self._alert:
                label = os.path.basename(mount.rstrip('/')) or mount
                self._alert = {
                    'mount': mount,
                    'label': label,
                    'message': (
                        f"SSD disconnected ({label}) — unplug and replug it now!"
                    ),
                    'since': time.time(),
                }
                log_message(
                    f"External media mount unresponsive: {mount} — "
                    "SSD likely needs a physical unplug/replug.",
                    self.config,
                )
        # Unmounted is only "on purpose" if no recovery attempt did it: after a
        # failed attempt the helper itself may have left the drive unmounted,
        # and the remaining attempt must still run.
        if (cycler is not None
                and (mounted or cycler.status()['attempts'])
                and failures >= AUTO_POWER_CYCLE_THRESHOLD):
            cycler.maybe_start(f"{mount} failed {failures} health checks in a row")

    def _reset_for_pause(self):
        with self._lock:
            self._consecutive_failures = 0
            self._alert = None
            # The first healthy probe after wake counts as an outage ending, so
            # the power cycler gets a fresh attempt budget for the next one.
            self._seen_healthy = False

    def _is_paused(self):
        try:
            return bool(self._paused and self._paused())
        except Exception:
            return False

    def _probe_with_timeout(self, mount):
        """Run _probe() on its own thread with a deadline.

        os.path.ismount()/os.listdir() are ordinary blocking syscalls with no
        built-in timeout, and nothing in this thread can forcibly interrupt a
        stuck one — so isolate the call on a daemon thread and just stop
        waiting on it. A probe that's still running after the deadline is
        treated as unhealthy; the orphaned thread is harmless in isolation,
        but a prolonged failure polls every CHECK_INTERVAL_SECONDS, so at most
        one probe thread is ever kept in flight at a time — a still-running
        one from a prior cycle short-circuits this call as unhealthy instead
        of piling on another thread every poll.
        """
        if self._probe_thread is not None and self._probe_thread.is_alive():
            return False

        result = {}

        def _run():
            result['ok'] = self._probe(mount)
            if not result['ok']:
                result['mounted'] = self._is_mounted(mount)

        t = threading.Thread(target=_run, daemon=True)
        self._probe_thread = t
        t.start()
        t.join(self.probe_timeout)
        if t.is_alive():
            self._last_failure_mounted = True  # stuck in I/O: a hung drive
            return False
        self._last_failure_mounted = result.get('mounted', True)
        return result.get('ok', False)

    @staticmethod
    def _is_mounted(mount):
        """False only when the mount point is plainly not mounted (someone
        unmounted the drive), so no automatic power-cycle is attempted."""
        try:
            return os.path.ismount(mount)
        except OSError:
            return True

    def probe_now(self):
        """One-off bounded health probe for request handlers — True if healthy.

        Used when a library read has just failed, to tell "drive dropped out"
        from "bad file" without waiting up to FAILURE_THRESHOLD poll cycles for
        the alert. Runs on its own thread (never the poll loop's
        ``_probe_thread``, so it can't make a concurrent poll read as failed).
        """
        mount = self.config.get('external_media_mount', '')
        if not mount:
            return True
        result = {}

        def _run():
            result['ok'] = self._probe(mount)

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        t.join(self.probe_timeout)
        return not t.is_alive() and result.get('ok', False)

    @staticmethod
    def _probe(mount):
        """Cheap, fast health check. Returns True if the mount looks healthy.

        Needs both checks: a wedged bridge stays registered as mounted (df -h
        still showed it mounted during the real incidents) while every read
        fails, so os.listdir() alone catches that. But a *cleanly* unmounted
        drive reverts the mount point to an ordinary (often empty, readable)
        directory on the underlying filesystem — os.listdir() would happily
        succeed there and falsely report healthy, so os.path.ismount() is
        checked first to catch that case too.
        """
        try:
            if not os.path.ismount(mount):
                return False
            os.listdir(mount)
        except OSError:
            return False
        return ExternalMediaMonitor._direct_read_ok(mount)

    @staticmethod
    def _direct_read_ok(mount):
        """Uncached read of PROBE_FILENAME; False only if the device fails it.

        Anything that stops the probe *file* from being usable without saying
        anything about the device (no O_DIRECT on this platform, a filesystem
        that refuses O_DIRECT with EINVAL, a read-only or unwritable mount
        where the file can't be created) degrades to the listdir()-only check
        rather than raising a false "SSD disconnected" alarm.
        """
        o_direct = getattr(os, 'O_DIRECT', 0)
        if not o_direct:
            return True
        path = os.path.join(mount, PROBE_FILENAME)
        try:
            ExternalMediaMonitor._ensure_probe_file(path)
            fd = os.open(path, os.O_RDONLY | o_direct)
        except OSError as e:
            # EIO = the device itself failed; anything else (EROFS, EACCES,
            # EINVAL from a filesystem without O_DIRECT) is about the probe
            # file, not the drive.
            return e.errno != errno.EIO
        try:
            buf = mmap.mmap(-1, PROBE_BLOCK_SIZE)  # page-aligned, as O_DIRECT needs
            try:
                os.preadv(fd, [buf], 0)
            finally:
                buf.close()
            return True
        except OSError as e:
            # Only EIO means the device failed; EINVAL (no O_DIRECT here), ENOMEM
            # (direct-I/O allocation) etc. say nothing about the drive.
            return e.errno != errno.EIO
        finally:
            os.close(fd)

    @staticmethod
    def _ensure_probe_file(path):
        """Create PROBE_FILENAME (one zeroed block) if it's missing or short."""
        try:
            if os.path.getsize(path) >= PROBE_BLOCK_SIZE:
                return
        except FileNotFoundError:
            pass
        with open(path, 'wb') as f:
            f.write(b'\0' * PROBE_BLOCK_SIZE)
            f.flush()
            os.fsync(f.fileno())
