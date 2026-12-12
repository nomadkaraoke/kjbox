"""SsdPowerCycler: recovers a hung library SSD without anyone touching it.

When ExternalMediaMonitor sees the drive fail real reads, this runs
``ssd-power-cycle.sh`` through ``sudo -n``: unmount, cut power to the drive's
port on the uhubctl hub, restore it, remount. It is the remote equivalent of
the "unplug and replug the SSD" fix in docs/TROUBLESHOOTING.md.

It only runs where the box has been set up for it (the helper's root-owned
config file exists, see docs/MINIPC-SETUP.md), and it rate-limits itself so a
drive that is really dying gets the "replug it" banner instead of a power-cycle
loop.
"""

import os
import subprocess
import threading
import time

from utils import log_message

SCRIPT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ssd-power-cycle.sh')
DEFAULT_CONF_PATH = '/etc/kjbox/ssd-power-cycle.conf'
# Written by the helper while it holds the catalogue sync paused (see the
# script); when it exists and the drive is back, the sync must be resumed.
SYNC_MARKER_PATH = '/run/kjbox-ssd-sync-paused'
# The helper's own deadlines add up to about five minutes in the worst case
# (sync wait 30 + sync 10 + umount 25 + shutdown 20 + hub off 40 + 10 + hub on 40
# + device wait 60 + remount 63); stay above that so it is never cut short.
RUN_TIMEOUT_SECONDS = 420
# Automatic attempts for one outage before giving up and asking for a replug.
MAX_AUTO_ATTEMPTS = 2
# Never start automatic attempts closer together than this, across outages.
MIN_SECONDS_BETWEEN_ATTEMPTS = 120


class SsdPowerCycler:
    def __init__(self, config, runner=None, clock=None):
        self.config = config
        self._runner = runner or subprocess.run
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self._state = 'idle'  # idle | running | ok | failed
        self._last_started = None
        self._last_finished = None
        self._last_output = ''
        self._attempts_this_outage = 0
        self._manual = False  # the current/last run was the KJ's button
        self._last_result = ''  # the helper's last line, e.g. "RESULT ok: ..."
        self._last_ok = None  # outcome of the last finished run; survives outage_ended()
        # Called (no args) when a run finishes; the monitor re-checks the drive
        # right away so a stale "replug it" banner never shows after a restart.
        self.on_finished = None

    @property
    def available(self):
        """True when this box can power-cycle its SSD."""
        if not self.config.get('external_media_auto_power_cycle', True):
            return False
        conf = self.config.get('ssd_power_cycle_conf', DEFAULT_CONF_PATH)
        return os.path.exists(conf) and os.path.exists(SCRIPT_PATH)

    @property
    def state(self):
        with self._lock:
            return self._state

    def status(self):
        with self._lock:
            return {
                'state': self._state,
                'attempts': self._attempts_this_outage,
                'manual': self._manual,
                'last_started': self._last_started,
                'last_finished': self._last_finished,
                'last_ok': self._last_ok,
                'last_result': self._last_result,
            }

    def outage_ended(self):
        """The drive answers again: the next outage gets fresh attempts, and a
        catalogue sync the helper left paused (a failed attempt followed by a
        manual replug) is resumed."""
        with self._lock:
            self._attempts_this_outage = 0
            running = self._state == 'running'
            if not running:
                self._state = 'idle'
        marker = self.config.get('ssd_sync_marker', SYNC_MARKER_PATH)
        if not running and self.available and os.path.exists(marker):
            threading.Thread(target=self._resume_sync, daemon=True,
                             name='ssd-resume-sync').start()

    def _resume_sync(self):
        try:
            proc = self._runner(
                ['sudo', '-n', SCRIPT_PATH, '--resume-sync'],
                capture_output=True, text=True, timeout=60,
            )
            output = ((proc.stdout or '') + (proc.stderr or '')).strip()
        except Exception as e:
            output = f'could not run helper: {e}'
        log_message(f"Library SSD back: resume catalogue sync: {output or '(no output)'}",
                    self.config)

    def gave_up(self):
        """True when nothing more will happen automatically and the drive is
        still failing (the monitor only asks while it is): the automatic
        attempts for this outage are used up, or the KJ's own Restart SSD has
        finished. Holds even when the last run reported success."""
        with self._lock:
            if self._state == 'running':
                return False
            return (self._attempts_this_outage >= MAX_AUTO_ATTEMPTS
                    or (self._manual and self._state in ('ok', 'failed')))

    def maybe_start(self, reason):
        """Start a power-cycle in the background if allowed. True if started."""
        if not self.available:
            return False
        with self._lock:
            if self._state == 'running':
                return False
            if self._attempts_this_outage >= MAX_AUTO_ATTEMPTS:
                return False
            if self._manual and self._state in ('ok', 'failed'):
                # The KJ already restarted it by hand this outage and was told
                # to replug: no automatic cycle under their feet.
                return False
            now = self._clock()
            if (self._last_started is not None
                    and now - self._last_started < MIN_SECONDS_BETWEEN_ATTEMPTS):
                return False
            self._state = 'running'
            self._manual = False
            self._last_started = now
            self._attempts_this_outage += 1
            attempt = self._attempts_this_outage
        log_message(
            f"Library SSD power-cycle starting (attempt {attempt}/{MAX_AUTO_ATTEMPTS}): {reason}",
            self.config,
        )
        threading.Thread(target=self._run, daemon=True, name='ssd-power-cycle').start()
        return True

    def manual_start(self):
        """The KJ pressed "Restart SSD". Ignores the automatic attempt limits
        (it's a person deciding) but never runs two at once. Returns (started,
        reason) where reason is 'unavailable' or 'running' when not started."""
        if not self.available:
            return False, 'unavailable'
        with self._lock:
            if self._state == 'running':
                return False, 'running'
            self._state = 'running'
            self._manual = True
            self._last_started = self._clock()
        log_message("Library SSD power-cycle starting: KJ pressed Restart SSD", self.config)
        threading.Thread(target=self._run, daemon=True, name='ssd-power-cycle').start()
        return True, None

    def _run(self):
        ok = False
        output = ''
        try:
            proc = self._runner(
                ['sudo', '-n', SCRIPT_PATH],
                capture_output=True, text=True, timeout=RUN_TIMEOUT_SECONDS,
            )
            output = ((proc.stdout or '') + (proc.stderr or '')).strip()
            ok = proc.returncode == 0
        except subprocess.TimeoutExpired:
            output = f'helper still running after {RUN_TIMEOUT_SECONDS}s'
        except Exception as e:  # never let the recovery thread die silently
            output = f'could not run helper: {e}'
        with self._lock:
            self._state = 'ok' if ok else 'failed'
            self._last_finished = self._clock()
            self._last_ok = ok
            self._last_output = output[-2000:]
            summary = output.splitlines()[-1] if output else '(no output)'
            self._last_result = summary
        log_message(
            f"Library SSD power-cycle {'succeeded' if ok else 'FAILED'}: {summary}",
            self.config,
        )
        if self.on_finished is not None:
            try:
                self.on_finished()
            except Exception:
                pass
