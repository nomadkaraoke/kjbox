"""E2E: variant versions in singer search (2026-12-08, PR 2 of the variant design).

Variants (short version, parody, live, …) stay available but are clearly
labelled and never the accidental pick: a variant right after its regular song
folds into an "Also:" line under it; tapping a fold item shows its own row.
"""
import json

from playwright.sync_api import expect

from tests.e2e.test_sing_compact_results import _login


def _kn(brand, vid):
    return {"source": "kn", "priority_class": "community", "priority_display": brand,
            "kn": {"brand_code": brand, "is_community": True,
                   "youtube_url": f"https://www.youtube.com/watch?v={vid}"}}


def _song(title, variant=None, base="katy perry|||last friday night", n=1, vid="aaaaaaaaaaa"):
    versions = [dict(_kn(f"B{i}", vid), variant=variant, variant_tags=[variant] if variant else [])
                for i in range(n)]
    return {"key": f"katy perry|||{title.lower()}", "artist": "Katy Perry", "title": title,
            "version_count": n, "in_library": False, "versions": versions,
            "variant": variant, "base_title_key": base, "foldable": bool(variant)}


PLAIN = _song("Last Friday Night", n=2)
SHORT = _song("Last Friday Night (Short Version)", "short", vid="bbbbbbbbbbb")
SIMLISH = _song("Last Friday Night (Simlish Version)", "parody", vid="ccccccccccc")


def _search(page, live_server, live_token, songs, query="last friday"):
    page.add_init_script("window.__SING_ARM_MS = 0;")
    _login(page, live_server, live_token)
    body = {"songs": songs, "make_requests_enabled": False, "simple_mode": False}
    page.route("**/sing/search?*", lambda r: r.fulfill(
        status=200, content_type="application/json", body=json.dumps(body)))
    page.evaluate("window.__sing_state.step = 'search'; window.__sing_render();")
    page.locator('input[type="search"]').fill(query)
    page.locator(".result-row").first.wait_for(state="visible")


def test_variants_fold_under_the_regular_song(page, live_server, live_token):
    _search(page, live_server, live_token, [PLAIN, SHORT, SIMLISH])
    expect(page.locator(".result-row")).to_have_count(1)
    also = page.locator('[data-testid="also-variants"]')
    expect(also).to_contain_text("Also:")
    expect(also.get_by_role("button", name="✂️ Short version")).to_be_visible()
    expect(also.get_by_role("button", name="🎭 Parody")).to_be_visible()


def test_tapping_a_fold_item_shows_its_own_labelled_row(page, live_server, live_token):
    _search(page, live_server, live_token, [PLAIN, SHORT, SIMLISH])
    page.locator('[data-testid="also-variants"]').get_by_role("button", name="✂️ Short version").click()
    expect(page.locator(".result-row")).to_have_count(2)
    short_row = page.locator(".result-row", has_text="(Short Version)")
    expect(short_row.locator('[data-testid="song-variant"]')).to_have_text("✂️ Short version")
    expect(page.locator('[data-testid="also-variants"]').get_by_role("button", name="🎭 Parody")).to_be_visible()


def test_variant_without_regular_sibling_shows_as_labelled_row(page, live_server, live_token):
    _search(page, live_server, live_token, [SIMLISH], query="simlish")
    row = page.locator(".result-row")
    expect(row).to_have_count(1)
    expect(row.locator('[data-testid="song-variant"]')).to_have_text("🎭 Parody")
    expect(page.locator('[data-testid="also-variants"]')).to_have_count(0)


def test_regular_row_has_no_variant_badge(page, live_server, live_token):
    _search(page, live_server, live_token, [PLAIN])
    expect(page.locator('.result-row [data-testid="song-variant"]')).to_have_count(0)


def test_version_card_shows_variant_badge(page, live_server, live_token):
    mixed = _song("Last Friday Night", n=1)
    mixed["versions"].append(dict(_kn("BLODGE", "ddddddddddd"), variant="parody", variant_tags=["parody"]))
    mixed["version_count"] = 2
    _search(page, live_server, live_token, [mixed], query="last friday night")
    row = page.locator(".result-row")
    row.locator(".sing-versions-toggle").click()
    expect(row.locator('.sing-version-card [data-testid="version-variant"]')).to_have_text("🎭 Parody")


def test_variant_not_marked_foldable_stays_a_row(page, live_server, live_token):
    """The server leaves a variant the query names ("…short") unmoved and not
    foldable: it must stay a visible, labelled row."""
    short = dict(SHORT, foldable=False)
    _search(page, live_server, live_token, [PLAIN, short], query="last friday night short")
    expect(page.locator(".result-row")).to_have_count(2)
    expect(page.locator('[data-testid="also-variants"]')).to_have_count(0)
