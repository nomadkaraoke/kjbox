"""Runs the real sleep-enter.sh / sleep-exit.sh against stub system commands
(sharing the fake drive from test_ssd_power_cycle_script) to check that sleep
mode switches the library SSD off through the hub helper and wake brings it
back, and that a box without the helper still just unmounts and remounts."""

import subprocess
from pathlib import Path

import pytest

from tests.unit.test_ssd_power_cycle_script import STUBS, env  # noqa: F401  (fixture)

APP_DIR = Path(__file__).resolve().parents[2]

EXTRA_STUBS = {
    'sudo': '[ "$1" = -n ] && shift; exec "$@"',
    'pgrep': 'exit 1',
    'pkill': 'exit 0',
    'powerprofilesctl': '[ "$1" = get ] && echo balanced; exit 0',
    'xset': 'exit 0',
}


@pytest.fixture
def sleep_env(env, tmp_path):  # noqa: F811
    bindir = Path(env['env']['PATH'].split(':')[0])
    for name, body in EXTRA_STUBS.items():
        p = bindir / name
        p.write_text(f'#!/bin/bash\necho "{name} $*" >> "$STATE/calls"\n{body}\n')
        p.chmod(0o755)
    env['env']['KJ_SLEEP_FLAG'] = str(tmp_path / 'kj-sleep-mode')
    env['sleep_state'] = str(tmp_path / 'sleep-state.json')
    return env


def run_script(env, name):
    return subprocess.run(['bash', str(APP_DIR / name), env['sleep_state']],
                          env=env['env'], capture_output=True, text=True, timeout=60)


def test_sleep_switches_ssd_off_and_wake_brings_it_back(sleep_env):
    state = sleep_env['state']
    r = run_script(sleep_env, 'sleep-enter.sh')
    assert r.returncode == 0, r.stdout + r.stderr
    assert 'SSD powered off' in r.stdout
    assert (state / 'power').read_text().strip() == 'off'
    assert not (state / 'mounted').exists()
    assert not any('hdparm' in c for c in (state / 'calls').read_text().splitlines())
    assert Path(sleep_env['env']['KJ_SLEEP_FLAG']).exists()

    r = run_script(sleep_env, 'sleep-exit.sh')
    assert r.returncode == 0, r.stdout + r.stderr
    assert 'SSD mounted' in r.stdout
    assert (state / 'power').read_text().strip() == 'on'
    assert (state / 'mounted').exists()
    assert (state / 'timer').exists()  # catalogue sync resumed
    assert not Path(sleep_env['env']['KJ_SLEEP_FLAG']).exists()


def test_without_hub_helper_sleep_just_unmounts_and_remounts(sleep_env, tmp_path):
    sleep_env['env']['KJBOX_SSD_CONF'] = str(tmp_path / 'no-hub.conf')
    state = sleep_env['state']
    r = run_script(sleep_env, 'sleep-enter.sh')
    assert r.returncode == 0, r.stdout + r.stderr
    assert 'unmounting only' in r.stdout
    assert not (state / 'mounted').exists()
    # no software power-off: the drive would vanish and never come back at wake
    assert not any(c.startswith('udisksctl') for c in (state / 'calls').read_text().splitlines())
    assert (state / 'power').read_text().strip() == 'on'  # never cut
    r = run_script(sleep_env, 'sleep-exit.sh')
    assert r.returncode == 0, r.stdout + r.stderr
    assert (state / 'mounted').exists()


def test_unmounted_ssd_is_left_alone_by_sleep(sleep_env):
    state = sleep_env['state']
    (state / 'mounted').unlink()
    assert run_script(sleep_env, 'sleep-enter.sh').returncode == 0
    assert run_script(sleep_env, 'sleep-exit.sh').returncode == 0
    assert not (state / 'mounted').exists()
    assert not any(c.startswith('uhubctl') for c in (state / 'calls').read_text().splitlines())


def test_sleep_waits_for_a_running_restart_then_powers_off(sleep_env):
    state = sleep_env['state']
    (state / 'lock_busy_once').touch()  # a restart holds the helper's lock
    r = run_script(sleep_env, 'sleep-enter.sh')
    assert r.returncode == 0, r.stdout + r.stderr
    assert 'SSD powered off' in r.stdout
    assert 'unmounting only' not in r.stdout
    assert (state / 'power').read_text().strip() == 'off'


def test_no_hub_busy_ssd_fails_sleep_entry(sleep_env, tmp_path):
    sleep_env['env']['KJBOX_SSD_CONF'] = str(tmp_path / 'no-hub.conf')
    state = sleep_env['state']
    (state / 'busy').touch()
    r = run_script(sleep_env, 'sleep-enter.sh')
    assert r.returncode == 1
    assert 'could not unmount the SSD' in r.stdout
    assert not Path(sleep_env['env']['KJ_SLEEP_FLAG']).exists()
