"""Tests for the Relay app (relay_cli/local_app.py). See plan/tests/test_app.md.

The page's buttons are pressed by sending what the page sends. The real-server cases run with: pytest --db
"""

import socket
import sys
import time

import pytest
from fastapi.testclient import TestClient
from test_commands import server_url  # noqa: F401  (a fixture: the real server in its own thread)

from relay_cli import config, local_app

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
        assert shown["agents"]["claude-code"] and not shown["agents"]["cursor"]

        # Connecting another one later, from the project's panel.
        later = c.post(f"/api/projects/{made['id']}/connect", json={"agent": "cursor"})
        assert later.status_code == 200 and later.json()["name"] == "Cursor"
        assert c.get("/api/state").json()["projects"][0]["agents"]["cursor"]
        bad = c.post(f"/api/projects/{made['id']}/connect", json={"agent": "notepad"})
        assert bad.status_code == 400 and "can't connect" in bad.json()["error"]
        c.post(f"/api/projects/{made['id']}/stop", json={})


def test_the_page_is_told_which_agents_can_be_connected():
    with client() as c:
        choices = c.get("/api/state").json()["agent_choices"]
    assert [a["key"] for a in choices] == ["claude-code", "cursor", "codex", "antigravity"]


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
    assert done.status_code == 303 and done.headers["location"] == "/?signin=ok"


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
        started = c.post("/api/sign-in", json={}).json()["url"]
        back = urlsplit(parse_qs(urlsplit(started).query)["redirect_to"][0]).path
        done = c.get(f"{back}?error=access_denied&error_description=Cancelled+by+you", follow_redirects=False)
        assert done.headers["location"] == "/?signin=Cancelled%20by%20you"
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


def test_signing_in_needs_a_server_with_google():
    with client() as c:
        r = c.post("/api/sign-in", json={})
    assert r.status_code == 400


def _run(c, work):
    """Run a coroutine on the app's own event loop (where its syncing tasks live)."""
    return c.portal.call(lambda: work)
