"""Tests for relay_cli/account.py and the sign-in commands: relay login, logout, create, join, requests,
accept and decline. See planning/plan/tests/test_login.md.

Google and Supabase are never called: a pretend browser follows the sign-in address, and the server's
check_sign_in maps pretend tokens to people. The database tests run with: pytest --db
"""

import asyncio
import threading
import time
import uuid
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import uvicorn
from typer.testing import CliRunner

from relay_cli import account, config
from relay_cli import main as cli
from relay_cli.api_client import ApiClient
from relay_cli.daemon import read_link

runner = CliRunner()


def relay(*args):
    return runner.invoke(cli.app, [str(a) for a in args])


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home"))


# --- The browser part, on its own (no server, no database) ---

def back_address(url: str) -> str:
    query = parse_qs(urlsplit(url).query)
    assert query["provider"] == ["google"] and query["code_challenge_method"] == ["s256"]
    return query["redirect_to"][0]


def run_sign_in_page(follow, wait=5.0):
    """code_from_browser, with `follow(back_address)` standing in for the browser."""
    said = []

    async def go():
        browsing = []

        def open_browser(url):
            browsing.append(asyncio.get_running_loop().create_task(follow(back_address(url))))

        try:
            return await account.code_from_browser("https://abc.supabase.co", "challenge",
                                                   open_browser=open_browser, say=said.append, wait=wait)
        finally:
            await asyncio.gather(*browsing)  # let the pretend browser finish reading its page

    return asyncio.run(go()), said


def test_the_sign_in_comes_back_to_this_computer_with_its_code():
    pages = []

    async def browser(back):
        assert urlsplit(back).hostname == "127.0.0.1" and urlsplit(back).path.startswith("/sign-in/done/")
        async with httpx.AsyncClient() as http:
            # Another address on the same port is turned away and doesn't end the wait.
            wrong = await http.get(back.rsplit("/", 1)[0] + "/guessed?code=evil")
            pages.append(wrong)
            pages.append(await http.get(back + "?code=the-code"))

    code, said = run_sign_in_page(browser)
    assert code == "the-code"
    assert pages[0].status_code == 404
    assert pages[1].status_code == 200 and "Signed in to Relay" in pages[1].text
    assert "https://abc.supabase.co/auth/v1/authorize?" in said[0]  # printed, in case the browser doesn't open


def test_a_cancelled_sign_in_says_why():
    async def browser(back):
        async with httpx.AsyncClient() as http:
            await http.get(back + "?error=access_denied&error_description=You+said+no")

    with pytest.raises(account.SignInFailed, match="You said no"):
        run_sign_in_page(browser)


def test_a_sign_in_that_never_comes_back_stops_waiting():
    async def browser(back):
        pass  # the person closed the tab

    with pytest.raises(account.SignInFailed, match="too long"):
        run_sign_in_page(browser, wait=0.2)


def test_signed_out_commands_say_to_sign_in(monkeypatch):
    async def google(server):
        return True

    monkeypatch.setattr(cli, "_uses_google", google)
    for command in (["create", "demo", "--name", "Ana"], ["join", "ABCDEF", "--name", "Ana"], ["requests"]):
        result = relay(*command)
        assert result.exit_code == 1 and "relay login" in result.output, command
    assert "not signed in" in relay("logout").output


# --- The whole thing, with a real server ---

@pytest.fixture
def google_server(db_url, db_schema):
    """The real server with Google sign-in on. Pretend tokens map to people; Supabase is never called."""
    from relay_server import main as server_main
    from relay_server.accounts import Identity
    from relay_server.config import Settings

    fresh = uuid.uuid4().hex  # new people for each test: the database is shared by the whole run
    people = {f"{who}-token": Identity(f"auth-{who}-{fresh}", f"{who}@example.com", who.title())
              for who in ("ana", "ben", "cara")}

    async def check(token):
        return people.get(token)

    settings = Settings(_env_file=None, DATABASE_URL=db_url, SUPABASE_URL="https://abc.supabase.co",
                        SUPABASE_ANON_KEY="public-anon-key")
    app = server_main.create_app(settings, schema=db_schema)
    app.state.check_sign_in = check
    running = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=running.run, daemon=True)
    thread.start()
    for _ in range(500):
        if running.started:
            break
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{running.servers[0].sockets[0].getsockname()[1]}"
    finally:
        running.should_exit = True
        thread.join(10)


def login_as(who, monkeypatch, tmp_path):
    """Be `who` on their own computer, and sign in with relay login through a pretend browser."""
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / f"home-{who}"))

    def browser(url):
        threading.Thread(target=httpx.get, args=(back_address(url) + f"?code={who}-code",), daemon=True).start()

    async def pretend_supabase(supabase_url, anon_key, code, verifier):
        assert (supabase_url, anon_key, code) == ("https://abc.supabase.co", "public-anon-key", f"{who}-code")
        return f"{who}-token"

    monkeypatch.setattr(account.webbrowser, "open", browser)
    monkeypatch.setattr(account, "supabase_access_token", pretend_supabase)
    result = relay("login")
    assert result.exit_code == 0, result.output
    assert f"Signed in as {who.title()} ({who}@example.com)" in result.output


@pytest.mark.real_db
def test_sign_in_make_a_project_and_let_a_teammate_in_from_the_terminal(google_server, tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_SERVER", google_server)

    # Ana signs in and makes a project: it's hers.
    login_as("ana", monkeypatch, tmp_path)
    ana_token = config.load(tmp_path / "home-ana", "account.json", None)["account_token"]
    (tmp_path / "a").mkdir()
    made = relay("create", "demo", "--name", "Ana", "--folder", tmp_path / "a")
    assert made.exit_code == 0, made.output
    code = made.output.split("relay join ")[1].split()[0]
    assert ana_token not in (tmp_path / "a" / ".relay" / "settings.json").read_text()  # never in the folder

    # Ben signs in and asks to join. While he waits, Ana lets him in.
    login_as("ben", monkeypatch, tmp_path)
    checks = []

    async def ana_says_yes():
        checks.append(1)
        async with ApiClient(google_server, ana_token) as api:
            [asking] = (await api.me()).asking
            assert (asking.name, asking.email, asking.project_name) == ("Ben", "ben@example.com", "demo")
            await api.decide_request(asking.request_id, True)

    monkeypatch.setattr(cli, "_pause", ana_says_yes)
    (tmp_path / "b").mkdir()
    joined = relay("join", code, "--name", "Ben", "--folder", tmp_path / "b")
    assert joined.exit_code == 0, joined.output
    assert "Waiting for their answer" in joined.output and "Joined." in joined.output and checks == [1]
    assert read_link(tmp_path / "b").project_id == read_link(tmp_path / "a").project_id

    # Cara asks too, gives up waiting, and Ana says no from the terminal.
    login_as("cara", monkeypatch, tmp_path)

    async def give_up():
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_pause", give_up)
    stopped = relay("join", code, "--name", "Cara", "--folder", tmp_path / "c")
    assert stopped.exit_code == 1 and "request stays open" in stopped.output

    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home-ana"))
    listed = relay("requests")
    assert "Cara (cara@example.com) wants to join demo" in listed.output and "Ben" not in listed.output
    request_id = listed.output.split()[0]
    assert relay("accept", "zzzz").exit_code == 1  # no such request
    said_no = relay("decline", request_id[:4])
    assert said_no.exit_code == 0 and "Said no to Cara" in said_no.output
    assert "Nobody is waiting" in relay("requests").output

    # Cara asks again (a new request) and waits; this time she hears the no.
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home-cara"))

    async def ana_says_no():
        async with ApiClient(google_server, ana_token) as api:
            [asking] = (await api.me()).asking
            await api.decide_request(asking.request_id, False)

    monkeypatch.setattr(cli, "_pause", ana_says_no)
    refused = relay("join", code, "--name", "Cara", "--folder", tmp_path / "c")
    assert refused.exit_code == 1 and "said no" in refused.output
    assert not (tmp_path / "c" / ".relay").exists()

    # Signing out ends the account's token on the server too; Ben's folder keeps its own key.
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home-ben"))
    ben_token = config.load(tmp_path / "home-ben", "account.json", None)["account_token"]
    assert "Signed out." in relay("logout").output
    assert config.load(tmp_path / "home-ben", "account.json", None) is None
    assert relay("requests").exit_code == 1

    async def still_known(token):
        async with ApiClient(google_server, token) as api:
            return await api.me()

    from relay_cli.api_client import NotLoggedIn
    with pytest.raises(NotLoggedIn):
        asyncio.run(still_known(ben_token))


@pytest.mark.real_db
def test_owner_controls_from_the_terminal(google_server, tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_SERVER", google_server)
    login_as("ana", monkeypatch, tmp_path)
    ana_token = config.load(tmp_path / "home-ana", "account.json", None)["account_token"]
    (tmp_path / "a").mkdir()
    code = relay("create", "demo", "--name", "Ana", "--folder", tmp_path / "a").output.split("relay join ")[1].split()[0]

    async def ana_says_yes():
        async with ApiClient(google_server, ana_token) as api:
            for asking in (await api.me()).asking:
                await api.decide_request(asking.request_id, True)

    monkeypatch.setattr(cli, "_pause", ana_says_yes)
    login_as("ben", monkeypatch, tmp_path)
    (tmp_path / "b").mkdir()
    assert relay("join", code, "--name", "Ben", "--folder", tmp_path / "b").exit_code == 0

    # Ben sees who's in it and his own laptop, but not emails, and can't remove anyone.
    seen = relay("people", "--folder", tmp_path / "b")
    assert "Ana  (owner)" in seen.output and "Ben  (you)" in seen.output and "@example.com" not in seen.output
    assert "(this laptop)" in seen.output and "relay leave" in seen.output
    refused = relay("remove", "Ana", "--yes", "--folder", tmp_path / "b")
    assert refused.exit_code == 1 and "Only the project's owner" in refused.output

    # Ana sees emails and every laptop, and removes Ben; his folder's key stops working.
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home-ana"))
    listed = relay("people", "--folder", tmp_path / "a")
    assert "Ben <ben@example.com>" in listed.output and "relay remove NAME" in listed.output
    assert "Nothing changed." in runner.invoke(cli.app, ["remove", "Ben", "--folder", str(tmp_path / "a")],
                                               input="n\n").output
    removed = relay("remove", "Ben", "--yes", "--folder", tmp_path / "a")
    assert removed.exit_code == 0 and "Ben was removed" in removed.output
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home-ben"))
    assert relay("people", "--folder", tmp_path / "b").exit_code == 1

    # Ana's second computer (its own Relay home, signed in to the same account) joins at once: she's a member.
    config.save(tmp_path / "home-ana2", "account.json", config.load(tmp_path / "home-ana", "account.json", None))
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home-ana2"))
    (tmp_path / "a2").mkdir()
    assert relay("join", code, "--name", "Ana", "--folder", tmp_path / "a2").exit_code == 0
    # From her first computer, she revokes the second by its ID.
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home-ana"))
    other = [line.split()[0] for line in relay("people", "--folder", tmp_path / "a").output.splitlines()
             if line.startswith("    ") and "(this laptop)" not in line]
    assert len(other) == 1
    revoked = relay("revoke", other[0], "--yes", "--folder", tmp_path / "a")
    assert revoked.exit_code == 0 and "can't sync this project any more" in revoked.output
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home-ana2"))
    assert relay("people", "--folder", tmp_path / "a2").exit_code == 1
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home-ana"))

    # Deleting needs the code typed; a blank answer changes nothing.
    assert "Nothing changed." in runner.invoke(cli.app, ["delete-project", "--folder", str(tmp_path / "a")],
                                               input="\n").output
    wrong = runner.invoke(cli.app, ["delete-project", "--folder", str(tmp_path / "a")], input="NOPE22\n")
    assert wrong.exit_code == 1 and f"type the project's code ({code})" in wrong.output
    gone = runner.invoke(cli.app, ["delete-project", "--folder", str(tmp_path / "a")], input=f"{code}\n")
    assert gone.exit_code == 0 and "demo was deleted" in gone.output
    assert relay("people", "--folder", tmp_path / "a").exit_code == 1


@pytest.mark.real_db
def test_the_relay_app_shows_people_and_takes_a_deleted_project_off_the_list(google_server, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from relay_cli import local_app

    monkeypatch.setenv("RELAY_SERVER", google_server)
    login_as("ana", monkeypatch, tmp_path)  # the page and the terminal share this computer's sign-in
    app = local_app.create_app("page-secret", None, local_app.LocalServer(port=-1), check_every=None)
    page = {"X-Relay-Token": "page-secret"}
    with TestClient(app) as c:
        made = c.post("/api/projects", json={"name": "demo", "your_name": "Ana", "location": str(tmp_path / "p")},
                      headers=page)
        assert made.status_code == 200, made.text
        pid, code = made.json()["id"], made.json()["code"]
        people = c.get(f"/api/projects/{pid}/people", headers=page).json()
        assert people["you_own_it"] is True and people["people"][0]["email"] == "ana@example.com"
        assert people["people"][0]["laptops"][0]["this_one"] is True
        assert c.post(f"/api/projects/{pid}/leave", headers=page, json={}).status_code == 400  # the owner can't leave
        wrong = c.post(f"/api/projects/{pid}/delete", headers=page, json={"code": "NOPE22"})
        assert wrong.status_code == 400 and code in wrong.json()["error"]
        assert [p["id"] for p in c.get("/api/state", headers=page).json()["projects"]] == [pid]
        done = c.post(f"/api/projects/{pid}/delete", headers=page, json={"code": code})
        assert done.status_code == 200 and done.json()["gone"] is True
        assert c.get("/api/state", headers=page).json()["projects"] == []  # off the list; the folder stays
    assert (tmp_path / "p" / "demo").is_dir()


@pytest.mark.real_db
def test_removed_then_let_back_in_carries_on_in_the_same_folder_in_the_relay_app(google_server, tmp_path, monkeypatch):
    """Found by hand: the old, dead project in the list made the app say "already in it" forever."""
    from fastapi.testclient import TestClient

    from relay_cli import local_app

    monkeypatch.setenv("RELAY_SERVER", google_server)
    login_as("ana", monkeypatch, tmp_path)
    ana_token = config.load(tmp_path / "home-ana", "account.json", None)["account_token"]
    (tmp_path / "a").mkdir()
    code = relay("create", "demo", "--name", "Ana", "--folder", tmp_path / "a").output.split("relay join ")[1].split()[0]
    owner = {"Authorization": f"Bearer {ana_token}"}

    def ana_answers_everyone():
        for asking in httpx.get(f"{google_server}/me", headers=owner).json()["asking"]:
            httpx.post(f"{google_server}/account/requests/{asking['request_id']}", json={"approve": True}, headers=owner)

    login_as("ben", monkeypatch, tmp_path)
    app = local_app.create_app("page-secret", None, local_app.LocalServer(port=-1), check_every=None)
    page = {"X-Relay-Token": "page-secret"}
    ask = {"code": code, "your_name": "Ben", "location": str(tmp_path / "b")}
    with TestClient(app) as c:
        def check():
            return c.portal.call(c.app.state.check_account)

        assert c.post("/api/join", json=ask, headers=page).json()["waiting"] is True
        ana_answers_everyone()
        check()
        [first] = c.get("/api/state", headers=page).json()["projects"]
        folder = first["folder"]

        # Ana removes Ben. His app still lists the project, with a key that no longer works.
        ana_laptop = _laptop_key(first["id"], tmp_path / "home-ana")
        ben_id = [p for p in httpx.get(f"{google_server}/projects/{first['id']}/people",
                                       headers=ana_laptop).json()["people"] if p["name"] == "Ben"]
        removed = httpx.delete(f"{google_server}/projects/{first['id']}/people/{ben_id[0]['member_id']}",
                               headers=ana_laptop)
        assert removed.status_code == 200, removed.text
        assert c.get(f"/api/projects/{first['id']}/people", headers=page).status_code == 400  # his key is dead

        # He asks again and is let back in: the same folder carries on, with no second copy made.
        again = c.post("/api/join", json=ask, headers=page)
        assert again.status_code == 200 and again.json()["waiting"] is True, again.text
        ana_answers_everyone()
        check()
        state = c.get("/api/state", headers=page).json()
        assert [p["folder"] for p in state["projects"]] == [folder]
        assert all(w["status"] != "problem" for w in state["waiting"])
        assert sorted(p.name for p in (tmp_path / "b").iterdir()) == ["demo"]
        people = c.get(f"/api/projects/{first['id']}/people", headers=page)
        assert people.status_code == 200 and [p["name"] for p in people.json()["people"]] == ["Ana", "Ben"]


def _laptop_key(project_id, home):
    """The Authorization header of the laptop key one computer (a Relay home) keeps for a project."""
    _, token = config.load_token(project_id, home=home)
    return {"Authorization": f"Bearer {token}"}
