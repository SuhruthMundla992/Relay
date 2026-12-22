"""Tests for the relay commands (relay_cli/main.py). See planning/plan/tests/test_commands.md.

The commands are run the way a person types them. The real-server cases run with: pytest --db
"""

import asyncio
import threading
import time
import uuid

import pytest
import uvicorn
from typer.testing import CliRunner

from relay_cli import config
from relay_cli.api_client import ApiClient
from relay_cli.main import app
from relay_core.hashing import hash_bytes
from relay_core.schemas import PublishChange
from relay_server import main as server_main
from relay_server.config import Settings

runner = CliRunner()


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    """Each test gets its own login.json, never the real one."""
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("RELAY_SERVER", raising=False)


def relay(*args):
    return runner.invoke(app, [str(a) for a in args])


# --- No server needed ---

def test_help_lists_the_commands():
    out = relay("--help").output
    for command in ("create", "join", "up", "status", "resolve", "settings", "mcp", "connect", "prompts"):
        assert command in out


@pytest.mark.parametrize("args", [("status",), ("up",), ("resolve", "a.py", "mine")])
def test_a_folder_that_isnt_linked_says_what_to_do(tmp_path, args):
    result = relay(*args, "--folder", tmp_path)
    assert result.exit_code == 1 and "relay create" in result.output


def test_an_unencrypted_server_is_refused(tmp_path):
    result = relay("create", "demo", "--name", "Alex", "--folder", tmp_path, "--server", "http://relay.example")
    assert result.exit_code == 1 and "https://" in result.output


def test_a_server_that_isnt_running_says_so(tmp_path):
    result = relay("create", "demo", "--name", "Alex", "--folder", tmp_path, "--server", "http://127.0.0.1:9")
    assert result.exit_code == 1 and "Can't reach the Relay server" in result.output


def linked_here(tmp_path):
    """A linked folder without a server: enough for commands that only touch the folder."""
    from relay_cli.daemon import link_folder

    folder = tmp_path / "project"
    folder.mkdir()
    link_folder(folder, uuid.uuid4(), "http://127.0.0.1:9", "token", home=tmp_path / "home")
    return folder


def test_connect_shows_the_changes_and_asks_first(tmp_path):
    folder = linked_here(tmp_path)
    said_no = runner.invoke(app, ["connect", "claude-code", "--folder", str(folder)], input="n\n")
    assert said_no.exit_code == 1 and "Nothing was changed." in said_no.output
    assert ".mcp.json (new)" in said_no.output and "relay hook prompt --agent claude-code" in said_no.output
    assert not (folder / ".mcp.json").exists() and not (folder / ".claude").exists()
    said_yes = runner.invoke(app, ["connect", "claude-code", "--folder", str(folder)], input="y\n")
    assert said_yes.exit_code == 0 and "trust this folder" in said_yes.output
    assert (folder / ".mcp.json").exists() and (folder / ".claude" / "settings.json").exists()
    again = relay("connect", "claude-code", "--folder", folder)
    assert again.exit_code == 0 and "Nothing to change." in again.output


def test_connect_several_agents_at_once_and_refuse_unknown_ones(tmp_path):
    folder = linked_here(tmp_path)
    done = relay("connect", "codex", "copilot", "--folder", folder, "--yes")
    assert done.exit_code == 0 and "Codex: connected." in done.output and "GitHub Copilot: connected." in done.output
    unknown = relay("connect", "notepad", "--folder", folder, "--yes")
    assert unknown.exit_code == 1 and "can't connect" in unknown.output


def test_disconnect_shows_the_changes_and_asks_first(tmp_path):
    from relay_cli import connect

    folder = linked_here(tmp_path)
    assert "Not connected" in relay("disconnect", "cursor", "--folder", folder).output
    connect.connect(folder, "cursor")
    no = runner.invoke(app, ["disconnect", "cursor", "--folder", str(folder)], input="n\n")
    assert no.exit_code == 1 and ".cursor/mcp.json: deleted" in no.output and "Nothing was changed" in no.output
    assert connect.connected(folder)["cursor"]
    done = relay("disconnect", "cursor", "--yes", "--folder", folder)
    assert done.exit_code == 0 and "Cursor: disconnected" in done.output
    assert not connect.connected(folder)["cursor"]
    assert "doesn't know" in relay("disconnect", "notepad", "--folder", folder).output


def test_prompts_takes_only_on_or_off(tmp_path):
    result = relay("prompts", "maybe", "--folder", linked_here(tmp_path))
    assert result.exit_code == 1 and "relay prompts on" in result.output


def test_resolve_only_takes_mine_or_theirs(tmp_path):
    result = relay("resolve", "a.py", "both", "--folder", tmp_path)
    assert result.exit_code == 1 and "mine" in result.output


# --- The real server, running in its own thread (the commands start their own event loops) ---

@pytest.mark.parametrize("args", [("create", "demo"), ("join", "ABCDEF")])
def test_another_server_is_refused_before_anything_is_sent(tmp_path, monkeypatch, args):
    # Checked only when saving the key, the server had already added the person (Dec 20 test).
    config.save_login("p1", "tok", "https://old.example", home=tmp_path / "home")
    monkeypatch.setattr("relay_cli.main.ApiClient", lambda *a, **k: pytest.fail("it contacted the server"))
    result = relay(*args, "--name", "Sam", "--folder", tmp_path, "--server", "https://new.example")
    assert result.exit_code == 1 and "already using https://old.example" in result.output
    assert "Traceback" not in result.output and not (tmp_path / ".relay").exists()


@pytest.fixture
def server_url(db_url, db_schema):
    settings = Settings(_env_file=None, DATABASE_URL=db_url, RELAY_DEV_MODE=True)
    running = uvicorn.Server(uvicorn.Config(server_main.create_app(settings, schema=db_schema),
                                            host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=running.run, daemon=True)
    thread.start()
    for _ in range(500):
        if running.started:
            break
        time.sleep(0.02)
    assert running.started, "the server didn't start"
    try:
        yield f"http://127.0.0.1:{running.servers[0].sockets[0].getsockname()[1]}"
    finally:
        running.should_exit = True
        thread.join(10)


def code_from(output):
    return output.split("relay join ")[1].split()[0]


@pytest.mark.real_db
def test_create_join_and_status(server_url, tmp_path):
    alex, sam = tmp_path / "alex", tmp_path / "sam"
    made = relay("create", "demo", "--name", "Alex", "--folder", alex, "--server", server_url)
    assert made.exit_code == 0, made.output
    code = code_from(made.output)
    assert len(code) == 6

    joined = relay("join", code.lower(), "--name", "Sam", "--folder", sam, "--server", server_url)
    assert joined.exit_code == 0, joined.output

    shown = relay("status", "--folder", sam)
    assert shown.exit_code == 0 and server_url in shown.output and "not running" in shown.output
    assert "Nothing waiting." in shown.output
    # The token is in login.json, never in the project folder.
    token = config.load(tmp_path / "home", "login.json", {})["projects"]
    assert all(t not in (sam / ".relay" / "settings.json").read_text() for t in token.values())


@pytest.mark.real_db
def test_settings_show_and_change_the_decision_mode(server_url, tmp_path):
    alex = tmp_path / "alex"
    assert relay("create", "demo", "--name", "Alex", "--folder", alex, "--server", server_url).exit_code == 0
    shown = relay("settings", "--folder", alex)
    assert shown.exit_code == 0 and "mixed" in shown.output and "7 days" in shown.output
    changed = relay("settings", "--decisions", "free", "--history-days", "14", "--folder", alex)
    assert changed.exit_code == 0 and "free" in changed.output and "14 days" in changed.output
    wrong = relay("settings", "--decisions", "anything", "--folder", alex)
    assert wrong.exit_code == 1 and "free, mixed or strict" in wrong.output


@pytest.mark.real_db
def test_prompts_on_and_off(server_url, tmp_path):
    alex = tmp_path / "alex"
    assert relay("create", "demo", "--name", "Alex", "--folder", alex, "--server", server_url).exit_code == 0
    shown = relay("prompts", "--folder", alex)
    assert shown.exit_code == 0 and "Prompts: shared." in shown.output
    off = relay("prompts", "off", "--folder", alex)
    assert off.exit_code == 0 and "not shared" in off.output
    assert "not shared" in relay("prompts", "--folder", alex).output
    assert "Prompts: shared." in relay("prompts", "on", "--folder", alex).output


@pytest.mark.real_db
def test_a_wrong_code_says_so(server_url, tmp_path):
    result = relay("join", "ZZZZZZ", "--name", "Sam", "--folder", tmp_path, "--server", server_url)
    assert result.exit_code == 1 and "No project has that code." in result.output


@pytest.mark.real_db
def test_resolving_a_paused_file(server_url, tmp_path):
    alex, sam = tmp_path / "alex", tmp_path / "sam"
    code = code_from(relay("create", "demo", "--name", "Alex", "--folder", alex, "--server", server_url).output)
    relay("join", code, "--name", "Sam", "--folder", sam, "--server", server_url)
    project_id = uuid.UUID(config.load(sam, "settings.json", {})["project_id"])
    tokens = config.load(tmp_path / "home", "login.json", {})["projects"]

    async def clash():
        # Both people need different logins; login.json holds one per project, so ask the server directly.
        async with ApiClient(server_url) as anyone:
            kim = await anyone.join(code, "Kim")
        async with ApiClient(server_url, kim.device_token, project_id) as as_kim, \
                ApiClient(server_url, tokens[str(project_id)], project_id) as as_sam:
            def write(data, base=None):
                return PublishChange(request_id=uuid.uuid4(), path="a.py", kind="write", base_version=base,
                                     content=data, content_hash=hash_bytes(data))
            await as_kim.publish(write(b"base\n"))
            await as_kim.publish(write(b"kim\n", base=1))
            return await as_sam.publish(write(b"sam\n", base=1))

    conflict = asyncio.run(clash())
    config.save(sam, "held.json", {"a.py": {"conflict_id": str(conflict.conflict_id), "held_hash": None,
                                            "summary": ""}})
    assert "Paused:   a.py" in relay("status", "--folder", sam).output
    assert "isn't paused" in relay("resolve", "b.py", "mine", "--folder", sam).output
    done = relay("resolve", "a.py", "mine", "--folder", sam)
    assert done.exit_code == 0 and "Decided: mine" in done.output, done.output
    again = relay("resolve", "a.py", "theirs", "--folder", sam)
    assert "Decided: mine" in again.output  # the first decision stands


def test_use_server_is_remembered_for_later_commands(tmp_path):
    out = relay("use-server", "https://relay-team.fly.dev")
    assert out.exit_code == 0 and "https://relay-team.fly.dev" in out.output
    assert config.default_server(tmp_path / "home") == "https://relay-team.fly.dev"
    refused = relay("use-server", "http://relay.example")
    assert refused.exit_code == 1 and "https://" in refused.output
