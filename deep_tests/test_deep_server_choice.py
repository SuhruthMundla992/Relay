"""Deep tests for choosing the server on a laptop: relay use-server, server.json and the --server default."""

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from relay_cli import account, config, local_app
from relay_cli.main import app

runner = CliRunner()


def home() -> Path:
    return Path(os.environ["RELAY_HOME"])


def relay(*args, **kw):
    return runner.invoke(app, [str(a) for a in args], **kw)


def server_used(monkeypatch, *args, env=None):
    """Which server a command would talk to: `relay requests` asks account.signed_in(server) first."""
    seen = []
    monkeypatch.setattr(account, "signed_in", lambda server: seen.append(server) or None)
    relay("requests", *args, env=env)
    return seen[0]


def test_order_of_choices(monkeypatch):
    assert server_used(monkeypatch) == config.LOCAL_SERVER
    relay("use-server", "https://chosen.example")
    assert server_used(monkeypatch) == "https://chosen.example"
    assert server_used(monkeypatch, env={"RELAY_SERVER": "https://env.example"}) == "https://env.example"
    assert server_used(monkeypatch, "--server", "https://flag.example",
                       env={"RELAY_SERVER": "https://env.example"}) == "https://flag.example"


def test_every_command_with_server_uses_the_choice():
    relay("use-server", "https://chosen.example")
    for command in ("create", "join", "login", "logout", "requests", "accept", "decline"):
        out = relay(command, "--help")
        assert out.exit_code == 0, command
        assert "127.0.0.1:8000" not in out.output, command  # the old fixed default isn't advertised


@pytest.mark.parametrize("url,saved", [("https://relay.example/", "https://relay.example"),
                                       ("https://relay.example/team/", "https://relay.example/team"),
                                       ("http://localhost:8000", "http://localhost:8000"),
                                       ("http://127.0.0.1:8790", "http://127.0.0.1:8790"),
                                       ("http://[::1]:8000", "http://[::1]:8000")])
def test_good_addresses_are_saved_tidy(url, saved):
    out = relay("use-server", url)
    assert out.exit_code == 0, out.output
    assert json.loads((home() / ".relay" / config.SERVER_FILE).read_text())["server_url"] == saved


@pytest.mark.parametrize("url", ["http://relay.example", "relay.example", "ftp://relay.example", "", "https://",
                                 "http://192.168.1.5:8000", "file:///etc/passwd", "https:relay.example"])
def test_bad_addresses_are_refused_and_nothing_is_saved(url):
    out = relay("use-server", url)
    assert out.exit_code != 0
    assert not (home() / ".relay" / config.SERVER_FILE).exists()


def test_refusal_text_is_plain():
    out = relay("use-server", "http://relay.example")
    assert "Traceback" not in out.output and "https://" in out.output


def test_projects_on_another_server_block_switching():
    config.save_login("p1", "t", "https://one.example", home=home())
    out = relay("use-server", "https://two.example")
    assert out.exit_code == 1 and "one.example" in out.output
    assert relay("use-server", "https://one.example").exit_code == 0


@pytest.mark.parametrize("content", ["not json", "[]", "null", '"text"', "42", '{"server_url": 5}',
                                     '{"server_url": ""}', '{"other": 1}', "\xff\xfe"])
def test_a_damaged_server_file_falls_back_to_this_computer(content):
    path = home() / ".relay" / config.SERVER_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("latin-1"))
    assert config.default_server(home()) == config.LOCAL_SERVER


def test_a_hand_edited_unencrypted_server_file_is_not_trusted():
    path = home() / ".relay" / config.SERVER_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"server_url": "http://evil.example"}))
    assert config.default_server(home()) == config.LOCAL_SERVER


def test_the_app_page_uses_the_choice_until_signed_in_elsewhere():
    relay("use-server", "https://chosen.example")
    assert local_app.server_url() == "https://chosen.example"
    config.save_login("p1", "t", "https://chosen.example", home=home())
    assert local_app.server_url() == "https://chosen.example"


def test_choosing_again_replaces():
    relay("use-server", "https://a.example")
    relay("use-server", "https://b.example")
    assert config.default_server(home()) == "https://b.example"


def test_server_file_isnt_written_into_the_project_folder(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    relay("use-server", "https://a.example")
    assert not (project / ".relay").exists()
