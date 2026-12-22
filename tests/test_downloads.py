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
    # Sign in is a plain link to Relay on this computer (browsers let clicks through); never turned off.
    assert 'LOCAL + "/start?signin=1&server=" + encodeURIComponent(SERVER)' in page
    assert 'const SERVER = "http' in page
    # Sign in starts off, and turns on when Relay is found or a few seconds after Start Relay is clicked
    # (the quiet check alone can't turn it on: browsers often block it, which once left it grey for good).
    assert 'class="start off" id="signIn"' in page and 'id="startRelay" href="relay://start"' in page
    assert '$("startRelay").addEventListener("click"' in page and "signInOn(true)" in page
    # Relay off when Sign in is clicked: a plain message (and a way on if the browser hid the answer),
    # never the browser's blank "can't connect" page.
    assert "await relayAnswers()" in page and "Relay is off. Open <b>Relay</b>" in page
    assert 'Relay is on? Sign in anyway' in page
    assert "relay app --no-browser" not in page  # the installer starts Relay: no window to keep open
    assert 'href="relay://start"' in page  # Start Relay, when it's off (the installer sets up relay://)
    for blank in ("__SERVER__", "__PACKAGE__", "__FINGERPRINT__", "__PORT__"):
        assert blank not in page
