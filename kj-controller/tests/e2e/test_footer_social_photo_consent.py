"""E2E: footer social links + singer social-media photo consent (v0.112.0).

Singer side: icon row in the event footer, the consent question on My songs
(its answer is sent with each request), and the change control there. KJ side: the
📷 marker beside names in the rotation and its click-to-cycle.
"""

import json

from playwright.sync_api import expect


def _login(page, live_server, live_token, name="Alice", consent=""):
    page.goto(f"{live_server}/sing/?t={live_token}")
    expect(page.locator("#sing-root")).to_be_visible()
    page.evaluate("(n) => localStorage.setItem('sing_name', n)", name)
    page.evaluate("(c) => localStorage.setItem('sing_photo_consent', c)", consent)
    page.evaluate("localStorage.setItem('sing_phone', '')")


def _event_info(page, **extra):
    body = {"kj_name": "", "footer_message": "", "notices": [], "social": {},
            "ask_photo_consent": False, **extra}
    page.route("**/sing/event-info*", lambda r: r.fulfill(
        status=200, content_type="application/json", body=json.dumps(body)))


def _send(page):
    """Send a song the way a search-row Request does (no confirm step)."""
    page.wait_for_function("!!window.__sing_state")
    page.evaluate("""
        window.__sing_state.name = 'Alice';
        window.__sing_state.selected = {
            song_artist: 'Oasis', song_title: 'Wonderwall', label: 'Wonderwall',
            source_type: 'youtube', source_ref: 'https://www.youtube.com/watch?v=abc',
        };
        window.__sing_send();
    """)
    page.wait_for_function("window.__sing_state.step === 'done'")


class TestFooterSocialLinks:
    def test_icons_render_in_order_with_safe_hrefs(self, page, live_server, live_token):
        _event_info(page, social={
            "email": "andrew@nomadkaraoke.com",
            "instagram": "https://www.instagram.com/nomadkaraoke",
            "website": "https://nomadkaraoke.com",
            "facebook": "javascript:alert(1)",   # never trusted, even from the server
        })
        _login(page, live_server, live_token)
        page.reload()
        social = page.locator('[data-testid="footer-social"]')
        expect(social).to_be_visible()
        expect(social).to_contain_text("Follow us")
        links = social.locator("a.sing-social-link")
        expect(links).to_have_count(3)
        assert links.evaluate_all("as => as.map(a => a.dataset.social)") == \
            ["instagram", "website", "email"]
        insta = social.locator('[data-social="instagram"]')
        expect(insta).to_have_attribute("href", "https://www.instagram.com/nomadkaraoke")
        expect(insta).to_have_attribute("target", "_blank")
        expect(insta).to_have_attribute("rel", "noopener noreferrer")
        expect(insta.locator("svg path")).to_have_count(1)
        expect(social.locator('[data-social="email"]')).to_have_attribute(
            "href", "mailto:andrew@nomadkaraoke.com")

    def test_follow_us_left_contact_us_right_with_text_or_call(self, page, live_server, live_token):
        _event_info(page, social={
            "instagram": "https://www.instagram.com/nomadkaraoke",
            "email": "andrew@nomadkaraoke.com",
            "phone": "+1 (803) 636-3267",
        })
        _login(page, live_server, live_token)
        page.reload()
        follow = page.locator('[data-testid="footer-follow"]')
        contact = page.locator('[data-testid="footer-contact"]')
        expect(follow).to_contain_text("Follow us")
        expect(contact).to_contain_text("Contact us")
        assert follow.bounding_box()["x"] < contact.bounding_box()["x"]   # side by side
        expect(follow.locator('[data-social="instagram"]')).to_be_visible()
        expect(contact.locator('[data-social="email"]')).to_be_visible()
        panel = page.locator('[data-testid="footer-phone-panel"]')
        expect(panel).to_be_hidden()
        contact.locator('[data-social="phone"]').click()
        expect(panel).to_be_visible()
        expect(panel).to_contain_text("+1 (803) 636-3267")
        expect(page.locator('[data-testid="footer-phone-text"]')).to_have_attribute("href", "sms:+18036363267")
        expect(page.locator('[data-testid="footer-phone-call"]')).to_have_attribute("href", "tel:+18036363267")

    def test_custom_and_reworded_notices(self, page, live_server, live_token):
        _event_info(page, notices=["c-pizza", "water", "wifi"], notice_defs={
            "c-pizza": {"icon": "🍕", "text": "Pizza at 10!"},
            "water": {"icon": "", "text": "Water is on the house — ask the bar."},
            "wifi": {"icon": "🛜", "text": ""},
        })
        _login(page, live_server, live_token)
        page.reload()
        notices = page.locator(".sing-notice")
        expect(notices).to_have_count(3)
        expect(notices.nth(0)).to_have_text("🍕 Pizza at 10!")
        expect(notices.nth(1)).to_have_text("💧 Water is on the house — ask the bar.")
        expect(notices.nth(2)).to_have_text("🛜 Free wifi — ask the host for the password.")

    def test_footer_shows_with_only_social_links(self, page, live_server, live_token):
        _event_info(page, social={"website": "https://nomadkaraoke.com"})
        _login(page, live_server, live_token)
        page.reload()
        expect(page.locator("#sing-event-footer")).to_be_visible()
        expect(page.locator(".sing-notice")).to_have_count(0)


def _fake_submit(page, sent, rid=7):
    def on_submit(route):
        sent.update(json.loads(route.request.post_data))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(
            {"request": {"id": rid, "status": "pending", "edit_token": f"t{rid}",
                         "singer_name": "Alice", "song_artist": "Oasis",
                         "song_title": "Wonderwall"}, "auto_approved": False}))
    page.route("**/sing/submit*", on_submit)


class TestSendConsent:
    """Request sends straight away, so the one-time photo question is asked on
    My songs (its section stays open until answered) and the saved answer rides
    along with every later request."""

    def test_saved_choice_rides_along(self, page, live_server, live_token):
        _event_info(page, ask_photo_consent=True)
        sent = {}
        _fake_submit(page, sent)
        _login(page, live_server, live_token, consent="no")
        page.reload()
        _send(page)
        assert sent["photo_consent"] == "no"

    def test_unanswered_is_asked_on_my_songs(self, page, live_server, live_token):
        _event_info(page, ask_photo_consent=True)
        sent = {}
        _fake_submit(page, sent)
        _login(page, live_server, live_token)
        page.reload()
        _send(page)
        assert "photo_consent" not in sent
        picker = page.locator('#push-optin [data-testid="photo-consent"]')
        expect(picker).to_be_visible()
        expect(picker).to_contain_text("social media")

    def test_not_sent_when_host_has_it_off(self, page, live_server, live_token):
        _event_info(page, ask_photo_consent=False)
        sent = {}
        _fake_submit(page, sent, rid=8)
        _login(page, live_server, live_token, consent="yes")
        page.reload()
        _send(page)
        expect(page.locator('[data-testid="photo-consent"]')).to_have_count(0)
        assert "photo_consent" not in sent


class TestMySongsConsent:
    def test_change_posts_owned_items(self, page, live_server, live_token):
        _event_info(page, ask_photo_consent=True)
        posted = {}

        def on_consent(route):
            posted.update(json.loads(route.request.post_data))
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"success": True, "updated": 1}))
        page.route("**/sing/photo-consent*", on_consent)
        page.route("**/sing/my-requests*", lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "now_playing": {"now_singing": None, "up_next": None, "queued_count": 0},
                "requests": []})))
        _login(page, live_server, live_token, consent="yes")
        page.reload()
        page.wait_for_function("!!window.__sing_state")
        page.evaluate("""(t) => localStorage.setItem('sing_my_request_ids', JSON.stringify(
            {token: t, ids: [1], tokens: {'1': 'tok1'}}))""", live_token)
        page.evaluate("window.__sing_state.step = 'done'; window.__sing_render();")
        # Already answered → the section starts collapsed; expand it.
        page.locator('[data-testid="pref-toggle-photo"]').click()
        picker = page.locator('#push-optin [data-testid="photo-consent"]')
        expect(picker).to_be_visible()
        expect(picker.locator('[data-testid="photo-consent-yes"]')).to_have_attribute("aria-pressed", "true")
        # Both choices fit inside the picker (the .push-optin 240px button
        # min-width used to push "Please don't" out of the card).
        assert page.evaluate("""() => {
            const box = document.querySelector('#push-optin [data-testid="photo-consent"]')
                .getBoundingClientRect();
            return [...document.querySelectorAll('#push-optin .photo-consent-btn')]
                .every((b) => b.getBoundingClientRect().right <= box.right + 0.5);
        }""")
        picker.locator('[data-testid="photo-consent-no"]').click()
        expect(picker.locator(".photo-consent-saved")).to_contain_text("Saved")
        device_id = page.evaluate("localStorage.getItem('sing_device_id')")
        assert device_id
        assert posted == {"consent": "no", "device_id": device_id,
                          "items": [{"id": 1, "edit_token": "tok1"}]}
        assert page.evaluate("localStorage.getItem('sing_photo_consent')") == "no"


    def test_rapid_taps_send_at_most_one_save(self, page, live_server, live_token):
        """2026-09-24: a singer tapped the consent buttons 11 times in 10 s,
        every tap POSTed, and 6 came back 429. While a save is in flight both
        buttons are disabled, and re-tapping the current answer sends nothing."""
        _event_info(page, ask_photo_consent=True)
        posts = []

        def on_consent(route):
            posts.append(json.loads(route.request.post_data))
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"success": True, "updated": 1}))
        page.route("**/sing/photo-consent*", on_consent)
        page.route("**/sing/my-requests*", lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "now_playing": {"now_singing": None, "up_next": None, "queued_count": 0},
                "requests": []})))
        _login(page, live_server, live_token, consent="yes")
        page.reload()
        page.wait_for_function("!!window.__sing_state")
        page.evaluate("window.__sing_state.step = 'done'; window.__sing_render();")
        # Already answered → the section starts collapsed; expand it.
        page.locator('[data-testid="pref-toggle-photo"]').click()
        picker = page.locator('#push-optin [data-testid="photo-consent"]')
        expect(picker).to_be_visible()
        # Re-tapping the saved answer is a no-op on the wire.
        picker.locator('[data-testid="photo-consent-yes"]').click()
        expect(picker.locator(".photo-consent-saved")).to_contain_text("Saved")
        assert posts == []
        # A burst of taps in one tick: only the first reaches the server.
        page.evaluate("""() => {
            const q = (v) => document.querySelector(
                `#push-optin [data-testid="photo-consent-${v}"]`);
            for (let i = 0; i < 5; i++) { q("no").click(); q("yes").click(); }
        }""")
        expect(picker.locator('[data-testid="photo-consent-no"]')).to_be_enabled()
        expect(picker.locator('[data-testid="photo-consent-no"]')).to_have_attribute("aria-pressed", "true")
        assert [p["consent"] for p in posts] == ["no"]


def _entry(eid, singer, consent, singers=None):
    return {"id": eid, "singer": singer, "song_artist": "Song", "status": "Waiting",
            "position": eid, "songs_sung": 1, "wait_minutes": 5,
            "singers_json": json.dumps(singers) if singers else None,
            "photo_consent": consent}


class TestKjRotationMarker:
    def test_markers_reflect_consent_and_click_cycles(self, app_page):
        page = app_page
        posted = []

        def on_post(route):
            posted.append(json.loads(route.request.post_data))
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"success": True}))
        page.route("**/rotation/singer/photo-consent", on_post)
        page.evaluate("""(entries) => renderRotation(entries)""", [
            _entry(1, "Lindsay", {"Lindsay": "yes"}),
            _entry(2, "Celine", {"Celine": "no"}),
            _entry(3, "Bevbot", {"Bevbot": None}),
            _entry(4, "A & B", {"A": "no", "B": None}, singers=["A", "B"]),
        ])
        rows = page.locator("#rotation-list .rotation-entry")
        expect(rows.nth(0).locator(".rotation-photo-consent")).to_have_attribute("data-consent", "yes")
        expect(rows.nth(1).locator(".rotation-photo-consent")).to_have_attribute("data-consent", "no")
        expect(rows.nth(2).locator(".rotation-photo-consent")).to_have_attribute("data-consent", "unknown")
        # Duet rows get one marker per singer pill.
        expect(rows.nth(3).locator(".rotation-photo-consent")).to_have_count(2)
        assert "does NOT want" in rows.nth(1).locator(".rotation-photo-consent").get_attribute("title")

        # Unknown = no consent, but drawn distinctly: a "?" badge, not the
        # strike-through that marks an explicit "no".
        assert "assume NO photos" in rows.nth(2).locator(".rotation-photo-consent").get_attribute("title")
        after = """el => getComputedStyle(el, '::after').content"""
        assert rows.nth(2).locator(".rotation-photo-consent").evaluate(after) == '"?"'
        assert rows.nth(1).locator(".rotation-photo-consent").evaluate(after) == '""'
        # Click opens a menu (night-wide OK/no, or this song only).
        # The stubbed response carries no entries, so rows don't re-render.
        def pick(row, label):
            rows.nth(row).locator(".rotation-photo-consent").click()
            page.locator(".photo-consent-menu button", has_text=label).click()
        pick(0, "No photos all night")
        pick(1, "OK all night")
        pick(2, "OK all night")
        for _ in range(50):
            if len(posted) >= 3:
                break
            page.wait_for_timeout(50)
        assert posted == [
            {"singer": "Lindsay", "consent": "no"},
            {"singer": "Celine", "consent": "yes"},
            {"singer": "Bevbot", "consent": "yes"},
        ]


class TestPushSubscribeHonesty:
    """2026-09-24: a phone-less singer's /push/subscribe got 400 six times, but
    the client ignored the status and kept saying notifications were on."""

    def _setup(self, page, live_server, live_token, status):
        # Headless Chromium reports "denied" even after grant_permissions, and
        # has no push service — stub both so the real client path runs.
        page.add_init_script("""
            Object.defineProperty(Notification, 'permission', { get: () => 'granted' });
            Object.defineProperty(PushManager.prototype, 'getSubscription', {
              value: async () => ({ toJSON: () => ({
                endpoint: 'https://push.example/x', keys: { p256dh: 'p', auth: 'a' } }) }),
            });
            if (!document.querySelector('meta[name=vapid-public-key]')) {
              document.addEventListener('DOMContentLoaded', () => {
                const m = document.createElement('meta');
                m.name = 'vapid-public-key'; m.content = 'AAAA';
                document.head.appendChild(m);
              });
            }
        """)
        posts = []

        def on_sub(route):
            posts.append(json.loads(route.request.post_data))
            route.fulfill(status=status, content_type="application/json",
                          body=json.dumps({"error": "missing fields"}) if status >= 400 else "")
        page.route("**/sing/push/subscribe*", on_sub)
        page.route("**/sing/my-requests*", lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "now_playing": {"now_singing": None, "up_next": None, "queued_count": 0},
                "requests": []})))
        _login(page, live_server, live_token, name="Jasssss")
        page.reload()
        page.wait_for_function("!!window.__sing_state")
        page.evaluate("window.__sing_state.step = 'done'; window.__sing_render();")
        return posts

    def test_rejected_subscription_is_not_reported_as_on(self, page, live_server, live_token):
        posts = self._setup(page, live_server, live_token, status=400)
        expect(page.locator('[data-testid="notify-browser-failed"]')).to_be_visible()
        expect(page.locator(".notify-summary")).not_to_contain_text("pop-up on this device")
        assert posts and posts[0]["phone"] == "" and posts[0]["device_id"]

    def test_accepted_subscription_shows_on(self, page, live_server, live_token):
        posts = self._setup(page, live_server, live_token, status=204)
        # Pop-ups on = set up → the section collapses to a toggle showing it.
        toggle = page.locator('[data-testid="pref-toggle-notify"]')
        expect(toggle).to_contain_text("Pop-up on this device")
        toggle.click()
        expect(page.locator("#push-optin .notify-on")).to_be_visible()
        expect(page.locator(".notify-summary")).to_contain_text("pop-up on this device")
        expect(page.locator('[data-testid="notify-browser-failed"]')).to_have_count(0)
        assert posts


class TestPreferenceSections:
    """My songs: "Notification settings" + "Social media settings" are
    open until set up, then collapse to side-by-side toggles."""

    def _done(self, page, live_server, live_token, consent):
        _event_info(page, ask_photo_consent=True)
        page.route("**/sing/my-requests*", lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "now_playing": {"now_singing": None, "up_next": None, "queued_count": 0},
                "requests": []})))
        _login(page, live_server, live_token, consent=consent)
        page.reload()
        page.wait_for_function("!!window.__sing_state")
        page.evaluate("window.__sing_state.step = 'done'; window.__sing_render();")

    def test_new_singer_sees_both_sections_open(self, page, live_server, live_token):
        page.add_init_script("localStorage.removeItem('sing_phone')")
        self._done(page, live_server, live_token, consent="")
        expect(page.locator('[data-testid="pref-box-notify"]')).to_be_visible()
        expect(page.locator('[data-testid="pref-box-photo"]')).to_be_visible()
        expect(page.locator('[data-testid="pref-toggle-photo"]')).to_have_count(0)
        # Nothing set up yet → no "Hide" (it's what they still need to do).
        expect(page.locator('[data-testid="pref-hide-photo"]')).to_have_count(0)

    def test_answered_consent_collapses_and_toggles(self, page, live_server, live_token):
        self._done(page, live_server, live_token, consent="no")
        toggle = page.locator('[data-testid="pref-toggle-photo"]')
        expect(toggle).to_contain_text("No photos")
        expect(page.locator('[data-testid="pref-box-photo"]')).to_have_count(0)
        toggle.click()
        expect(page.locator('[data-testid="pref-box-photo"]')).to_be_visible()
        page.locator('[data-testid="pref-hide-photo"]').click()
        expect(page.locator('[data-testid="pref-box-photo"]')).to_have_count(0)
        expect(page.locator('[data-testid="pref-toggle-photo"]')).to_be_visible()

    def test_regular_sees_two_side_by_side_toggles(self, page, live_server, live_token):
        # A texting number on file = a notification method is on.
        page.add_init_script("localStorage.setItem('sing_phone', '+15555550123')")
        self._done(page, live_server, live_token, consent="yes")
        notify = page.locator('[data-testid="pref-toggle-notify"]')
        photo = page.locator('[data-testid="pref-toggle-photo"]')
        expect(notify).to_be_visible()
        expect(photo).to_be_visible()
        expect(page.locator('[data-testid="pref-box-notify"]')).to_have_count(0)
        a, b = notify.bounding_box(), photo.bounding_box()
        assert abs(a["y"] - b["y"]) < 2 and b["x"] > a["x"]   # one row
        notify.click()
        expect(page.locator('[data-testid="pref-box-notify"]')).to_contain_text("+15555550123")

    def test_singers_panel_sets_consent_for_done_singer(self, app_page):
        """Ky and Mj (2026-12-17) answered after their last song, when neither
        had a rotation row left to carry the marker."""
        page = app_page
        posted = []

        def stats(ky=None):
            return [{"name": n, "status": "done", "entries_sung": 1, "entries_waiting": 0,
                     "last_sang_minutes": 1, "entries": [], "photo_consent": c}
                    for n, c in (("Mj", "no"), ("Ky", ky))]

        def on_post(route):
            posted.append(json.loads(route.request.post_data))
            route.fulfill(status=200, content_type="application/json", body=json.dumps(
                {"success": True, "entries": [], "singer_stats": stats("yes")}))
        page.route("**/rotation/singer/photo-consent", on_post)
        # Hold off the poll so it can't replace the stubbed singers.
        page.route("**/rotation", lambda r: r.abort())
        page.evaluate("""(s) => { localStorage.setItem('kj-singers-done-collapsed', '0');
                                  renderSingerStats(s); }""", stats())
        mj = page.locator(".singer-stats-row", has_text="Mj").locator(".rotation-photo-consent")
        ky = page.locator(".singer-stats-row", has_text="Ky").locator(".rotation-photo-consent")
        expect(mj).to_have_attribute("data-consent", "no")
        expect(ky).to_have_attribute("data-consent", "unknown")
        ky.click()
        menu = page.locator(".photo-consent-menu")
        # No song on this row, so no per-song choices.
        expect(menu.locator("button")).to_have_text(
            ["OK all night", "No photos all night", "Film privately, don\u2019t post"])
        menu.locator("button", has_text="OK all night").click()
        expect(ky).to_have_attribute("data-consent", "yes")
        assert posted == [{"singer": "Ky", "consent": "yes"}]

    def test_film_privately_marks_the_singer(self, app_page):
        page = app_page
        posted = []

        def entries(mj):
            return [{"id": i, "position": i, "singer": n, "song_artist": "Creep - Radiohead",
                     "status": st, "photo_consent": {n: c}, "song_consent": {n: "yes"}}
                    for i, (n, st, c) in enumerate(
                        (("Mj", "Up Next", mj), ("Lexi H", "Waiting", "private")), 1)]

        def on_post(route):
            posted.append(json.loads(route.request.post_data))
            route.fulfill(status=200, content_type="application/json", body=json.dumps(
                {"success": True, "entries": entries("private"), "singer_stats": []}))
        page.route("**/rotation/singer/photo-consent", on_post)
        page.route("**/rotation", lambda r: r.abort())
        page.evaluate("(e) => { rotationData = e; renderRotation(e); }", entries("yes"))
        mj = page.locator('.rotation-entry[data-entry-id="1"] .rotation-photo-consent')
        mj.click()
        page.locator(".photo-consent-menu button", has_text="Film privately").click()
        expect(mj).to_have_attribute("data-consent", "private")
        expect(mj).to_contain_text("Film privately")
        assert posted == [{"singer": "Mj", "consent": "private"}]
        # Solid when up next, outline while waiting.
        lexi = page.locator('.rotation-entry[data-entry-id="2"] .rotation-photo-consent')
        expect(mj).to_have_css("background-color", "rgb(79, 195, 247)")
        expect(lexi).not_to_have_css("background-color", "rgb(79, 195, 247)")
        # A song-level yes can't apply, so the menu doesn't offer one.
        lexi.click()
        expect(page.locator(".photo-consent-menu button")).to_have_count(3)
