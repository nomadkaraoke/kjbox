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
                'last_started': self._last_started,
                'last_finished': self._last_finished,
            }

    def outage_ended(self):
        """The drive answers again: the next outage gets fresh attempts."""
        with self._lock:
            self._attempts_this_outage = 0
            if self._state != 'running':
                self._state = 'idle'

    def gave_up(self):
        """True once automatic attempts for this outage are used up and none is
        running. Holds even when the last run reported success: the monitor
        only calls this while the drive is still failing."""
        with self._lock:
            return (self._state != 'running'
                    and self._attempts_this_outage >= MAX_AUTO_ATTEMPTS)

    def maybe_start(self, reason):
        """Start a power-cycle in the background if allowed. True if started."""
        if not self.available:
            return False
        with self._lock:
            if self._state == 'running':
                return False
            if self._attempts_this_outage >= MAX_AUTO_ATTEMPTS:
                return False
            now = self._clock()
            if (self._last_started is not None
                    and now - self._last_started < MIN_SECONDS_BETWEEN_ATTEMPTS):
                return False
            self._state = 'running'
            self._last_started = now
            self._attempts_this_outage += 1
            attempt = self._attempts_this_outage
        log_message(
            f"Library SSD power-cycle starting (attempt {attempt}/{MAX_AUTO_ATTEMPTS}): {reason}",
            self.config,
        )
        threading.Thread(target=self._run, daemon=True, name='ssd-power-cycle').start()
        return True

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
            self._last_output = output[-2000:]
        summary = output.splitlines()[-1] if output else '(no output)'
        log_message(
            f"Library SSD power-cycle {'succeeded' if ok else 'FAILED'}: {summary}",
            self.config,
        )
