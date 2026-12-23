"""Tests for relay_server/downloads.py and the hosting settings: the Get Relay page, the install scripts and
the package. See planning/plan/tests/test_downloads.md. No database needed: these routes never touch it."""

import httpx
import pytest

from relay_server import main
from relay_server.config import Settings

GOOD = "postgresql://user:pw@db.example:5432/postgres?sslmode=require"
WHEEL = "relay-0.1.0-py3-none-any.whl"


def settings(downloads=None, **more):
    extra = {"RELAY_DOWNLOADS": str(downloads)} if downloads else {}
    return Settings(_env_file=None, DATABASE_URL=GOOD, RELAY_DEV_MODE=True, **extra, **more)


@pytest.fixture
def offered(tmp_path):
    folder = tmp_path / "downloads"
    folder.mkdir()
    (folder / WHEEL).write_bytes(b"pretend wheel")
    (folder / "secret.txt").write_text("not for download")
    return folder


def client(s):
    # No lifespan: the app never connects to a database for these routes.
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.create_app(s)), base_url="http://test")


async def test_the_old_install_address_leads_to_the_front_page(offered):
    async with client(settings(offered)) as http:
        reply = await http.get("/get")
    assert reply.status_code == 307 and reply.headers["location"] == "/"


async def test_get_page_shows_both_commands(offered):
    async with client(settings(offered)) as http:
        page = (await http.get("/")).text
    assert "irm http://test/install.ps1 | iex" in page
    assert "curl -fsSL http://test/install.sh | sh" in page
    assert "__SERVER__" not in page


async def test_scripts_name_this_server_and_the_package(offered):
    async with client(settings(offered, FLY_APP_NAME="relay-team")) as http:
        windows = (await http.get("/install.ps1")).text
        unix = (await http.get("/install.sh")).text
    for script in (windows, unix):
        assert "https://relay-team.fly.dev" in script and WHEEL in script
        assert "__SERVER__" not in script and "__PACKAGE__" not in script
        assert "relay use-server" in script
    assert "\r" not in unix  # sh can't run Windows line ends


async def test_only_the_package_can_be_downloaded(offered):
    async with client(settings(offered)) as http:
        assert (await http.get(f"/download/{WHEEL}")).content == b"pretend wheel"
        assert (await http.get("/download/secret.txt")).status_code == 404
        assert (await http.get("/download/..%2Fsecret.txt")).status_code == 404


async def test_nothing_offered_without_a_package(tmp_path):
    for s in (settings(), settings(tmp_path)):  # no folder set; an empty folder
        async with client(s) as http:
            for path in ("/", "/install.ps1", "/install.sh", f"/download/{WHEEL}"):
                assert (await http.get(path)).status_code == 404, path


def test_public_address():
    assert settings().public_url is None
    assert settings(FLY_APP_NAME="relay-team").public_url == "https://relay-team.fly.dev"
    assert settings(FLY_APP_NAME="relay-team", RELAY_PUBLIC_URL="https://relay.example.com/").public_url \
        == "https://relay.example.com"


async def test_front_page_checks_for_the_right_relay_before_sign_in(offered):
    from relay_core.fingerprint import LOCAL_APP_PORT, fingerprint

    async with client(settings(offered)) as http:
        page = (await http.get("/")).text
        found = (await http.get("/fingerprint")).json()
    assert f'const WANT = "{fingerprint()}"' in page and found == {"fingerprint": fingerprint()}
    assert f"http://127.0.0.1:{LOCAL_APP_PORT}" in page
    # Sign in goes through relay://: the computer starts Relay and Relay opens its own sign-in, so it never
    # depends on this page seeing Relay (browsers block that; Dec 22 the page said "Relay is off" wrongly).
    assert 'const SIGN_IN_LINK = "relay://signin?server=" + encodeURIComponent(SERVER)' in page
    assert '$("signIn").href = SIGN_IN_LINK;' in page
    assert "relay://start" not in page and "Start Relay" not in page  # one button: Sign in starts Relay too (#51)
    assert 'class="start off"' not in page and "relayAnswers" not in page and "Relay is off." not in page
    assert "relay app --no-browser" not in page
    for blank in ("__SERVER__", "__PACKAGE__", "__FINGERPRINT__", "__PORT__"):
        assert blank not in page


# --- For search engines and link previews ---

async def test_the_front_page_tells_search_engines_and_link_previews_what_relay_is(offered):
    async with client(settings(offered)) as http:
        page = (await http.get("/")).text
    assert "<title>Relay: shared context for your team's coding agents</title>" in page
    assert '<meta name="description" content="Relay syncs one project folder' in page
    assert '<link rel="canonical" href="http://test/">' in page
    assert '<meta property="og:image" content="http://test/og.png">' in page
    assert '<meta name="twitter:card" content="summary_large_image">' in page
    assert '"@type": "SoftwareApplication"' in page
    assert "<h1>Shared context for your team's coding agents</h1>" in page


async def test_robots_lets_search_engines_read_only_the_front_page(offered):
    async with client(settings(offered)) as http:
        robots = (await http.get("/robots.txt")).text
        sitemap = await http.get("/sitemap.xml")
    assert "Allow: /$\n" in robots and "Allow: /og.png\n" in robots and "Disallow: /\n" in robots
    assert "Sitemap: http://test/sitemap.xml" in robots
    assert sitemap.headers["content-type"].startswith("application/xml")
    assert "<loc>http://test/</loc>" in sitemap.text


@pytest.mark.parametrize("name, kind, start", [("favicon.ico", "image/x-icon", b"\x00\x00\x01\x00"),
                                               ("og.png", "image/png", b"\x89PNG"),
                                               ("apple-touch-icon.png", "image/png", b"\x89PNG"),
                                               ("icon-512.png", "image/png", b"\x89PNG")])
async def test_the_icon_and_preview_image_are_served(name, kind, start):
    async with client(settings()) as http:
        reply = await http.get(f"/{name}")
    assert reply.status_code == 200 and reply.headers["content-type"] == kind and reply.content.startswith(start)


@pytest.mark.parametrize("name", ["site", "secret.txt", "downloads.py", "..%2Fmain.py"])
async def test_no_other_file_is_served(name):
    async with client(settings()) as http:
        assert (await http.get(f"/{name}")).status_code == 404
