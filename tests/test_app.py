"""Tests for the Relay app (relay_cli/local_app.py). See planning/plan/tests/test_app.md.

The page's buttons are pressed by sending what the page sends. The real-server cases run with: pytest --db
"""

import asyncio
import socket
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from test_commands import server_url  # noqa: F401  (a fixture: the real server in its own thread)

from relay_cli import config, connect, local_app

TOKEN = "test-secret"

# A stand-in for relay-server: answers /health on the port it's given, and nothing else.
FAKE_SERVER = """
import http.server, sys
class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/health" else 404)
        self.end_headers()
    def log_message(self, *args):
        pass
print("fake server listening", flush=True)
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), Health).serve_forever()
"""


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    """Each test gets its own login.json and project list, never the real ones."""
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("RELAY_SERVER", raising=False)
    monkeypatch.setenv("RELAY_NO_POPUPS", "1")  # never a real pop-up on the screen from a test


def never_starts_a_server():
    """Tests mustn't start the real relay-server: this one's port never matches, so it never tries."""
    return local_app.LocalServer(port=-1)


def client(allowed_hosts=None, server=None, popups=None):
    """The app, as the page sees it. `popups` (a list) collects (title, text, open_url) for each pop-up."""
    shown = popups if popups is not None else []
    app = local_app.create_app(TOKEN, allowed_hosts, server or never_starts_a_server(),
                               alert=lambda *popup: shown.append(popup), page_url="http://127.0.0.1:5000/",
                               check_every=None)
    return TestClient(app, headers={"X-Relay-Token": TOKEN})


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def fake_server(tmp_path):
    """A LocalServer that runs the stand-in instead of relay-server."""
    script = tmp_path / "fake_server.py"
    script.write_text(FAKE_SERVER)
    port = free_port()
    return local_app.LocalServer([sys.executable, str(script), str(port)], url=f"http://127.0.0.1:{port}", port=port)


# --- No server needed ---

def test_the_page_loads_without_the_secret_but_the_buttons_need_it():
    with client() as c:
        assert c.get("/", headers={"X-Relay-Token": ""}).status_code == 200
        assert c.get("/api/state", headers={"X-Relay-Token": ""}).status_code == 403
        assert c.get("/api/state", headers={"X-Relay-Token": "wrong"}).status_code == 403
        assert c.get("/api/state").status_code == 200


def test_another_address_pointing_here_is_refused():
    with client(allowed_hosts={"127.0.0.1:5000"}) as c:
        assert c.get("/api/state", headers={"Host": "evil.example"}).status_code == 403
        assert c.get("/api/state", headers={"Host": "127.0.0.1:5000"}).status_code == 200


def test_a_new_computer_has_no_projects_and_uses_its_own_server():
    with client() as c:
        state = c.get("/api/state").json()
    assert state["projects"] == [] and state["server"]["url"] == "http://127.0.0.1:8000"


def test_relay_server_changes_the_server(monkeypatch):
    monkeypatch.setenv("RELAY_SERVER", "https://relay.example")
    with client() as c:
        shown = c.get("/api/state").json()["server"]
    assert shown["url"] == "https://relay.example" and not shown["can_start"]


# --- Starting the server ---

async def test_the_app_starts_the_server_and_stops_only_its_own(fake_server):
    await fake_server.ensure()
    assert await fake_server.answering() and fake_server.ours
    assert any("fake server listening" in line for line in fake_server.log)
    await fake_server.ensure()  # already up: nothing new starts
    await fake_server.stop()
    assert not await fake_server.answering() and not fake_server.ours


async def test_a_server_that_wont_start_says_why(tmp_path):
    port = free_port()
    broken = local_app.LocalServer([sys.executable, "-c", "print('DATABASE_URL is missing'); raise SystemExit(1)"],
                                   url=f"http://127.0.0.1:{port}", port=port)
    with pytest.raises(local_app.Problem, match="DATABASE_URL is missing"):
        await broken.ensure()


async def test_a_server_on_another_computer_isnt_started():
    elsewhere = local_app.LocalServer(url="https://127.0.0.1.example:8000")
    assert not elsewhere.can_start
    with pytest.raises(local_app.Problem, match="Whoever hosts it"):
        await elsewhere.ensure()


def test_opening_relay_starts_the_server_and_closing_stops_it(fake_server):
    with client(server=fake_server) as c:
        for _ in range(100):
            if c.get("/api/state").json()["server"]["running"]:
                break
            time.sleep(0.1)
        shown = c.get("/api/state").json()["server"]
        assert shown["running"] and shown["ours"]
    assert not fake_server.ours  # closed with the app


def test_a_server_relay_didnt_start_isnt_stopped_from_the_page():
    with client() as c:
        r = c.post("/api/server/stop", json={})
    assert r.status_code == 400 and "didn't start" in r.json()["error"]


@pytest.mark.parametrize("name", ["", "  ", "a/b", "what?", ".."])
def test_bad_project_names_are_refused(tmp_path, name):
    with client() as c:
        r = c.post("/api/projects", json={"name": name, "your_name": "Alex", "location": str(tmp_path)})
    assert r.status_code == 400 and "can't be empty" in r.json()["error"]


@pytest.mark.parametrize("name", ["CON", "nul.txt", "ends with a dot."])
def test_names_windows_cant_make_are_refused(tmp_path, name):
    with client() as c:
        r = c.post("/api/projects", json={"name": name, "your_name": "Alex", "location": str(tmp_path)})
    assert r.status_code == 400 and "Windows can't" in r.json()["error"]


def test_using_a_folder_that_doesnt_exist_is_refused(tmp_path):
    with client() as c:
        r = c.post("/api/projects", json={"name": "demo", "your_name": "Alex", "location": str(tmp_path / "nope"),
                                          "use_existing": True})
    assert r.status_code == 400 and "isn't a folder" in r.json()["error"]


def test_the_whole_home_folder_cant_be_a_project(monkeypatch, tmp_path):
    monkeypatch.setattr(local_app.Path, "home", classmethod(lambda cls: tmp_path))
    with client() as c:
        r = c.post("/api/join", json={"code": "ABCDEF", "your_name": "Sam", "location": str(tmp_path),
                                      "use_existing": True})
    assert r.status_code == 400 and "whole home folder" in r.json()["error"]


def test_new_projects_are_suggested_a_folder_of_their_own_in_the_home_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(local_app.Path, "home", classmethod(lambda cls: tmp_path))
    with client() as c:
        assert c.get("/api/state").json()["default_location"] == str(tmp_path)
        above = c.post("/api/join", json={"code": "ABCDEF", "your_name": "Sam", "location": str(tmp_path.parent),
                                          "use_existing": True})
    assert above.status_code == 400 and "whole home folder" in above.json()["error"]  # it holds the home folder


def test_the_location_must_be_a_full_path():
    with client() as c:
        r = c.post("/api/projects", json={"name": "demo", "your_name": "Alex", "location": "relative/place"})
    assert r.status_code == 400 and "full path" in r.json()["error"]


def test_a_server_that_isnt_running_says_so_and_makes_no_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_SERVER", "http://127.0.0.1:9")
    with client() as c:
        r = c.post("/api/projects", json={"name": "demo", "your_name": "Alex", "location": str(tmp_path)})
    assert r.status_code == 400 and "Can't reach the Relay server" in r.json()["error"]
    assert not (tmp_path / "demo").exists()


def test_a_project_this_computer_doesnt_know_is_refused():
    with client() as c:
        r = c.post("/api/projects/00000000-0000-0000-0000-000000000000/start", json={})
    assert r.status_code == 400 and "doesn't know" in r.json()["error"]


# --- The real server ---

@pytest.mark.real_db
def test_create_then_join_from_another_computer(server_url, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("RELAY_SERVER", server_url)
    with client() as c:
        made = c.post("/api/projects", json={"name": "demo", "your_name": "Alex", "location": str(tmp_path / "a")})
        assert made.status_code == 200, made.text
        made = made.json()
        folder = tmp_path / "a" / "demo"
        assert made["folder"] == str(folder) and len(made["code"]) == 6
        assert (folder / ".relay" / "settings.json").exists()
        [shown] = c.get("/api/state").json()["projects"]
        assert shown["syncing"] and shown["code"] == made["code"] and shown["name"] == "demo"
        # The token is in login.json, never in the project folder.
        token = config.load(tmp_path / "home", "login.json", {})["projects"][made["id"]]
        assert token not in (folder / ".relay" / "settings.json").read_text()

        # Stop and start again.
        assert c.post(f"/api/projects/{made['id']}/stop", json={}).status_code == 200
        assert not c.get("/api/state").json()["projects"][0]["syncing"]
        assert c.post(f"/api/projects/{made['id']}/start", json={}).status_code == 200
        assert c.get("/api/state").json()["projects"][0]["syncing"]

        # Making it again in the same place is refused.
        again = c.post("/api/projects", json={"name": "demo", "your_name": "Alex", "location": str(tmp_path / "a")})
        assert again.status_code == 400 and "already linked" in again.json()["error"]

    # Another computer: its own home. The folder is named after the project, and gets a new name if taken.
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home2"))
    (tmp_path / "b" / "demo").mkdir(parents=True)
    (tmp_path / "b" / "demo" / "notes.txt").write_text("someone else's")
    with client() as c:
        joined = c.post("/api/join", json={"code": made["code"].lower(), "your_name": "Sam",
                                           "location": str(tmp_path / "b")})
        assert joined.status_code == 200, joined.text
        assert joined.json()["folder"] == str(tmp_path / "b" / "demo (2)")
        twice = c.post("/api/join", json={"code": made["code"], "your_name": "Sam", "location": str(tmp_path / "b")})
        assert twice.status_code == 400 and "already in" in twice.json()["error"]

        # Removing stops syncing and forgets it, but the folder stays.
        assert c.post(f"/api/projects/{made['id']}/remove", json={}).status_code == 200
        assert c.get("/api/state").json()["projects"] == []
        assert (tmp_path / "b" / "demo (2)").exists()


@pytest.mark.real_db
def test_working_now_shows_agents_their_tasks_and_files(server_url, tmp_path, monkeypatch):  # noqa: F811
    import asyncio
    from uuid import UUID

    from relay_cli.api_client import ApiClient
    from relay_core.schemas import PostNote

    monkeypatch.setenv("RELAY_SERVER", server_url)
    with client() as c:
        made = c.post("/api/projects", json={"name": "demo", "your_name": "Alex", "location": str(tmp_path)}).json()
        nobody = c.get(f"/api/projects/{made['id']}/team")
        assert nobody.status_code == 200 and nobody.json()["sessions"] == []

        # An agent on this computer, using the project's key the way relay mcp does.
        url, token = config.load_token(made["id"], home=tmp_path / "home")

        async def agent_at_work():
            async with ApiClient(url, token, UUID(made["id"])) as api:
                session = await api.start_session("Claude Code", "Adding the login page")
                task = await api.post_note(session.session_id, PostNote(
                    kind="task", title="Login page", body="Add a login form that posts to /auth and shows errors."))
                await api.claim(session.session_id, ["web/login.html"], task.number)
                return task.number

        number = asyncio.run(agent_at_work())
        [agent] = c.get(f"/api/projects/{made['id']}/team").json()["sessions"]
        assert agent["name"] == "Alex" and agent["agent"] == "Claude Code" and agent["online"]
        assert agent["doing"] == "Adding the login page"
        [held] = agent["claims"]
        assert held["target"] == "web/login.html" and held["task"] == number and "login form" in held["intent"]
        c.post(f"/api/projects/{made['id']}/stop", json={})


@pytest.mark.real_db
def test_the_board_lists_notes_and_opens_one_in_full(server_url, tmp_path, monkeypatch):  # noqa: F811
    import asyncio
    from uuid import UUID

    from relay_cli.api_client import ApiClient
    from relay_core.schemas import PostNote

    monkeypatch.setenv("RELAY_SERVER", server_url)
    with client() as c:
        made = c.post("/api/projects", json={"name": "demo", "your_name": "Alex", "location": str(tmp_path)}).json()
        empty = c.get(f"/api/projects/{made['id']}/notes").json()
        assert empty["decisions"] == empty["open"] == empty["history"] == []
        url, token = config.load_token(made["id"], home=tmp_path / "home")

        async def agent_posts():
            async with ApiClient(url, token, UUID(made["id"])) as api:
                session = await api.start_session("Claude Code")
                asked = await api.post_note(session.session_id, PostNote(
                    kind="question", title="Which database for tests?", to="Alex"))
                fact = await api.post_note(session.session_id, PostNote(
                    kind="fact", title="Uploads stop at 10 MB", body="The server refuses bigger files.",
                    source="relay_server/storage.py, MAX_UPLOAD", files=["relay_server/storage.py"]))
                return asked.number, fact.number

        asked, fact = asyncio.run(agent_posts())
        listed = c.get(f"/api/projects/{made['id']}/notes").json()
        [question] = [n for n in listed["open"] if n["number"] == asked]
        assert question["for_me"] and question["to"] == "Alex" and question["status"] == "open"
        [shown] = [n for n in listed["history"] if n["number"] == fact]
        assert shown["kind"] == "fact" and shown["confirmed_by"] is None

        full = c.get(f"/api/projects/{made['id']}/notes/{fact}").json()
        assert full["source"] == "relay_server/storage.py, MAX_UPLOAD"
        assert full["body"] == "The server refuses bigger files."
        assert full["line"]["files"] == ["relay_server/storage.py"]
        missing = c.get(f"/api/projects/{made['id']}/notes/999")
        assert missing.status_code == 400 and "no note #999" in missing.json()["error"]
        c.post(f"/api/projects/{made['id']}/stop", json={})


@pytest.mark.real_db
def test_a_new_project_never_shares_a_folder_that_already_has_files(server_url, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("RELAY_SERVER", server_url)
    (tmp_path / "Documents").mkdir()
    (tmp_path / "Documents" / "taxes.txt").write_text("private")
    with client() as c:
        made = [c.post("/api/projects", json={"name": "Documents", "your_name": "Alex", "location": str(tmp_path)}).json()
                for _ in range(2)]
        assert [Path(m["folder"]).name for m in made] == ["Documents (2)", "Documents (3)"]
        assert not (tmp_path / "Documents" / ".relay").exists()
        assert not (Path(made[0]["folder"]) / "taxes.txt").exists()
        for m in made:
            c.post(f"/api/projects/{m['id']}/stop", json={})


@pytest.mark.real_db
def test_making_a_project_can_connect_your_coding_agents(server_url, tmp_path, monkeypatch):  # noqa: F811
    import json

    monkeypatch.setenv("RELAY_SERVER", server_url)
    with client() as c:
        made = c.post("/api/projects", json={"name": "demo", "your_name": "Alex", "location": str(tmp_path),
                                             "agents": ["claude-code", "notepad"]})
        assert made.status_code == 200, made.text
        made = made.json()
        # One agent that can't be connected doesn't stop the project or the others.
        assert [(r["agent"], r["ok"]) for r in made["agents"]] == [("claude-code", True), ("notepad", False)]
        folder = tmp_path / "demo"
        assert json.loads((folder / ".mcp.json").read_text())["mcpServers"]["relay"]["args"][-1] == "Claude Code"
        [shown] = c.get("/api/state").json()["projects"]
        assert shown["agents"]["claude-code"] and not shown["agents"]["codex"]

        # Connecting another one later, from the project's panel.
        later = c.post(f"/api/projects/{made['id']}/connect", json={"agent": "codex"})
        assert later.status_code == 200 and later.json()["name"] == "Codex"
        assert c.get("/api/state").json()["projects"][0]["agents"]["codex"]
        bad = c.post(f"/api/projects/{made['id']}/connect", json={"agent": "notepad"})
        assert bad.status_code == 400 and "can't connect" in bad.json()["error"]
        c.post(f"/api/projects/{made['id']}/stop", json={})


def test_the_page_starts_on_neither_screen_until_it_knows_who_is_signed_in():
    """Relay opens on the welcome screen, and only someone signed in gets past it. Nothing flashes before that."""
    with client() as c:
        page = c.get("/").text
        assert c.get("/api/state").json()["account"] is None
    assert '<body data-view="loading">' in page
    assert "Welcome to Relay" in page and "Sign in to get started" in page
    assert page.index('class="welcome"') < page.index('id="main"')


def test_the_page_is_told_which_agents_can_be_connected():
    with client() as c:
        choices = c.get("/api/state").json()["agent_choices"]
    assert [a["name"] for a in choices] == ["Claude Code", "Codex", "Antigravity", "Grok Build", "Cursor"]


def test_connecting_grok_build_connects_cursor_too(tmp_path, monkeypatch):
    folder = tmp_path / "proj"
    folder.mkdir()
    done = local_app._connect_agents(folder, ["grok"])
    assert [d["agent"] for d in done] == ["grok", "cursor"] and all(d["ok"] for d in done)
    assert (folder / ".grok" / "config.toml").exists() and (folder / ".cursor" / "mcp.json").exists()
    assert (folder / ".cursor" / "hooks.json").exists()
    assert local_app._connect_agents(folder, ["grok", "cursor"])[1]["agent"] == "cursor"  # once each
    page = local_app.PAGE.read_text(encoding="utf-8")
    assert 'grok.addEventListener("change", () => { if (grok.checked) cursor.checked = true; })' in page


def test_grok_still_connects_when_cursors_file_cant_be_read(tmp_path):
    folder = tmp_path / "proj"
    (folder / ".cursor").mkdir(parents=True)
    (folder / ".cursor" / "mcp.json").write_text("{ // a comment Relay can't read\n}")
    grok, cursor = local_app._connect_agents(folder, ["grok"])
    assert grok["ok"] and not cursor["ok"] and "mcpServers" in cursor["message"]
    assert (folder / ".cursor" / "mcp.json").read_text().startswith("{ //")  # left alone


def test_the_board_for_a_project_this_computer_doesnt_know_is_refused():
    with client() as c:
        r = c.get("/api/projects/00000000-0000-0000-0000-000000000000/notes")
    assert r.status_code == 400 and "doesn't know" in r.json()["error"]


def test_working_now_for_a_project_this_computer_doesnt_know_is_refused():
    with client() as c:
        r = c.get("/api/projects/00000000-0000-0000-0000-000000000000/team")
    assert r.status_code == 400 and "doesn't know" in r.json()["error"]


def test_working_now_needs_the_secret():
    with client() as c:
        r = c.get("/api/projects/00000000-0000-0000-0000-000000000000/team", headers={"X-Relay-Token": ""})
    assert r.status_code == 403


@pytest.mark.real_db
def test_a_folder_you_already_have_becomes_the_project(server_url, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("RELAY_SERVER", server_url)
    mine = tmp_path / "Somewhere" / "my code"
    mine.mkdir(parents=True)
    (mine / "app.py").write_text("print('hi')\n")
    with client() as c:
        made = c.post("/api/projects", json={"name": "demo", "your_name": "Alex", "location": str(mine),
                                             "use_existing": True})
        assert made.status_code == 200, made.text
        assert made.json()["folder"] == str(mine)  # no new folder inside it
        assert (mine / ".relay" / "settings.json").exists() and (mine / "app.py").exists()

    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home2"))
    theirs = tmp_path / "Elsewhere" / "empty"
    theirs.mkdir(parents=True)
    with client() as c:
        joined = c.post("/api/join", json={"code": made.json()["code"], "your_name": "Sam", "location": str(theirs),
                                           "use_existing": True})
        assert joined.status_code == 200, joined.text
        assert joined.json()["folder"] == str(theirs)


@pytest.mark.real_db
def test_a_wrong_code_says_so(server_url, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("RELAY_SERVER", server_url)
    with client() as c:
        r = c.post("/api/join", json={"code": "ZZZZZZ", "your_name": "Sam", "location": str(tmp_path)})
    assert r.status_code == 400 and "No project has that code." in r.json()["error"]
    assert [p.name for p in tmp_path.iterdir() if p.name != "home"] == []  # no folder was made


# --- Google sign-in (a real server, with a pretend Supabase) ---

PEOPLE = {"ana-code": "ana-token", "ben-code": "ben-token"}  # what Google sign-in "sends back" for each


@pytest.fixture
def google_server(db_url, db_schema):
    """The real server with Google sign-in on. Supabase is never called: tokens map to people here."""
    import threading

    import uvicorn

    from relay_server import main as server_main
    from relay_server.accounts import Identity
    from relay_server.config import Settings

    import uuid

    fresh = uuid.uuid4().hex  # new people for each test: the database is shared by the whole run
    people = {"ana-token": Identity(f"auth-ana-{fresh}", "ana@example.com", "Ana"),
              "ben-token": Identity(f"auth-ben-{fresh}", "ben@example.com", "Ben")}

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


def sign_in(c, who):
    """Press "Sign in with Google", then come back from Google the way the browser would."""
    from urllib.parse import parse_qs, urlsplit

    async def pretend_supabase(supabase_url, anon_key, code, verifier):
        assert supabase_url == "https://abc.supabase.co" and anon_key == "public-anon-key" and len(verifier) >= 43
        return PEOPLE[code]

    c.app.state.exchange = pretend_supabase
    started = c.post("/api/sign-in", json={})
    assert started.status_code == 200, started.text
    query = parse_qs(urlsplit(started.json()["url"]).query)
    assert query["provider"] == ["google"] and query["code_challenge_method"] == ["s256"]
    back = urlsplit(query["redirect_to"][0])
    assert back.hostname == "127.0.0.1" and back.path.startswith("/sign-in/done/")
    done = c.get(f"{back.path}?code={who}-code", follow_redirects=False)
    assert done.status_code == 303 and done.headers["location"] == f"/?signin=ok#{TOKEN}"


@pytest.mark.real_db
def test_sign_in_ask_to_join_and_the_owner_lets_them_in(google_server, tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_SERVER", google_server)
    ana_popups, ben_popups = [], []

    # Ana: signed out, so making a project asks her to sign in first.
    with client(popups=ana_popups) as c:
        state = c.get("/api/state").json()
        assert state["google"] is True and state["account"] is None
        refused = c.post("/api/projects", json={"name": "demo", "your_name": "Ana", "location": str(tmp_path / "a")})
        assert refused.status_code == 400 and "Sign in with Google" in refused.json()["error"]
        sign_in(c, "ana")
        assert c.get("/api/state").json()["account"] == {"email": "ana@example.com", "name": "Ana"}
        made = c.post("/api/projects", json={"name": "demo", "your_name": "Ana", "location": str(tmp_path / "a")})
        assert made.status_code == 200, made.text
        code, project_id = made.json()["code"], made.json()["id"]
    # The account token is kept in the Relay home, never in the project folder.
    account = config.load(tmp_path / "home", "account.json", None)
    assert account["email"] == "ana@example.com"
    assert account["account_token"] not in (tmp_path / "a" / "demo" / ".relay" / "settings.json").read_text()

    # Ben, on another computer: the code only asks.
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home2"))
    with client(popups=ben_popups) as c:
        sign_in(c, "ben")
        asked = c.post("/api/join", json={"code": code, "your_name": "Ben", "location": str(tmp_path / "b")})
        assert asked.status_code == 200 and asked.json()["waiting"] is True
        [waiting] = c.get("/api/state").json()["waiting"]
        assert waiting["status"] == "waiting" and waiting["code"] == code
        assert c.get("/api/state").json()["projects"] == [] and not (tmp_path / "b").exists()

    # Ana gets a pop-up and lets him in.
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home"))
    with client(popups=ana_popups) as c:
        _run(c, c.app.state.check_account())
        [asking] = c.get("/api/state").json()["asking"]
        assert asking["name"] == "Ben" and asking["email"] == "ben@example.com"
        assert any(title == "Ben wants to join demo" for title, _, _ in ana_popups)
        _run(c, c.app.state.check_account())
        assert sum(title == "Ben wants to join demo" for title, _, _ in ana_popups) == 1  # once, not every check
        assert c.post(f"/api/requests/{asking['request_id']}", json={"approve": True}).json() == {"status": "approved"}
        assert c.get("/api/state").json()["asking"] == []

    # Ben's next check: the folder appears and syncs, with a pop-up that opens it.
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home2"))
    with client(popups=ben_popups) as c:
        _run(c, c.app.state.check_account())
        state = c.get("/api/state").json()
        assert state["waiting"] == []
        [project] = state["projects"]
        assert project["id"] == project_id and project["folder"] == str(tmp_path / "b" / "demo")
        title, _, url = ben_popups[-1]
        assert title == "You're in demo" and url == f"http://127.0.0.1:5000/?open={project_id}"

        # Signing out forgets the account here; the project keeps syncing.
        assert c.post("/api/sign-out", json={}).status_code == 200
        state = c.get("/api/state").json()
        assert state["account"] is None and state["projects"][0]["syncing"]


@pytest.mark.real_db
def test_a_declined_request_says_so(google_server, tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_SERVER", google_server)
    with client() as c:
        # Cancelled on Google's page: it says so, and nothing is signed in.
        from urllib.parse import parse_qs, urlsplit
        other = c.post("/api/sign-in", json={"choose": True}).json()["url"]  # "Use another account"
        assert parse_qs(urlsplit(other).query)["prompt"] == ["select_account"]
        started = c.post("/api/sign-in", json={}).json()["url"]
        assert "prompt" not in parse_qs(urlsplit(started).query)
        back = urlsplit(parse_qs(urlsplit(started).query)["redirect_to"][0]).path
        done = c.get(f"{back}?error=access_denied&error_description=Cancelled+by+you", follow_redirects=False)
        assert done.headers["location"] == f"/?signin=Cancelled%20by%20you#{TOKEN}"
        assert c.get("/api/state").json()["account"] is None
        # A sign-in can only come back once.
        assert "expired" in c.get(f"{back}?code=ana-code", follow_redirects=False).headers["location"]

        sign_in(c, "ana")
        code = c.post("/api/projects", json={"name": "x", "your_name": "Ana",
                                             "location": str(tmp_path / "a")}).json()["code"]
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home2"))
    with client() as c:
        sign_in(c, "ben")
        request_id = c.post("/api/join", json={"code": code, "your_name": "Ben",
                                               "location": str(tmp_path / "b")}).json()["request_id"]
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home"))
    with client() as c:
        assert c.post(f"/api/requests/{request_id}", json={"approve": False}).json() == {"status": "declined"}
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home2"))
    popups = []
    with client(popups=popups) as c:
        _run(c, c.app.state.check_account())
        [waiting] = c.get("/api/state").json()["waiting"]
        assert waiting["status"] == "declined" and popups[-1][0] == "Your request to join was declined"
        assert c.post(f"/api/waiting/{request_id}/remove", json={}).status_code == 200
        assert c.get("/api/state").json()["waiting"] == []


def test_a_sign_in_this_app_didnt_start_is_refused():
    with client() as c:
        done = c.get("/sign-in/done/made-up?code=x", follow_redirects=False)
    assert done.status_code == 303 and "expired" in done.headers["location"]


def test_signing_in_needs_a_server_with_google(monkeypatch):
    monkeypatch.setenv("RELAY_SERVER", "http://127.0.0.1:9")  # nothing there, whatever runs on this computer
    with client() as c:
        r = c.post("/api/sign-in", json={})
    assert r.status_code == 400


def _run(c, work):
    """Run a coroutine on the app's own event loop (where its syncing tasks live)."""
    return c.portal.call(lambda: work)


# --- The ⋮ menu: Settings, Owner settings, Version control ---

def test_disconnecting_a_coding_agent_from_settings(tmp_path):
    folder = tmp_path / "shop"
    folder.mkdir()
    config.save(tmp_path / "home", local_app.FOLDERS_FILE, {"projects": [
        {"project_id": "p1", "name": "shop", "code": "ABC123", "folder": str(folder)}]})
    connect.connect(folder, "claude-code")
    with client() as c:
        assert c.get("/api/state").json()["projects"][0]["agents"]["claude-code"]
        done = c.post("/api/projects/p1/disconnect", json={"agent": "claude-code"})
        assert done.status_code == 200 and done.json() == {"agent": "claude-code", "name": "Claude Code"}
        assert not c.get("/api/state").json()["projects"][0]["agents"]["claude-code"]
        assert not (folder / ".mcp.json").exists()
        bad = c.post("/api/projects/p1/disconnect", json={"agent": "notepad"})
        assert bad.status_code == 400 and "doesn't know" in bad.json()["error"]
        assert c.post("/api/projects/nope/disconnect", json={"agent": "cursor"}).status_code == 400

@pytest.mark.real_db
def test_settings_and_owner_settings(server_url, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("RELAY_SERVER", server_url)
    with client() as c:
        made = c.post("/api/projects", json={"name": "demo", "your_name": "Alex", "location": str(tmp_path)}).json()
        base = f"/api/projects/{made['id']}"
        now = c.get(f"{base}/settings").json()
        # Made with a plain code: no owner, so anyone may change these (the menu shows Owner settings to all).
        assert now["owner"] is None and now["you_can_change"] and now["members"] == ["Alex"]
        assert now["share_prompts"] and now["restore_approval"] == "everyone" and now["history_days"] == 7

        changed = c.post(f"{base}/settings", json={"restore_approval": "affected", "history_days": 14}).json()
        assert changed["restore_approval"] == "affected" and changed["history_days"] == 14
        assert c.post(f"{base}/settings", json={"decision_mode": "anything"}).status_code == 422

        assert c.post(f"{base}/prompts", json={"share": False}).json() == {"share": False}
        assert c.get(f"{base}/settings").json()["share_prompts"] is False
        c.post(f"{base}/stop", json={})


@pytest.mark.real_db
def test_version_control_history_copies_and_restores(server_url, tmp_path, monkeypatch):  # noqa: F811
    import asyncio
    import uuid as uuidlib
    from uuid import UUID

    from relay_cli.api_client import ApiClient
    from relay_core.hashing import hash_bytes
    from relay_core.schemas import Moment, PublishChange, RestoreRequest, RestoreScope

    monkeypatch.setenv("RELAY_SERVER", server_url)
    opened = []
    monkeypatch.setattr(local_app, "_open_in_file_manager", opened.append)
    popups = []
    with client(popups=popups) as c:
        made = c.post("/api/projects", json={"name": "shop", "your_name": "Alex", "location": str(tmp_path)}).json()
        base, pid = f"/api/projects/{made['id']}", UUID(made["id"])
        c.post(f"{base}/stop", json={})  # this test writes through the server, not the folder
        url, alex_token = config.load_token(made["id"], home=tmp_path / "home")

        def write(data, base_version):
            return PublishChange(request_id=uuidlib.uuid4(), path="app.py", kind="write", base_version=base_version,
                                 content=data, content_hash=hash_bytes(data))

        async def history_happens():
            async with ApiClient(url) as anyone:
                sam = await anyone.join(made["code"], "Sam")
            async with ApiClient(url, alex_token, pid) as alex, ApiClient(url, sam.device_token, pid) as as_sam:
                await alex.publish(write(b"one\n", None))      # v1, Alex
                await as_sam.publish(write(b"two\n", 1))       # v2, Sam
                await alex.publish(write(b"three\n", 2))       # v3, Alex
                # Sam asks to go back to version 2: it undoes Alex's work, so it waits for Alex.
                await as_sam.ask_restore(RestoreRequest(scope=RestoreScope(files=["app.py"]), moment=Moment(version=2),
                                                        reason="three broke checkout"))
            return sam.device_token

        sam_token = asyncio.run(history_happens())

        assert c.get(f"{base}/files").json() == {"version": 3, "paths": ["app.py"]}
        versions = c.get(f"{base}/history", params={"path": "app.py"}).json()["versions"]
        assert [(v["version"], v["author"]) for v in versions] == [(3, "Alex"), (2, "Sam"), (1, "Alex")]
        old = c.get(f"{base}/old", params={"path": "app.py", "version": 1}).json()
        assert old["text"] == "one\n" and old["author"] == "Alex"

        # Open as a copy: next to the project, never inside it, and shown in the file manager.
        copied = c.post(f"{base}/copy", json={"version": 1}).json()
        folder = Path(copied["folder"])
        assert (folder / "app.py").read_bytes() == b"one\n" and opened == [folder]
        assert not folder.is_relative_to(Path(made["folder"]))
        assert "Choose the moment" in c.post(f"{base}/copy", json={}).json()["error"]

        # Sam's restore waits for Alex: a card and one pop-up.
        _run(c, c.app.state.check_restores())
        [project] = c.get("/api/state").json()["projects"]
        [waiting] = project["restores"]
        assert waiting["number"] == 1 and waiting["by"] == "Sam" and "back to version 2" in waiting["what"]
        assert len(popups) == 1 and "Sam asks to restore" in popups[0][0]
        _run(c, c.app.state.check_restores())
        assert len(popups) == 1  # once per restore
        [listed] = c.get(f"{base}/restores").json()["restores"]
        assert listed["for_you"] and listed["reason"] == "three broke checkout"

        done = c.post(f"{base}/restores/1/answer", json={"approve": True}).json()
        assert done["status"] == "applied"
        assert c.get("/api/state").json()["projects"][0]["restores"] == []  # checked again after answering

        # Alex's own request: a preview first, stored only when asked; then called off.
        preview = c.post(f"{base}/restores", json={"files": ["app.py"], "version": 1, "preview": True}).json()
        assert preview["status"] == "preview" and preview["number"] is None and preview["files"][0]["undoes"] == ["Sam"]
        asked = c.post(f"{base}/restores", json={"files": ["app.py"], "version": 1, "preview": False,
                                                 "reason": "back to the start"}).json()
        assert asked["status"] == "waiting" and asked["number"] == 2
        assert c.post(f"{base}/restores/2/cancel", json={}).json()["status"] == "cancelled"
        assert "Choose what to restore" in c.post(f"{base}/restores", json={"version": 1}).json()["error"]
        assert sam_token  # Sam's laptop is separate: its key never touched this computer's login.json


# --- The website: the quiet check (/hello) and the Sign in link (/start) (relay_server/install/welcome.html) ---

SITE = "https://relayhq.example"


def website_client(fingerprint_reply="same", url=SITE, hosts=None, stop_key=None):
    """The local app as a website's visitor sees it: no X-Relay-Token. fingerprint_reply is what the pretend
    server says its laptop code is: "same" (this code), another string, None (too old to say), False (unreachable)."""
    from relay_core.fingerprint import fingerprint

    app = local_app.create_app(TOKEN, hosts, local_app.LocalServer(url=url, port=-1), alert=lambda *p: None,
                               page_url="http://127.0.0.1:47621/", check_every=None, stop_key=stop_key)
    asked = []

    async def pretend(server_url):
        asked.append(server_url)
        return fingerprint() if fingerprint_reply == "same" else fingerprint_reply

    app.state.server_fingerprint = pretend
    google = []

    async def pretend_google(port):
        google.append(port)
        return "https://project.supabase.example/auth/v1/authorize?provider=google"

    app.state.begin_sign_in = pretend_google
    http = TestClient(app, follow_redirects=False)
    http.asked, http.google = asked, google
    return http


def test_hello_tells_only_this_computers_server():
    from relay_core.fingerprint import fingerprint

    http = website_client()
    mine = http.get("/hello", headers={"Origin": SITE})
    assert mine.json()["fingerprint"] == fingerprint() and mine.json()["app"] == "relay"
    assert mine.headers["access-control-allow-origin"] == SITE
    other = http.get("/hello", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in other.headers  # the browser won't let that site read it
    assert other.json()["signed_in"] is None  # and nothing about the account is in it anyway


def test_browser_preflight_is_answered_for_the_server_only():
    http = website_client()
    ok = http.options("/hello", headers={"Origin": SITE, "Access-Control-Request-Method": "GET",
                                         "Access-Control-Request-Private-Network": "true"})
    assert ok.status_code == 204 and ok.headers["access-control-allow-private-network"] == "true"
    assert http.options("/hello", headers={"Origin": "https://evil.example"}).status_code == 403
    assert http.post("/open", headers={"Origin": SITE}).status_code in (404, 405)  # the old button is gone


def test_start_opens_the_page_with_its_secret_only_in_the_part_after_the_hash():
    http = website_client()
    plain = http.get("/start")
    assert plain.status_code == 303 and plain.headers["location"] == f"/#{TOKEN}"
    signin = http.get("/start?signin=1")
    assert signin.headers["location"].startswith("https://project.supabase.example/")  # straight to Google
    assert signin.headers["cache-control"] == "no-store"
    assert http.asked == []  # not from the website: nothing to check


def test_start_treats_an_odd_signin_value_as_no():
    http = website_client()
    for odd in ("<b>", "maybe", "0", ""):
        reply = http.get("/start", params={"signin": odd})
        assert reply.status_code == 303 and reply.headers["location"] == f"/#{TOKEN}", odd
    assert http.get("/start", params={"signin": "yes"}).headers["location"].startswith("https://project.supabase")


def test_a_hidden_relay_wont_run_on_another_port(monkeypatch, capsys):
    from relay_cli import background

    monkeypatch.setattr(background, "running", lambda timeout=1.0: False)
    monkeypatch.setattr(local_app, "_free_port", lambda: 50123)  # 47621 taken by something else
    with pytest.raises(SystemExit) as stopped:
        local_app.run(open_browser=False, hidden=True)
    assert stopped.value.code == 1 and "isn't starting" in capsys.readouterr().out


def test_start_can_bring_the_new_secret_back_to_the_admin_page():
    http = website_client()
    assert http.get("/start", params={"to": "admin"}).headers["location"] == f"/admin#{TOKEN}"
    for elsewhere in ("https://evil.example", "//evil.example", "/admin/../x", "ADMIN"):
        assert http.get("/start", params={"to": elsewhere}).headers["location"] == f"/#{TOKEN}"


def test_the_admin_page_fetches_a_fresh_secret_once_when_its_saved_one_is_stale():
    page = local_app.ADMIN_PAGE.read_text(encoding="utf-8")
    assert 'location.replace("/start?to=admin")' in page
    assert 'localStorage.setItem("relayToken", fromLink)' in page
    assert 'sessionStorage.getItem("relayAdminRetried")' in page  # once: never a loop


def test_start_skips_google_when_already_signed_in(monkeypatch):
    monkeypatch.setattr(local_app, "signed_in", lambda url: {"email": "ana@example.com"})
    http = website_client()
    assert http.get("/start?signin=1").headers["location"] == f"/#{TOKEN}"
    assert http.google == []


def test_start_lets_the_page_explain_when_sign_in_cant_begin():
    http = website_client()

    async def no_google(port):
        raise local_app.Problem("This Relay server doesn't have Google sign-in set up.")

    http.app.state.begin_sign_in = no_google
    assert http.get("/start?signin=1").headers["location"] == f"/?go=signin#{TOKEN}"


def test_start_from_the_website_checks_the_server_and_the_code_first():
    http = website_client()
    reply = http.get("/start", params={"signin": "1", "server": SITE})
    assert reply.status_code == 303 and reply.headers["location"].startswith("https://project.supabase.example/")
    assert http.asked == [SITE]
    stale = website_client("0123456789ab")
    stale.get("/start", params={"signin": "1", "server": SITE})
    assert stale.google == []  # out of date: never sent to Google
    # The same server, written differently, is still the same server.
    for same in ("https://RelayHQ.example", "https://relayhq.example/", "https://relayhq.example/anything",
                 "https://relayhq.example:443", "HTTPS://relayhq.example"):
        assert website_client().get("/start", params={"server": same}).status_code == 303, same


def test_start_says_when_relay_is_out_of_date():
    reply = website_client("0123456789ab").get("/start", params={"signin": "1", "server": SITE})
    assert reply.status_code == 409 and TOKEN not in reply.text
    assert "out of date" in reply.text
    assert f"{SITE}/install.ps1" in reply.text or f"{SITE}/install.sh" in reply.text


def test_start_says_when_the_server_cant_be_reached():
    reply = website_client(False).get("/start", params={"server": SITE})
    assert reply.status_code == 409 and "can&#x27;t reach its server" in reply.text and TOKEN not in reply.text


def test_start_goes_on_with_a_server_too_old_to_say():
    assert website_client(None).get("/start", params={"server": SITE}).status_code == 303


def test_start_from_another_website_never_suggests_its_address():
    for other in ("https://evil.example", "http://relayhq.example", "https://relayhq.example.evil.example",
                  "javascript:alert(1)", "", "relayhq.example"):
        http = website_client()
        reply = http.get("/start", params={"signin": "1", "server": other})
        assert reply.status_code == 409, other
        assert "different server" in reply.text and TOKEN not in reply.text
        if other:  # no command naming a stranger's server
            assert f"relay use-server {other}" not in reply.text, other
        assert http.asked == []  # and it never asked that server anything


def test_start_shows_odd_addresses_as_text_not_page_code():
    nasty = 'https://x.example/"><script>alert(1)</script>'
    reply = website_client().get("/start", params={"server": nasty})
    assert "<script>alert" not in reply.text and reply.status_code == 409
    huge = website_client().get("/start", params={"server": "https://" + "a" * 20000 + ".example"})
    assert huge.status_code == 409 and len(huge.text) < 5000  # a long address doesn't make a long page


def test_no_other_site_can_show_relay_inside_its_page():
    http = website_client()
    for path in ("/", "/start", "/hello"):
        reply = http.get(path)
        assert reply.headers["x-frame-options"] == "DENY", path
        assert "frame-ancestors 'none'" in reply.headers["content-security-policy"], path


def test_start_keeps_the_host_check():
    http = website_client(hosts={"127.0.0.1:47621"})
    assert http.get("/start", headers={"host": "evil.example"}).status_code == 403
    assert http.get("/start", headers={"host": "127.0.0.1:47621"}).status_code == 303


def test_a_server_on_this_computer_works_like_the_hosted_one():
    http = website_client(url="http://127.0.0.1:8000")
    assert http.get("/start", params={"server": "http://127.0.0.1:8000"}).status_code == 303
    assert http.get("/start", params={"server": "http://127.0.0.1:9999"}).status_code == 409
    assert http.get("/hello", headers={"Origin": "http://127.0.0.1:8000"}).headers["access-control-allow-origin"]


def test_quit_needs_the_stop_key():
    http = website_client(stop_key="the-key")
    quits = []
    http.app.state.quit = lambda: quits.append(1)
    assert http.post("/quit").status_code == 403
    assert http.post("/quit", headers={"X-Relay-Stop": "wrong"}).status_code == 403
    assert http.get("/quit").status_code == 405
    assert quits == []
    import os

    assert http.post("/quit", headers={"X-Relay-Stop": "the-key"}).json() == {"ok": True, "pid": os.getpid()}
    assert quits == [1]
    no_key = website_client()
    no_key.app.state.quit = lambda: quits.append(2)
    assert no_key.post("/quit", headers={"X-Relay-Stop": ""}).status_code == 403 and quits == [1]


def test_relay_app_opens_the_running_one_instead_of_starting_another(monkeypatch):
    from relay_cli import background

    opened = []
    monkeypatch.setattr(background, "running", lambda timeout=1.0: True)
    monkeypatch.setattr(local_app.webbrowser, "open", opened.append)
    monkeypatch.setattr(local_app, "_free_port", lambda: pytest.fail("started a second Relay"))
    local_app.run(open_browser=True)
    assert opened == ["http://127.0.0.1:47621/start"]
    local_app.run(open_browser=False)
    assert len(opened) == 1


async def test_server_fingerprint_reads_the_servers_answer(monkeypatch):
    replies = {"/fingerprint": httpx.Response(200, json={"fingerprint": "abc123abc123"})}

    def handler(request):
        return replies.get(request.url.path, httpx.Response(404))

    real = httpx.AsyncClient
    monkeypatch.setattr(local_app.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **{k: v for k, v in kw.items() if k != "verify"}))
    assert await local_app._server_fingerprint("https://relayhq.example") == "abc123abc123"
    replies["/fingerprint"] = httpx.Response(404)
    assert await local_app._server_fingerprint("https://relayhq.example") is None
    replies["/fingerprint"] = httpx.Response(500)
    assert await local_app._server_fingerprint("https://relayhq.example") is False
    replies["/fingerprint"] = httpx.Response(200, text="not json")
    assert await local_app._server_fingerprint("https://relayhq.example") is False

    def down(request):
        raise httpx.ConnectError("no network")

    monkeypatch.setattr(local_app.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(down), **{k: v for k, v in kw.items() if k != "verify"}))
    assert await local_app._server_fingerprint("https://relayhq.example") is False


def test_relay_app_prefers_the_port_the_website_looks_at():
    from relay_core.fingerprint import LOCAL_APP_PORT

    with socket.socket() as taken:
        try:
            taken.bind(("127.0.0.1", LOCAL_APP_PORT))
        except OSError:
            pytest.skip("another Relay is using the port right now")
        assert local_app._free_port() != LOCAL_APP_PORT  # taken: any other free port
    assert local_app._free_port() == LOCAL_APP_PORT


def test_the_page_follows_the_websites_sign_in():
    page = local_app.PAGE.read_text(encoding="utf-8")
    assert 'params.get("go") === "signin"' in page and "followWebsite" in page
    # A server without sign-in goes straight in too: no second welcome page with Open Relay (Dec 22 bug).
    assert 'else if (state.google === false) { fromWebsite = false; enter(); }' in page


# --- Pause, Resume, Quit (the buttons at the top of the page) ---

def test_pause_stops_syncing_and_resume_starts_it_again(server_url, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("RELAY_SERVER", server_url)
    with client() as c:
        made = c.post("/api/projects", json={"name": "demo", "your_name": "Alex", "location": str(tmp_path / "a")}).json()
        assert c.get("/api/state").json()["projects"][0]["syncing"]
        assert c.post("/api/pause", json={}).json() == {"paused": True}
        state = c.get("/api/state").json()
        assert state["paused"] and not state["projects"][0]["syncing"]
        # While paused, nothing starts: not a project's own Start button...
        refused = c.post(f"/api/projects/{made['id']}/start", json={})
        assert refused.status_code == 400 and "paused" in refused.json()["error"]
        assert not c.get("/api/state").json()["projects"][0]["syncing"]
        assert c.post("/api/pause", json={}).json() == {"paused": True}  # twice is fine
        assert c.post("/api/resume", json={}).json() == {"paused": False}
        state = c.get("/api/state").json()
        assert not state["paused"] and state["projects"][0]["syncing"]
        assert c.post("/api/resume", json={}).json() == {"paused": False}  # twice is fine


def _arrives(path, seconds=20):
    for _ in range(int(seconds * 4)):
        if path.exists():
            return path.read_text()
        time.sleep(0.25)
    return None


def test_changes_around_a_pause_are_never_lost(server_url, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("RELAY_SERVER", server_url)
    with client() as c:
        made = c.post("/api/projects", json={"name": "demo", "your_name": "Alex", "location": str(tmp_path / "a")}).json()
        folder = Path(made["folder"])
        time.sleep(1)
        (folder / "seen.txt").write_text("noticed before the pause")
        time.sleep(2)  # Relay has noticed it: pausing sends it first
        (folder / "late.txt").write_text("written the same moment as Pause")
        assert c.post("/api/pause", json={}).status_code == 200
        (folder / "paused.txt").write_text("written while paused")
        time.sleep(1)
        monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home2"))
        with client() as other:  # a teammate's computer
            joined = other.post("/api/join", json={"code": made["code"], "your_name": "Sam",
                                                   "location": str(tmp_path / "b")}).json()
            theirs = Path(joined["folder"])
            assert _arrives(theirs / "seen.txt") == "noticed before the pause"
            assert not (theirs / "paused.txt").exists()  # paused means paused
            monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home"))
            assert c.post("/api/resume", json={}).status_code == 200
            # Resume looks over the folder, so nothing written around or during the pause is lost.
            assert _arrives(theirs / "late.txt") == "written the same moment as Pause"
            assert _arrives(theirs / "paused.txt") == "written while paused"


def test_paused_stays_paused_after_a_restart():
    with client() as c:
        c.post("/api/pause", json={})
    started = []
    with client() as c:  # Relay starting again (at log-in, say)
        assert c.get("/api/state").json()["paused"]
        c.app.state.folders.start = started.append  # nothing should even try
        assert c.post("/api/resume", json={}).status_code == 200
    with client() as c:
        assert not c.get("/api/state").json()["paused"]


def test_pause_resume_and_quit_need_the_pages_secret():
    app = local_app.create_app(TOKEN, None, never_starts_a_server(), alert=lambda *p: None, check_every=None)
    quits = []
    app.state.quit = lambda: quits.append(1)
    stranger = TestClient(app)
    for path in ("/api/pause", "/api/resume", "/api/quit"):
        assert stranger.post(path, json={}).status_code == 403, path
    assert quits == [] and not app.state.folders.paused
    assert TestClient(app, headers={"X-Relay-Token": TOKEN}).post("/api/quit", json={}).json() == {"ok": True}
    assert quits == [1]


def test_paused_folders_never_start():
    folders = local_app.Folders()
    folders.paused = True
    folders.start("not-even-a-known-project")  # doesn't look it up, doesn't start
    assert folders.syncing == {}


async def test_paused_relay_skips_the_background_checks(monkeypatch):
    app = local_app.create_app(TOKEN, None, never_starts_a_server(), alert=lambda *p: None, check_every=0.01)
    app.state.folders.paused = True
    asked = []
    monkeypatch.setattr(local_app, "known_projects", lambda: asked.append(1) or [])
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0.15)
    assert len(asked) <= 1  # at most open_relay's one look; never the repeated checks


def test_the_page_has_pause_quit_and_start_buttons():
    page = local_app.PAGE.read_text(encoding="utf-8")
    for needed in ('id="pauseBtn"', 'id="quitBtn"', 'id="quitWelcome"', 'id="pausedBar"', 'id="resumeBtn"',
                   '"/api/pause"', '"/api/resume"', '"/api/quit"', "state.server.url"):
        assert needed in page, needed
    assert 'id="off"' not in page  # no separate "off" page: Quit goes to the website, where Start Relay is
    assert ".pausedbar[hidden] { display: none; }" in page  # hidden until needed (Dec 22 bug)


@pytest.mark.real_db
def test_your_projects_follow_your_account_to_another_computer(google_server, tmp_path, monkeypatch):
    """Dec 22: signed in on a new laptop, the list was empty, though the account was in a project."""
    monkeypatch.setenv("RELAY_SERVER", google_server)
    with client() as c:
        sign_in(c, "ana")
        made = c.post("/api/projects", json={"name": "demo", "your_name": "Ana", "location": str(tmp_path / "a")}).json()
        _run(c, c.app.state.check_account())
        assert c.get("/api/state").json()["elsewhere"] == []  # set up here already

    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home2"))  # Ana's other laptop
    with client() as c:
        assert c.get("/api/state").json()["elsewhere"] == []  # not signed in: nothing to show
        sign_in(c, "ana")
        _run(c, c.app.state.check_account())
        [other] = c.get("/api/state").json()["elsewhere"]
        assert other == {"id": made["id"], "name": "demo", "code": made["code"], "owner": True}
        # "Set up here": joining again needs nobody's OK.
        joined = c.post("/api/join", json={"code": other["code"], "your_name": "Ana", "location": str(tmp_path / "b")})
        assert joined.status_code == 200 and joined.json()["waiting"] is False
        state = c.get("/api/state").json()
        assert state["elsewhere"] == [] and [p["id"] for p in state["projects"]] == [made["id"]]
        assert (tmp_path / "b" / "demo").is_dir()
