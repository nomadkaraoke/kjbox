"""E2E: KJ-side variant badges (KN panel song header + version rows)."""
from playwright.sync_api import expect

GROUPS = [{
    "artist": "Katy Perry", "title": "Last Friday Night (Simlish Version)", "variant": "parody",
    "versions": [
        {"source": "kn", "priority_rank": 1006, "priority_class": "community", "variant": "parody",
         "variant_tags": ["parody"],
         "kn": {"brand_name": "BLODGE", "brand_code": "BLODGE",
                "youtube_url": "https://www.youtube.com/watch?v=nfQpjCO9dbY", "is_community": True}},
    ],
}, {
    "artist": "Katy Perry", "title": "Last Friday Night", "variant": None,
    "versions": [
        {"source": "kn", "priority_rank": 100, "priority_class": "community", "variant": None,
         "variant_tags": [],
         "kn": {"brand_name": "CC Karaoke", "brand_code": "CC",
                "youtube_url": "https://www.youtube.com/watch?v=abcdefghijk", "is_community": True}},
    ],
}]


def test_kn_panel_shows_variant_badges(app_page):
    errors = []
    app_page.on("pageerror", lambda e: errors.append(str(e)))
    app_page.evaluate("(groups) => renderKNResults(groups)", GROUPS)
    assert errors == []
    headers = app_page.locator(".kn-song-header")
    expect(headers.nth(0).locator(".kj-variant-badge")).to_have_text("🎭 Parody")
    expect(headers.nth(1).locator(".kj-variant-badge")).to_have_count(0)
    expect(app_page.locator(".kn-track .kj-variant-badge").first).to_have_text("🎭 Parody")
