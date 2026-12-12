"""SsdPowerCycler + its wiring into ExternalMediaMonitor: a hung library SSD
gets power-cycled through the USB hub automatically, within limits."""

import os
import subprocess
import threading

import pytest

import ssd_power_cycler
from external_media_monitor import (
    AUTO_POWER_CYCLE_THRESHOLD,
    FAILURE_THRESHOLD,
    ExternalMediaMonitor,
)
from ssd_power_cycler import (
    MAX_AUTO_ATTEMPTS,
    MIN_SECONDS_BETWEEN_ATTEMPTS,
    SsdPowerCycler,
)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeRunner:
    """Stands in for subprocess.run; blocks until released so tests can see
    the 'running' state."""

    def __init__(self, returncode=0, stdout='ssd-power-cycle: RESULT ok\n', exc=None):
        self.returncode = returncode
        self.stdout = stdout
        self.exc = exc
        self.calls = []
        self.release = threading.Event()
        self.release.set()
        self.done = threading.Event()

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        self.release.wait(5)
        try:
            if self.exc:
                raise self.exc
            return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, '')
        finally:
            self.done.set()


@pytest.fixture
def conf(tmp_path):
    path = tmp_path / 'ssd-power-cycle.conf'
    path.write_text('MOUNT=/x\nHUBS=1-1\nPORT=1\n')
    return str(path)


def _cycler(conf, runner, clock=None, **extra):
    cfg = {'ssd_power_cycle_conf': conf,
           'ssd_sync_marker': os.path.join(os.path.dirname(conf), 'no-marker'), **extra}
    return SsdPowerCycler(cfg, runner=runner, clock=clock or FakeClock())


def _wait_finished(cycler, runner):
    assert runner.done.wait(5)
    for _ in range(500):
        if cycler.state != 'running':
            return
        threading.Event().wait(0.01)
    raise AssertionError('power-cycle thread never finished')


def test_unavailable_without_root_helper_config(tmp_path):
    runner = FakeRunner()
    cycler = _cycler(str(tmp_path / 'missing.conf'), runner)
    assert not cycler.available
    assert cycler.maybe_start('test') is False
    assert runner.calls == []


def test_config_flag_turns_it_off(conf):
    cycler = _cycler(conf, FakeRunner(), external_media_auto_power_cycle=False)
    assert not cycler.available


def test_runs_helper_with_sudo_noninteractive(conf):
    runner = FakeRunner()
    cycler = _cycler(conf, runner)
    assert cycler.maybe_start('drive hung') is True
    _wait_finished(cycler, runner)
    cmd, kwargs = runner.calls[0]
    assert cmd == ['sudo', '-n', ssd_power_cycler.SCRIPT_PATH]
    assert kwargs['timeout'] == ssd_power_cycler.RUN_TIMEOUT_SECONDS
    assert cycler.state == 'ok'


def test_only_one_run_at_a_time(conf):
    runner = FakeRunner()
    runner.release.clear()
    clock = FakeClock()
    cycler = _cycler(conf, runner, clock)
    assert cycler.maybe_start('first') is True
    assert cycler.state == 'running'
    clock.now += MIN_SECONDS_BETWEEN_ATTEMPTS + 1
    assert cycler.maybe_start('second') is False
    runner.release.set()
    _wait_finished(cycler, runner)
    assert len(runner.calls) == 1


@pytest.mark.parametrize('runner', [
    FakeRunner(returncode=1, stdout='ssd-power-cycle: RESULT failed: drive did not come back\n'),
    FakeRunner(exc=subprocess.TimeoutExpired(['sudo'], 240)),
    FakeRunner(exc=OSError('sudo: not found')),
])
def test_failures_are_recorded_not_raised(conf, runner):
    cycler = _cycler(conf, runner)
    cycler.maybe_start('drive hung')
    _wait_finished(cycler, runner)
    assert cycler.state == 'failed'


def test_rate_limited_and_gives_up_after_max_attempts(conf):
    runner = FakeRunner(returncode=1)
    clock = FakeClock()
    cycler = _cycler(conf, runner, clock)
    for attempt in range(MAX_AUTO_ATTEMPTS):
        runner.done.clear()
        assert cycler.maybe_start('hung') is True
        _wait_finished(cycler, runner)
        # too soon for another go
        assert cycler.maybe_start('hung') is False
        clock.now += MIN_SECONDS_BETWEEN_ATTEMPTS + 1
    assert cycler.gave_up()
    assert cycler.maybe_start('hung') is False
    assert len(runner.calls) == MAX_AUTO_ATTEMPTS

    # Drive answers again (e.g. replugged): the next outage gets fresh attempts.
    cycler.outage_ended()
    assert not cycler.gave_up()
    assert cycler.state == 'idle'
    runner.done.clear()
    assert cycler.maybe_start('hung again') is True
    _wait_finished(cycler, runner)


# --- ExternalMediaMonitor wiring ---------------------------------------------


class StubCycler:
    def __init__(self, available=True):
        self.available = available
        self.state = 'idle'
        self.attempts = 0
        self.starts = []
        self.ended = 0
        self._gave_up = False

    def status(self):
        return {'state': self.state, 'attempts': self.attempts}

    def maybe_start(self, reason):
        self.starts.append(reason)
        self.attempts += 1
        self.state = 'running'
        return True

    def outage_ended(self):
        self.ended += 1
        self.attempts = 0
        self.state = 'idle'

    def gave_up(self):
        return self._gave_up


def _failing_monitor(tmp_path, monkeypatch, cycler, mounted=True):
    monkeypatch.setattr(ExternalMediaMonitor, '_probe', staticmethod(lambda m: False))
    monkeypatch.setattr(ExternalMediaMonitor, '_is_mounted', staticmethod(lambda m: mounted))
    return ExternalMediaMonitor({'external_media_mount': str(tmp_path)}, power_cycler=cycler)


def test_hung_drive_is_power_cycled_after_threshold(tmp_path, monkeypatch):
    cycler = StubCycler()
    mon = _failing_monitor(tmp_path, monkeypatch, cycler)
    for _ in range(AUTO_POWER_CYCLE_THRESHOLD - 1):
        mon.check_once()
    assert cycler.starts == []
    assert mon.alert['recovery'] == 'pending'
    assert 'restarting it automatically' in mon.alert['message']
    mon.check_once()
    assert len(cycler.starts) == 1
    assert mon.alert['recovery'] == 'running'


def test_threshold_is_above_banner_threshold():
    assert AUTO_POWER_CYCLE_THRESHOLD > FAILURE_THRESHOLD


def test_deliberately_unmounted_drive_is_never_power_cycled(tmp_path, monkeypatch):
    cycler = StubCycler()
    mon = _failing_monitor(tmp_path, monkeypatch, cycler, mounted=False)
    for _ in range(AUTO_POWER_CYCLE_THRESHOLD + 3):
        mon.check_once()
    assert cycler.starts == []
    assert mon.alert['recovery'] is None
    assert 'unplug and replug it now' in mon.alert['message']


def test_stuck_probe_counts_as_hung_drive(tmp_path, monkeypatch):
    cycler = StubCycler()
    block = threading.Event()
    monkeypatch.setattr(ExternalMediaMonitor, '_probe', staticmethod(lambda m: block.wait(5)))
    mon = ExternalMediaMonitor({'external_media_mount': str(tmp_path)}, power_cycler=cycler)
    mon.probe_timeout = 0.05
    for _ in range(AUTO_POWER_CYCLE_THRESHOLD):
        mon.check_once()
    block.set()
    assert len(cycler.starts) == 1


def test_gave_up_tells_kj_to_replug(tmp_path, monkeypatch):
    cycler = StubCycler()
    mon = _failing_monitor(tmp_path, monkeypatch, cycler)
    for _ in range(AUTO_POWER_CYCLE_THRESHOLD):
        mon.check_once()
    cycler.state = 'failed'
    assert 'trying again' in mon.alert['message']
    cycler._gave_up = True
    alert = mon.alert
    assert alert['recovery'] == 'failed'
    assert "didn't fix it, unplug and replug it now" in alert['message']


def test_recovery_clears_alert_and_resets_cycler(tmp_path, monkeypatch):
    cycler = StubCycler()
    mon = _failing_monitor(tmp_path, monkeypatch, cycler)
    for _ in range(AUTO_POWER_CYCLE_THRESHOLD):
        mon.check_once()
    monkeypatch.setattr(ExternalMediaMonitor, '_probe', staticmethod(lambda m: True))
    mon.check_once()
    assert mon.alert is None
    assert cycler.ended == 1


def test_unavailable_cycler_keeps_original_banner(tmp_path, monkeypatch):
    cycler = StubCycler(available=False)
    mon = _failing_monitor(tmp_path, monkeypatch, cycler)
    for _ in range(FAILURE_THRESHOLD):
        mon.check_once()
    assert mon.alert['recovery'] is None
    assert 'unplug and replug it now' in mon.alert['message']
    assert 'label' not in mon.alert


def test_no_cycler_alert_shape_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(ExternalMediaMonitor, '_probe', staticmethod(lambda m: False))
    mon = ExternalMediaMonitor({'external_media_mount': str(tmp_path)})
    for _ in range(AUTO_POWER_CYCLE_THRESHOLD + 1):
        mon.check_once()
    alert = mon.alert
    assert set(alert) == {'mount', 'message', 'since', 'recovery'}
    assert alert['recovery'] is None


def test_gives_up_when_last_attempt_reported_ok_but_drive_still_fails(conf):
    runner = FakeRunner(returncode=0)
    clock = FakeClock()
    cycler = _cycler(conf, runner, clock)
    for _ in range(MAX_AUTO_ATTEMPTS):
        runner.done.clear()
        assert cycler.maybe_start('hung') is True
        _wait_finished(cycler, runner)
        clock.now += MIN_SECONDS_BETWEEN_ATTEMPTS + 1
    assert cycler.state == 'ok'
    assert cycler.gave_up()


def test_banner_says_replug_once_attempts_exhausted_even_after_ok(tmp_path, monkeypatch):
    cycler = StubCycler()
    mon = _failing_monitor(tmp_path, monkeypatch, cycler)
    for _ in range(AUTO_POWER_CYCLE_THRESHOLD):
        mon.check_once()
    cycler.state = 'ok'
    cycler._gave_up = True
    alert = mon.alert
    assert alert['recovery'] == 'failed'
    assert 'unplug and replug it now' in alert['message']


def test_outage_end_resumes_sync_the_helper_paused(conf, tmp_path):
    marker = tmp_path / 'sync-paused'
    marker.touch()
    runner = FakeRunner()
    cycler = _cycler(conf, runner, ssd_sync_marker=str(marker))
    cycler.outage_ended()
    assert runner.done.wait(5)
    assert runner.calls[0][0] == ['sudo', '-n', ssd_power_cycler.SCRIPT_PATH, '--resume-sync']


def test_outage_end_without_marker_runs_nothing(conf):
    runner = FakeRunner()
    cycler = _cycler(conf, runner)
    cycler.outage_ended()
    assert not runner.done.wait(0.2)


def test_second_attempt_runs_after_helper_left_drive_unmounted(tmp_path, monkeypatch):
    cycler = StubCycler()
    mon = _failing_monitor(tmp_path, monkeypatch, cycler)
    for _ in range(AUTO_POWER_CYCLE_THRESHOLD):
        mon.check_once()
    assert len(cycler.starts) == 1
    cycler.state = 'failed'
    # The failed attempt unmounted the drive: probes now see it unmounted.
    monkeypatch.setattr(ExternalMediaMonitor, '_is_mounted', staticmethod(lambda m: False))
    mon.check_once()
    assert len(cycler.starts) == 2
    assert mon.alert['recovery'] is not None


def test_outage_ended_only_called_when_an_outage_ends(tmp_path, monkeypatch):
    cycler = StubCycler()
    monkeypatch.setattr(ExternalMediaMonitor, '_probe', staticmethod(lambda m: True))
    mon = ExternalMediaMonitor({'external_media_mount': str(tmp_path)}, power_cycler=cycler)
    mon.check_once()   # first healthy probe after start: checks for a paused sync
    mon.check_once()
    mon.check_once()
    assert cycler.ended == 1


# --- KJ "Restart SSD" button -----------------------------------------------


def test_manual_start_ignores_auto_limits_and_keeps_auto_budget(conf):
    runner = FakeRunner(returncode=1)
    clock = FakeClock()
    cycler = _cycler(conf, runner, clock)
    for _ in range(MAX_AUTO_ATTEMPTS):
        runner.done.clear()
        cycler.maybe_start('hung')
        _wait_finished(cycler, runner)
        clock.now += MIN_SECONDS_BETWEEN_ATTEMPTS + 1
    assert cycler.gave_up()
    runner.done.clear()
    started, reason = cycler.manual_start()  # straight away, past the cap
    assert (started, reason) == (True, None)
    assert cycler.status()['manual'] is True
    _wait_finished(cycler, runner)
    assert len(runner.calls) == MAX_AUTO_ATTEMPTS + 1
    assert cycler.status()['attempts'] == MAX_AUTO_ATTEMPTS


def test_manual_start_refuses_when_running_or_unavailable(conf, tmp_path):
    runner = FakeRunner()
    runner.release.clear()
    cycler = _cycler(conf, runner)
    assert cycler.manual_start() == (True, None)
    assert cycler.manual_start() == (False, 'running')
    runner.release.set()
    _wait_finished(cycler, runner)
    assert _cycler(str(tmp_path / 'none.conf'), FakeRunner()).manual_start() == (False, 'unavailable')


def test_status_reports_last_result_line(conf):
    runner = FakeRunner(returncode=1, stdout='ssd-power-cycle: x\nssd-power-cycle: RESULT failed: drive did not come back\n')
    cycler = _cycler(conf, runner)
    cycler.manual_start()
    _wait_finished(cycler, runner)
    assert cycler.status()['last_result'] == 'ssd-power-cycle: RESULT failed: drive did not come back'


def test_manual_restart_banner_text(tmp_path, monkeypatch):
    cycler = StubCycler()
    mon = _failing_monitor(tmp_path, monkeypatch, cycler, mounted=False)
    for _ in range(FAILURE_THRESHOLD):
        mon.check_once()
    cycler.state = 'running'
    cycler.status = lambda: {'state': 'running', 'attempts': 0, 'manual': True}
    alert = mon.alert
    assert alert['recovery'] == 'running'
    assert alert['message'].startswith('Restarting the SSD')


# --- sleep mode -----------------------------------------------------------


def test_paused_monitor_never_alerts_or_probes(tmp_path, monkeypatch):
    probes = []
    monkeypatch.setattr(ExternalMediaMonitor, '_probe',
                        staticmethod(lambda m: probes.append(m) or False))
    cycler = StubCycler()
    sleeping = [True]
    mon = ExternalMediaMonitor({'external_media_mount': str(tmp_path)},
                               power_cycler=cycler, paused=lambda: sleeping[0])
    for _ in range(AUTO_POWER_CYCLE_THRESHOLD + 2):
        mon.check_once()
    assert mon.alert is None and probes == [] and cycler.starts == []
    sleeping[0] = False  # woke, drive still not back
    for _ in range(FAILURE_THRESHOLD):
        mon.check_once()
    assert mon.alert is not None


def test_entering_sleep_clears_an_existing_alert(tmp_path, monkeypatch):
    sleeping = [False]
    monkeypatch.setattr(ExternalMediaMonitor, '_probe', staticmethod(lambda m: False))
    mon = ExternalMediaMonitor({'external_media_mount': str(tmp_path)}, paused=lambda: sleeping[0])
    for _ in range(FAILURE_THRESHOLD):
        mon.check_once()
    assert mon.alert is not None
    sleeping[0] = True
    mon.check_once()
    assert mon.alert is None


def test_manual_restart_that_did_not_fix_it_says_replug(conf):
    runner = FakeRunner(returncode=0)
    cycler = _cycler(conf, runner)
    cycler.manual_start()
    _wait_finished(cycler, runner)
    assert cycler.gave_up()  # no automatic retry is coming after a manual run
    st = cycler.status()
    assert st['last_ok'] is True and st['last_finished']


def test_last_outcome_survives_the_drive_recovering(conf):
    runner = FakeRunner(returncode=0)
    cycler = _cycler(conf, runner)
    cycler.manual_start()
    _wait_finished(cycler, runner)
    cycler.outage_ended()
    st = cycler.status()
    assert st['state'] == 'idle'
    assert st['last_ok'] is True and st['last_finished'] is not None
    assert not cycler.gave_up()


def test_banner_after_failed_manual_restart(tmp_path, monkeypatch):
    cycler = StubCycler()
    mon = _failing_monitor(tmp_path, monkeypatch, cycler)
    for _ in range(FAILURE_THRESHOLD):
        mon.check_once()
    cycler.state = 'failed'
    cycler._gave_up = True
    cycler.status = lambda: {'state': 'failed', 'attempts': 0, 'manual': True}
    alert = mon.alert
    assert alert['recovery'] == 'failed'
    assert "the restart didn't fix it, unplug and replug it now" in alert['message']


def test_no_automatic_cycle_after_a_finished_manual_restart(conf):
    runner = FakeRunner(returncode=1)
    clock = FakeClock()
    cycler = _cycler(conf, runner, clock)
    cycler.manual_start()
    _wait_finished(cycler, runner)
    clock.now += MIN_SECONDS_BETWEEN_ATTEMPTS + 1
    assert cycler.maybe_start('still hung') is False
    assert cycler.manual_start()[0] is True  # the KJ can still press it again
    _wait_finished(cycler, runner)
    cycler.outage_ended()  # drive came back
    clock.now += MIN_SECONDS_BETWEEN_ATTEMPTS + 1
    runner.done.clear()
    assert cycler.maybe_start('hung again later') is True
    _wait_finished(cycler, runner)


def test_probe_failing_because_sleep_began_is_discarded(tmp_path):
    sleeping = [False]

    def probe(mount):
        sleeping[0] = True  # sleep mode starts switching the drive off mid-probe
        return False

    cycler = StubCycler()
    mon = ExternalMediaMonitor({'external_media_mount': str(tmp_path)},
                               power_cycler=cycler, paused=lambda: sleeping[0])
    mon._probe = probe
    for _ in range(AUTO_POWER_CYCLE_THRESHOLD):
        sleeping[0] = False  # each check starts awake; sleep begins mid-probe
        mon.check_once()
    assert mon.alert is None and cycler.starts == []


def test_wake_gives_the_cycler_a_fresh_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(ExternalMediaMonitor, '_probe', staticmethod(lambda m: True))
    cycler = StubCycler()
    sleeping = [False]
    mon = ExternalMediaMonitor({'external_media_mount': str(tmp_path)},
                               power_cycler=cycler, paused=lambda: sleeping[0])
    mon.check_once()
    assert cycler.ended == 1  # first healthy probe after start
    cycler.attempts = MAX_AUTO_ATTEMPTS  # budget used up before sleep
    sleeping[0] = True
    mon.check_once()
    sleeping[0] = False
    mon.check_once()  # first healthy probe after wake
    assert cycler.ended == 2 and cycler.attempts == 0


def test_finished_run_triggers_an_immediate_recheck(conf):
    runner = FakeRunner()
    cycler = _cycler(conf, runner)
    calls = []
    cycler.on_finished = lambda: calls.append(1)
    cycler.manual_start()
    _wait_finished(cycler, runner)
    for _ in range(100):
        if calls:
            break
        threading.Event().wait(0.01)
    assert calls == [1]


def test_monitor_wires_check_soon_and_loop_wakes_early(tmp_path, monkeypatch):
    import external_media_monitor as emm
    monkeypatch.setattr(ExternalMediaMonitor, '_probe', staticmethod(lambda m: True))
    cycler = StubCycler()
    mon = ExternalMediaMonitor({'external_media_mount': str(tmp_path)}, power_cycler=cycler)
    assert cycler.on_finished == mon.check_soon
    checks = []
    real = mon.check_once
    mon.check_once = lambda: (checks.append(1), real())
    monkeypatch.setattr(emm, 'CHECK_INTERVAL_SECONDS', 30)
    mon.start()
    try:
        for _ in range(100):
            if checks:
                break
            threading.Event().wait(0.01)
        assert len(checks) == 1
        mon.check_soon()
        for _ in range(200):
            if len(checks) >= 2:
                break
            threading.Event().wait(0.01)
        assert len(checks) == 2  # well before the 30 s interval
    finally:
        mon.stop()
