"""E2E: the KJ's Restart SSD button (banner + System panel), driven by
/status.ssd_power (2026-12-12)."""

import json

from playwright.sync_api import expect

ALERT = {"mount": "/mnt/Nomad4TBOne", "since": 1797090974, "recovery": "failed",
         "message": "SSD disconnected (Nomad4TBOne): the automatic restart didn't fix it, "
                    "unplug and replug it now!"}


def _patch_status(page, ssd_power, alert):
    def handle(route):
        resp = route.fetch()
        data = resp.json()
        data["ssd_power"] = ssd_power
        data["external_media_alert"] = alert
        route.fulfill(response=resp, body=json.dumps(data))
    page.route("**/status", handle)


def test_restart_button_on_banner_after_auto_restart_gave_up(app_page):
    page = app_page
    _patch_status(page, {"state": "failed", "manual": False, "last_finished": 1797091000, "last_ok": False,
                         "last_result": "ssd-power-cycle: RESULT failed: drive did not come back within 60s (replug it)"},
                  ALERT)
    posted = []

    def restart(route):
        posted.append(route.request.method)
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"started": True, "ssd_power": {"state": "running", "manual": True, "last_ok": None,
                                                                     "last_finished": None, "last_result": ""}}))
    page.route("**/system/ssd-restart", restart)

    btn = page.locator("#ssd-alert-restart")
    expect(btn).to_be_visible(timeout=6000)
    expect(page.locator("#ssd-alert-msg")).to_contain_text("unplug and replug")
    btn.click()
    expect(btn).to_contain_text("Confirm?")
    assert posted == []  # first click only arms it
    btn.click()
    page.wait_for_function("() => document.querySelector('#ssd-restart-btn').textContent.includes('Restarting')")
    assert posted == ["POST"]
    expect(page.locator("#ssd-power-status")).to_contain_text("back in about 30 seconds")


def test_system_panel_shows_last_failure_reason(app_page):
    page = app_page
    _patch_status(page, {"state": "failed", "manual": True, "last_finished": 1797091000, "last_ok": False,
                         "last_result": "ssd-power-cycle: RESULT failed: drive is back but /mnt/x would not mount"},
                  None)
    status = page.locator("#ssd-power-status")
    page.wait_for_function("() => document.querySelector('#ssd-power-section').style.display !== 'none'", timeout=6000)
    expect(status).to_have_text("Last restart failed: drive is back but /mnt/x would not mount")
    expect(page.locator("#ssd-alert-restart")).to_be_hidden()  # no alert, no banner button


def test_no_hub_hides_everything(app_page):
    page = app_page
    _patch_status(page, None, ALERT)
    expect(page.locator("#ssd-alert-banner")).to_be_visible(timeout=6000)
    expect(page.locator("#ssd-alert-restart")).to_be_hidden()
    assert page.evaluate("document.querySelector('#ssd-power-section').style.display") == "none"
