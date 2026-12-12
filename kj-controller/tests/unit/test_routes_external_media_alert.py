"""Routes: external_media_alert in /status (SSD-disconnect banner)."""

import os


def test_status_external_media_alert_none_by_default(flask_app, flask_test_client):
    resp = flask_test_client.get('/status')
    assert resp.status_code == 200
    assert resp.get_json()['external_media_alert'] is None


def test_status_surfaces_monitor_alert(flask_app, flask_test_client, tmp_path):
    # A test-owned, definitely-nonexistent path — not a real device path — so
    # this can't accidentally pass on a machine where that path happens to
    # exist (e.g. if tests ever ran on NomadPC itself).
    missing = str(tmp_path / "not-mounted")
    flask_app.external_media_monitor.config['external_media_mount'] = missing
    flask_app.external_media_monitor.check_once()
    flask_app.external_media_monitor.check_once()  # cross FAILURE_THRESHOLD

    data = flask_test_client.get('/status').get_json()
    alert = data['external_media_alert']
    assert alert is not None
    assert alert['mount'] == missing
    assert 'unplug and replug' in alert['message']


def test_status_clears_alert_once_mount_recovers(flask_app, flask_test_client, tmp_path, monkeypatch):
    mon = flask_app.external_media_monitor
    missing = str(tmp_path / "not-mounted")
    mon.config['external_media_mount'] = missing
    mon.check_once()
    mon.check_once()
    assert flask_test_client.get('/status').get_json()['external_media_alert'] is not None

    # tmp_path is a real, readable directory but not an actual mount point —
    # simulate the "genuinely mounted and responding" case for recovery.
    monkeypatch.setattr(os.path, "ismount", lambda p: True)
    mon.config['external_media_mount'] = str(tmp_path)
    mon.check_once()
    assert flask_test_client.get('/status').get_json()['external_media_alert'] is None


class _FakeCycler:
    def __init__(self, available=True, result=(True, None)):
        self.available = available
        self.result = result
        self.calls = 0

    def status(self):
        return {'state': 'running' if self.calls else 'idle', 'attempts': 0,
                'manual': bool(self.calls), 'last_finished': None, 'last_ok': None, 'last_result': ''}

    @property
    def state(self):
        return self.status()['state']

    def manual_start(self):
        self.calls += 1
        return self.result

    def gave_up(self):
        return False


def test_status_ssd_power_null_without_hub(flask_app, flask_test_client):
    flask_app.external_media_monitor.power_cycler = _FakeCycler(available=False)
    assert flask_test_client.get('/status').get_json()['ssd_power'] is None


def test_ssd_restart_starts_power_cycle(flask_app, flask_test_client):
    cycler = _FakeCycler()
    flask_app.external_media_monitor.power_cycler = cycler
    assert flask_test_client.get('/status').get_json()['ssd_power']['state'] == 'idle'
    resp = flask_test_client.post('/system/ssd-restart')
    assert resp.status_code == 200
    body = resp.get_json()
    assert body['started'] is True and body['ssd_power']['state'] == 'running'
    assert cycler.calls == 1


def test_ssd_restart_refused_while_running(flask_app, flask_test_client):
    flask_app.external_media_monitor.power_cycler = _FakeCycler(result=(False, 'running'))
    resp = flask_test_client.post('/system/ssd-restart')
    assert resp.status_code == 409 and resp.get_json()['error'] == 'running'


def test_ssd_restart_unavailable_without_monitor(flask_app, flask_test_client):
    flask_app.external_media_monitor = None
    resp = flask_test_client.post('/system/ssd-restart')
    assert resp.status_code == 409 and resp.get_json()['error'] == 'unavailable'


def test_ssd_restart_blocked_in_sleep_mode(flask_app, flask_test_client, monkeypatch):
    cycler = _FakeCycler()
    flask_app.external_media_monitor.power_cycler = cycler
    monkeypatch.setattr(flask_app.sleep_manager, 'is_sleeping', lambda: True)
    resp = flask_test_client.post('/system/ssd-restart')
    assert resp.status_code == 409 and cycler.calls == 0



def test_ssd_restart_blocked_while_sleep_is_entering(flask_app, flask_test_client):
    cycler = _FakeCycler()
    flask_app.external_media_monitor.power_cycler = cycler
    flask_app.sleep_manager._entering = True
    try:
        resp = flask_test_client.post('/system/ssd-restart')
    finally:
        flask_app.sleep_manager._entering = False
    assert resp.status_code == 409 and resp.get_json()['error'] == 'sleep_mode'
    assert cycler.calls == 0
