"""Runs the real ssd-power-cycle.sh against stub system commands (a fake
drive whose state lives in files), so the unmount -> power-cycle -> remount
sequence and its failure paths are tested without hardware or root."""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'ssd-power-cycle.sh'

pytestmark = pytest.mark.skipif(shutil.which('bash') is None, reason='needs bash')

# Each stub logs its argv to $STATE/calls and reads/writes the fake drive's
# state: $STATE/mounted (present = mounted), $STATE/power (on/off),
# $STATE/hang_umount (present = plain umount blocks, like a wedged bridge).
STUBS = {
    'mountpoint': '[ -e "$STATE/mounted" ]',
    'findmnt': '''
if [ "$1" = "-s" ]; then echo "UUID=b5ec"; else echo "/dev/sda1"; fi''',
    'lsblk': 'echo sda',
    'sync': 'true',
    'umount': '''
if [ "$1" = "-l" ]; then rm -f "$STATE/mounted"; exit 0; fi
if [ -e "$STATE/hang_umount" ]; then sleep 30; fi
[ -e "$STATE/busy" ] && exit 32
rm -f "$STATE/mounted"''',
    'udisksctl': 'echo off > "$STATE/drive_shutdown"',
    'uhubctl': '''
if [ -e "$STATE/uhubctl_on_fails_once" ] && [ "${*: -1}" = on ] && [ "$2" = 3-7 ]; then
  rm "$STATE/uhubctl_on_fails_once"; exit 1
fi
case "$*" in *"-a off"*) echo off > "$STATE/power";; *"-a on"*) echo on > "$STATE/power";; esac
[ -e "$STATE/uhubctl_fails" ] && exit 1; exit 0''',
    'findfs': '[ "$(cat "$STATE/power")" = on ] && [ ! -e "$STATE/never_back" ] && echo "$STATE/dev"',
    'blockdev': 'echo 4000787030016',
    'mount': '[ -e "$STATE/mount_fails" ] && exit 32; touch "$STATE/mounted"',
    'systemctl': '''
case "$1" in
  is-active) [ "$3" = "nomad-master-sync.timer" ] && [ -e "$STATE/timer" ];;
  stop) rm -f "$STATE/timer";;
  start) touch "$STATE/timer";;
esac''',
    'flock': '[ -e "$STATE/lock_busy_once" ] && { rm "$STATE/lock_busy_once"; exit 1; }; exit 0',
    'logger': 'echo "$*" >> "$STATE/syslog"',
    'sleep': 'case "$1" in 30) exec /bin/sleep 30;; *) exec /bin/sleep 0.01;; esac',
}


@pytest.fixture
def env(tmp_path):
    bindir = tmp_path / 'bin'
    bindir.mkdir()
    state = tmp_path / 'state'
    state.mkdir()
    for name, body in STUBS.items():
        p = bindir / name
        p.write_text(f'#!/bin/bash\necho "{name} $*" >> "$STATE/calls"\n{body}\n')
        p.chmod(p.stat().st_mode | stat.S_IXUSR)
    (state / 'mounted').touch()
    (state / 'timer').touch()
    (state / 'dev').touch()
    (state / 'power').write_text('on')
    conf = tmp_path / 'ssd.conf'
    conf.write_text(
        'MOUNT=/media/nomad/Nomad4TBOne\nHUBS="4-2 3-7"\nPORT=1\n'
        'OFF_SECONDS=10\nDEVICE_WAIT=3\nSYNC_TIMER=nomad-master-sync.timer\n'
    )
    return {
        'state': state,
        'env': {
            'PATH': f'{bindir}:/usr/bin:/bin',
            'STATE': str(state),
            'KJBOX_SSD_CONF': str(conf),
            'KJBOX_SSD_LOCK': str(tmp_path / 'lock'),
            'KJBOX_SSD_POLL': '0.05',
            'KJBOX_SSD_SYNC_MARKER': str(tmp_path / 'sync-paused'),
        },
    }


def run(env, timeout=60):
    return subprocess.run(['bash', str(SCRIPT)], env=env['env'], capture_output=True,
                          text=True, timeout=timeout)


def calls(env):
    return (env['state'] / 'calls').read_text().splitlines()


def test_graceful_cycle_remounts_and_resumes_sync(env):
    r = run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert 'RESULT ok' in r.stdout
    log = calls(env)

    def first(prefix):
        return next(i for i, c in enumerate(log) if c.startswith(prefix))

    # pause sync -> unmount -> clean NVMe shutdown -> power off both hub halves -> on -> mount
    assert first('systemctl stop nomad-master-sync.timer') < first('umount /media')
    assert first('umount /media') < first('udisksctl power-off -b /dev/sda')
    assert first('udisksctl') < first('uhubctl -l 4-2 -p 1 -a off')
    assert first('uhubctl -l 3-7 -p 1 -a on') < first('mount /media')
    assert 'uhubctl -l 4-2 -p 1 -a off' in log and 'uhubctl -l 3-7 -p 1 -a off' in log
    assert 'uhubctl -l 4-2 -p 1 -a on' in log and 'uhubctl -l 3-7 -p 1 -a on' in log
    assert (env['state'] / 'mounted').exists()
    assert (env['state'] / 'timer').exists()  # sync resumed
    assert (env['state'] / 'drive_shutdown').exists()


def test_hung_drive_is_lazily_unmounted_and_still_cycled(env):
    (env['state'] / 'hang_umount').touch()
    r = run(env, timeout=90)
    assert r.returncode == 0, r.stdout + r.stderr
    assert 'lazily unmounted' in r.stdout
    log = calls(env)
    assert 'umount -l /media/nomad/Nomad4TBOne' in log
    # no clean shutdown attempt against a hung drive
    assert not any(c.startswith('udisksctl') for c in log)
    assert 'uhubctl -l 4-2 -p 1 -a off' in log


def test_busy_mount_falls_back_to_lazy_unmount(env):
    (env['state'] / 'busy').touch()
    r = run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert 'umount -l /media/nomad/Nomad4TBOne' in calls(env)


def test_drive_that_never_returns_fails_and_keeps_sync_paused(env):
    (env['state'] / 'never_back').touch()
    r = run(env)
    assert r.returncode == 1
    assert 'RESULT failed: drive did not come back' in r.stdout
    assert 'left nomad-master-sync.timer stopped' in r.stdout
    assert not (env['state'] / 'timer').exists()


def test_mount_failure_is_reported(env):
    (env['state'] / 'mount_fails').touch()
    r = run(env)
    assert r.returncode == 1
    assert 'would not mount' in r.stdout
    assert not (env['state'] / 'timer').exists()


def test_no_power_cut_is_a_failure_even_if_it_remounts(env):
    (env['state'] / 'uhubctl_fails').touch()
    r = run(env)
    assert r.returncode == 1
    assert 'power was never cut' in r.stdout


def test_already_unmounted_drive_still_cycles(env):
    (env['state'] / 'mounted').unlink()
    r = run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert 'was not mounted' in r.stdout


def test_missing_config_exits_3(env, tmp_path):
    env['env']['KJBOX_SSD_CONF'] = str(tmp_path / 'nope.conf')
    r = run(env)
    assert r.returncode == 3
    assert 'not configured' in r.stdout


def test_closed_output_pipe_never_leaves_the_drive_unpowered(env):
    # kj-controller restarting mid-cycle closes the script's stdout pipe.
    p = subprocess.Popen(['bash', str(SCRIPT)], env=env['env'],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    p.stdout.close()
    rc = p.wait(timeout=60)
    assert rc == 0, (env['state'] / 'syslog').read_text()
    assert (env['state'] / 'power').read_text().strip() == 'on'
    assert (env['state'] / 'mounted').exists()


def test_exit_after_port_off_switches_it_back_on(env):
    # Simulate the script dying right after cutting power: its "wait" sleep
    # kills the shell.
    stub = Path(env['env']['PATH'].split(':')[0]) / 'sleep'
    stub.write_text('#!/bin/bash\n'
                    'if [ "$1" = 10 ]; then kill -TERM $PPID; exit 0; fi\n'
                    'exec /bin/sleep 0.01\n')
    r = run(env)
    assert r.returncode != 0
    assert 'switched port 1 back on while exiting' in r.stdout
    assert (env['state'] / 'power').read_text().strip() == 'on'


def marker(env):
    return Path(env['env']['KJBOX_SSD_SYNC_MARKER'])


def test_sync_pause_survives_a_failed_attempt_and_resumes_on_the_next(env):
    (env['state'] / 'never_back').touch()
    assert run(env).returncode == 1
    assert marker(env).exists() and not (env['state'] / 'timer').exists()
    # Next attempt: the timer is already inactive, but the helper paused it,
    # so a successful remount must resume it.
    (env['state'] / 'never_back').unlink()
    r = run(env)
    assert r.returncode == 0, r.stdout
    assert (env['state'] / 'timer').exists()
    assert not marker(env).exists()


def test_resume_sync_after_manual_replug(env):
    (env['state'] / 'never_back').touch()
    run(env)
    assert not (env['state'] / 'timer').exists()
    (env['state'] / 'mounted').touch()  # someone replugged it
    r = subprocess.run(['bash', str(SCRIPT), '--resume-sync'], env=env['env'],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0
    assert (env['state'] / 'timer').exists()
    assert not marker(env).exists()
    assert not any(c.startswith('uhubctl') and c.endswith('off')
                   for c in calls(env)[-5:])


def test_resume_sync_leaves_operator_stopped_timer_alone(env):
    (env['state'] / 'timer').unlink()  # stopped by hand, no marker
    r = subprocess.run(['bash', str(SCRIPT), '--resume-sync'], env=env['env'],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0
    assert not (env['state'] / 'timer').exists()


def test_resume_sync_waits_for_the_drive(env):
    marker(env).touch()
    (env['state'] / 'timer').unlink()
    (env['state'] / 'mounted').unlink()
    subprocess.run(['bash', str(SCRIPT), '--resume-sync'], env=env['env'],
                   capture_output=True, text=True, timeout=30)
    assert not (env['state'] / 'timer').exists()
    assert marker(env).exists()


def test_failed_power_on_stays_armed_and_exit_retries(env):
    (env['state'] / 'uhubctl_on_fails_once').touch()
    (env['state'] / 'never_back').touch()
    r = run(env)
    assert r.returncode == 1
    assert 'switched port 1 back on while exiting' in r.stdout
    assert calls(env).count('uhubctl -l 3-7 -p 1 -a on') == 2


def test_drive_commands_do_not_inherit_the_lock_fd(env):
    stub = Path(env['env']['PATH'].split(':')[0]) / 'sync'
    stub.write_text('#!/bin/bash\nls /dev/fd > "$STATE/sync_fds"\n')
    assert run(env).returncode == 0
    assert '9' not in (env['state'] / 'sync_fds').read_text().split()


def run_mode(env, mode, timeout=60):
    return subprocess.run(['bash', str(SCRIPT), mode], env=env['env'],
                          capture_output=True, text=True, timeout=timeout)


def test_power_off_leaves_the_drive_off(env):
    r = run_mode(env, '--power-off')
    assert r.returncode == 0, r.stdout
    assert 'RESULT ok: drive powered off' in r.stdout
    assert (env['state'] / 'power').read_text().strip() == 'off'
    assert not (env['state'] / 'mounted').exists()
    assert (env['state'] / 'drive_shutdown').exists()
    assert not any(c.endswith('-a on') for c in calls(env))
    # sync stays paused, with the marker, until the drive is back
    assert not (env['state'] / 'timer').exists() and marker(env).exists()


def test_power_on_after_power_off_remounts_and_resumes_sync(env):
    run_mode(env, '--power-off')
    r = run_mode(env, '--power-on')
    assert r.returncode == 0, r.stdout
    assert (env['state'] / 'power').read_text().strip() == 'on'
    assert (env['state'] / 'mounted').exists()
    assert (env['state'] / 'timer').exists() and not marker(env).exists()


def test_power_off_that_cannot_cut_power_fails_and_powers_back_on(env):
    (env['state'] / 'uhubctl_fails').touch()
    r = run_mode(env, '--power-off')
    assert r.returncode == 1
    assert 'could not switch port 1 off' in r.stdout


def test_unknown_mode_is_rejected(env):
    r = run_mode(env, '--explode')
    assert r.returncode == 2
    assert not any(c.startswith('uhubctl') for c in (calls(env) if (env['state'] / 'calls').exists() else []))


def test_failed_power_on_at_wake_gets_the_exit_retry(env):
    run_mode(env, '--power-off')
    (env['state'] / 'uhubctl_on_fails_once').touch()
    (env['state'] / 'never_back').touch()
    r = run_mode(env, '--power-on')
    assert r.returncode == 1
    assert 'switched port 1 back on while exiting' in r.stdout
    assert calls(env).count('uhubctl -l 3-7 -p 1 -a on') == 2


def test_busy_lock_exits_4(env):
    (env['state'] / 'lock_busy_once').touch()
    r = run_mode(env, '--power-off')
    assert r.returncode == 4 and 'already running' in r.stdout
