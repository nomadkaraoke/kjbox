"""ensure_chromium: installs Playwright's Chromium at startup and never crashes the tool."""
import subprocess

from nightclips import cli


def _fake_run(stdout="", rc=0, exc=None):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if exc:
            raise exc
        return subprocess.CompletedProcess(cmd, rc, stdout, "")
    return run, calls


def test_runs_playwright_install_chromium(monkeypatch, capsys):
    run, calls = _fake_run(stdout="Chromium downloaded to /x")
    monkeypatch.setattr(cli.subprocess, "run", run)
    cli.ensure_chromium()
    assert calls[0][-3:] == ["playwright", "install", "chromium"]
    assert "Installed Playwright's Chromium" in capsys.readouterr().out


def test_quiet_when_already_installed(monkeypatch, capsys):
    run, _ = _fake_run(stdout="")
    monkeypatch.setattr(cli.subprocess, "run", run)
    cli.ensure_chromium()
    assert capsys.readouterr().out == ""


def test_failure_tells_how_to_fix(monkeypatch, capsys):
    run, _ = _fake_run(stdout="network down", rc=1)
    monkeypatch.setattr(cli.subprocess, "run", run)
    cli.ensure_chromium()
    assert "uv run playwright install chromium" in capsys.readouterr().out


def test_timeout_does_not_raise(monkeypatch, capsys):
    run, _ = _fake_run(exc=subprocess.TimeoutExpired("playwright", 900))
    monkeypatch.setattr(cli.subprocess, "run", run)
    cli.ensure_chromium()
    assert "uv run playwright install chromium" in capsys.readouterr().out
