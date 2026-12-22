"""Deep tests for relay_server/downloads.py: odd paths, odd folders, odd addresses."""

import os
import time

import pytest

from conftest import WHEEL, client, make_app, make_settings


@pytest.mark.parametrize("path", [
    "/download/secret.txt", "/download/..%2Fsecret.txt", "/download/..%2F..%2Foutside.txt",
    "/download/%2E%2E/outside.txt", "/download/..\\outside.txt", "/download/" + WHEEL.upper(),
    "/download/" + WHEEL + "%00", "/download/" + WHEEL + "/", "/download//" + WHEEL, "/download/",
    "/download/relay-0.1.0-py3-none-any.whl.bak", "/download/%2Fetc%2Fpasswd", "/download/C:%5CWindows%5Cwin.ini",
])
async def test_nothing_but_the_package_leaves(offered, path):
    async with client(make_app(RELAY_DOWNLOADS=str(offered))) as http:
        reply = await http.get(path)
    assert reply.status_code in (404, 405, 307), path
    assert b"not for download" not in reply.content and b"outside" not in reply.content


async def test_the_package_reply(offered):
    async with client(make_app(RELAY_DOWNLOADS=str(offered))) as http:
        reply = await http.get(f"/download/{WHEEL}")
    assert reply.status_code == 200 and reply.content == b"pretend wheel"
    assert reply.headers["content-type"] == "application/octet-stream"
    assert WHEEL in reply.headers["content-disposition"]


async def test_newest_package_wins(offered):
    newer = "relay-0.2.0-py3-none-any.whl"
    (offered / newer).write_bytes(b"newer")
    later = time.time() + 10
    os.utime(offered / newer, (later, later))
    async with client(make_app(RELAY_DOWNLOADS=str(offered))) as http:
        assert newer in (await http.get("/install.sh")).text
        assert (await http.get(f"/download/{newer}")).content == b"newer"
        assert (await http.get(f"/download/{WHEEL}")).status_code == 404  # only the one offered


async def test_package_removed_while_running(offered):
    app = make_app(RELAY_DOWNLOADS=str(offered))
    async with client(app) as http:
        assert (await http.get("/get")).status_code == 200
        (offered / WHEEL).unlink()
        for path in ("/get", "/install.ps1", "/install.sh", f"/download/{WHEEL}"):
            assert (await http.get(path)).status_code == 404, path


async def test_downloads_set_to_a_file_or_missing_folder(tmp_path):
    a_file = tmp_path / "file.whl"
    a_file.write_bytes(b"x")
    for where in (a_file, tmp_path / "missing"):
        async with client(make_app(RELAY_DOWNLOADS=str(where))) as http:
            assert (await http.get("/get")).status_code == 404


async def test_empty_downloads_setting_offers_nothing(tmp_path, monkeypatch):
    # An empty RELAY_DOWNLOADS must not mean "the current folder".
    (tmp_path / WHEEL).write_bytes(b"stray")
    monkeypatch.chdir(tmp_path)
    assert make_settings(RELAY_DOWNLOADS="").downloads is None
    assert make_settings(RELAY_DOWNLOADS="   ").downloads is None


async def test_other_files_named_like_relay_are_not_packages(tmp_path):
    folder = tmp_path / "d"
    folder.mkdir()
    (folder / "relay-notes.txt").write_text("x")
    (folder / "relaywhl").write_text("x")
    async with client(make_app(RELAY_DOWNLOADS=str(folder))) as http:
        assert (await http.get("/get")).status_code == 404


async def test_a_made_up_host_cant_put_html_in_the_page(offered):
    async with client(make_app(RELAY_DOWNLOADS=str(offered))) as http:
        page = (await http.get("/get", headers={"Host": 'evil.example"><script>alert(1)</script>'})).text
    assert "<script>alert(1)</script>" not in page


async def test_a_made_up_host_cant_break_the_scripts(offered):
    async with client(make_app(RELAY_DOWNLOADS=str(offered))) as http:
        reply = await http.get("/install.ps1", headers={"Host": 'x"; Remove-Item -Recurse C:\\; "'})
    assert 'Remove-Item -Recurse C:' not in reply.text


@pytest.mark.parametrize("bad", ["http://relay.example", "relay.example", "https://a b.example",
                                 'https://x.example";rm -rf ~;"', "https://x.example/'", "ftp://x.example",
                                 "https://", "javascript:alert(1)"])
def test_bad_public_addresses_are_refused(bad):
    with pytest.raises(ValueError):
        make_settings(RELAY_PUBLIC_URL=bad, RELAY_DEV_MODE=False)


@pytest.mark.parametrize("good,shown", [("https://relay.example.com/", "https://relay.example.com"),
                                        ("https://relay.example.com/team", "https://relay.example.com/team"),
                                        ("http://127.0.0.1:8000", "http://127.0.0.1:8000"),
                                        ("  https://relay.example.com  ", "https://relay.example.com")])
def test_good_public_addresses(good, shown):
    assert make_settings(RELAY_PUBLIC_URL=good).public_url == shown


@pytest.mark.parametrize("name", ["relay team", "relay/../x", "Relay_Team!", "-x", "a" * 70])
def test_odd_fly_names_are_refused(name):
    with pytest.raises(ValueError):
        make_settings(FLY_APP_NAME=name)


def test_blank_fly_name_means_not_on_fly():
    assert make_settings(FLY_APP_NAME="  ").fly_app is None


async def test_scripts_and_page_with_a_custom_domain(offered):
    async with client(make_app(RELAY_DOWNLOADS=str(offered), FLY_APP_NAME="relay-team",
                               RELAY_PUBLIC_URL="https://relay.example.com")) as http:
        for path in ("/get", "/install.ps1", "/install.sh"):
            text = (await http.get(path)).text
            assert "https://relay.example.com" in text and "fly.dev" not in text, path


async def test_script_content_types(offered):
    async with client(make_app(RELAY_DOWNLOADS=str(offered))) as http:
        for path in ("/install.ps1", "/install.sh"):
            assert (await http.get(path)).headers["content-type"].startswith("text/plain"), path
        assert (await http.get("/get")).headers["content-type"].startswith("text/html")


async def test_downloads_need_no_sign_in_on_a_real_server(offered):
    # Dev mode off, Google on: what Fly runs. The downloads still work for strangers.
    app = make_app(RELAY_DOWNLOADS=str(offered), RELAY_DEV_MODE=False, SUPABASE_URL="https://x.supabase.co",
                   SUPABASE_ANON_KEY="k", FLY_APP_NAME="relay-team")
    async with client(app) as http:
        for path in ("/get", "/install.ps1", "/install.sh", f"/download/{WHEEL}"):
            assert (await http.get(path)).status_code == 200, path
        assert (await http.get("/me")).status_code == 401  # but nothing else opened up


async def test_front_page_redirect_keeps_no_query(offered):
    async with client(make_app(RELAY_DOWNLOADS=str(offered))) as http:
        reply = await http.get("/?next=https://evil.example")
    assert reply.headers["location"] == "/get"


async def test_many_downloads_at_once(offered):
    import asyncio

    async with client(make_app(RELAY_DOWNLOADS=str(offered))) as http:
        replies = await asyncio.gather(*[http.get(f"/download/{WHEEL}") for _ in range(50)])
    assert all(r.status_code == 200 and r.content == b"pretend wheel" for r in replies)


async def test_project_routes_are_unchanged(offered):
    from fastapi.routing import APIRoute

    from relay_server.auth import project_member

    app = make_app(RELAY_DOWNLOADS=str(offered))

    def walk(routes):
        for r in routes:
            inner = getattr(r, "original_router", None)
            yield from (walk(inner.routes) if inner is not None else [r])
    routes = [r for r in walk(app.routes) if isinstance(r, APIRoute)]
    for r in routes:
        if "{project_id}" in r.path:
            assert project_member in [d.call for d in r.dependant.dependencies], r.path
    paths = [r.path for r in routes]
    assert len(paths) == len(set((r.path, tuple(sorted(r.methods))) for r in routes))  # no route defined twice
