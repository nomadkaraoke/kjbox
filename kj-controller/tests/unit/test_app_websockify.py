"""websockify restart hygiene: a stale child from before a restart must not keep the port."""
import re
from unittest.mock import MagicMock

from app import _kill_stale_websockify


def test_kill_stale_websockify_pkills_only_websockify_on_that_port(monkeypatch):
    monkeypatch.setattr("app.time.sleep", lambda s: None)
    run = MagicMock()
    _kill_stale_websockify(6080, run=run)
    args = run.call_args[0][0]
    assert args[:2] == ["pkill", "-f"]
    pattern = re.compile(args[2])
    assert pattern.search("/venv/bin/python3 /venv/bin/websockify --cert c.pem --key k.pem 6080 localhost:5900")
    assert pattern.search("/venv/bin/python3 /venv/bin/websockify 127.0.0.1:6080 localhost:5900")
    assert not pattern.search("/venv/bin/python3 /venv/bin/websockify 16080 localhost:5900")
    assert not pattern.search("/usr/bin/x11vnc -rfbport 5900 -display :0")
