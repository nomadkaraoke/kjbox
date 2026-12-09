"""E2E: the KJ ⚠ variant chip on rotation rows (version_warning).

A linked YouTube video whose own title says it's a parody/short/live… version
shows a chip on its rotation row; clicking it shows what YouTube calls the
video and a "Pick another version" button that opens the re-link search.
"""
import json

import pytest

SIMLISH = {
    "kind": "parody", "kinds": ["parody"], "phrases": ["simlish"],
    "youtube_title": "Katy Perry - Last Friday Night (VR Karaoke Simlish version from Sims 4)",
    "channel": "Black Lodge Karaoke", "video_id": "nfQpjCO9dbY",
}


def _seed(live_app, singer, warning):
    store = live_app.rotation.store
    e = live_app.rotation.add_entry(singer, "Last Friday Night - Katy Perry")
    store.link_file(e["id"], "/tmp/does-not-matter.mp4",
                    version_warning=warning if warning is None else
                    (warning if isinstance(warning, str) else json.dumps(warning)))
    return e["id"]


def _row(page, singer):
    row = page.locator(".rotation-entry", has=page.locator(".rotation-name", has_text=singer)).first
    row.wait_for(state="visible")
    return row


@pytest.fixture
def seeded(live_app):
    ids = [
        _seed(live_app, "VWParody", SIMLISH),
        _seed(live_app, "VWClean", None),
        _seed(live_app, "VWBroken", "{not json"),
    ]
    yield
    for i in ids:
        live_app.rotation.delete_entry(i)


def test_chip_shows_kind_label(seeded, app_page):
    chip = _row(app_page, "VWParody").locator(".rotation-version-warning")
    assert chip.text_content().strip() == "⚠ Parody?"


def test_chip_is_a_keyboard_operable_button(seeded, app_page):
    chip = _row(app_page, "VWParody").get_by_role("button", name="⚠ Parody?")
    chip.focus()
    app_page.keyboard.press("Enter")
    app_page.locator("#version-warning-panel").wait_for(state="visible")


def test_no_chip_without_warning(seeded, app_page):
    assert _row(app_page, "VWClean").locator(".rotation-version-warning").count() == 0


def test_no_chip_for_malformed_warning(seeded, app_page):
    assert _row(app_page, "VWBroken").locator(".rotation-version-warning").count() == 0


def test_click_shows_youtube_title_and_pick_another(seeded, app_page):
    page = app_page
    _row(page, "VWParody").locator(".rotation-version-warning").click()
    panel = page.locator("#version-warning-panel")
    panel.wait_for(state="visible")
    text = panel.text_content()
    assert 'YouTube calls this video: "Katy Perry - Last Friday Night (VR Karaoke Simlish version from Sims 4)"' in text
    assert "(Black Lodge Karaoke)" in text
    panel.get_by_role("button", name="Pick another version").click()
    assert page.locator("#rotation-link-banner").is_visible()
    assert page.locator("#rotation-song").input_value() == "Last Friday Night - Katy Perry"
    assert not panel.is_visible()
