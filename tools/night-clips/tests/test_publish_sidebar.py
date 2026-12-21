"""Finding Instagram's "new post" control across its sidebar layouts (real Chromium, static HTML)."""
import pytest

from nightclips.publish import Publisher

DIALOG = "<div role=dialog>Create new post<br>Drag photos and videos here</div>"
OPEN = f"document.body.insertAdjacentHTML('beforeend', `{DIALOG}`)"
SVG = '<svg aria-label="{0}" width=20 height=20><title>{0}</title></svg>'


def link(label, onclick="", href="#"):
    return f'<a role=link href="{href}" onclick="{onclick};return false">{SVG.format(label)}</a>'


# Dec 2026: Post / Live video / Ad are sidebar links of their own.
FLAT = link("Home", href="/") + link("Post", "window.clicks=(window.clicks||0)+1;openDlg()") + link("Live video")
# Before: Create opens a submenu that holds Post.
SUBMENU = link("Home", href="/") + link("New post", "showMenu()") + "<div id=m></div>"
# Oldest: Create opens the dialog directly.
DIRECT = link("Home", href="/") + link("New post", "openDlg()")
# The flat sidebar when Instagram is slow to open the dialog.
SLOW = link("Post", "window.clicks=(window.clicks||0)+1;setTimeout(openDlg,4500)")
LOGGED_OUT = "<form><input name=username><input name=password type=password></form>"


def html(body):
    menu = link("Post", "openDlg()").replace("`", "")
    return (f"<body>{body}<template id=t>{menu}</template><script>function openDlg(){{{OPEN}}}"
            "function showMenu(){m.innerHTML=t.innerHTML}</script></body>")


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch()
        except sync_api.Error as e:
            if "Executable doesn't exist" in str(e):
                pytest.skip("Playwright Chromium isn't installed")
            raise
        yield b
        b.close()


@pytest.fixture
def publisher(browser, tmp_path):
    page = browser.new_page()
    yield Publisher(page, tmp_path)
    page.close()


@pytest.mark.parametrize("layout", [FLAT, SUBMENU, DIRECT], ids=["flat-sidebar", "create-submenu", "create-direct"])
def test_detects_login_and_opens_the_post_dialog(publisher, layout):
    publisher.page.set_content(html(layout))
    assert publisher.is_logged_in()
    publisher.open_new_post()
    assert publisher.page.get_by_role("dialog").count() == 1


@pytest.mark.parametrize("layout", [FLAT, SLOW], ids=["fast", "slow-dialog"])
def test_flat_sidebar_clicks_post_only_once(publisher, layout):
    publisher.page.set_content(html(layout))
    publisher.open_new_post()
    assert publisher.page.evaluate("window.clicks") == 1


def test_login_form_is_not_logged_in(publisher):
    publisher.page.set_content(html(LOGGED_OUT))
    assert not publisher.is_logged_in()
