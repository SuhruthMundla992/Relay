"""Connecting a coding agent: Relay's MCP server goes into that agent's settings file in the project folder."""

import json
import tomllib

import pytest

from relay_cli import connect


def test_claude_code_gets_a_mcp_json_that_starts_relay_in_the_project_folder(tmp_path):
    agent = connect.connect(tmp_path, "claude-code")
    settings = json.loads((tmp_path / ".mcp.json").read_text())
    assert settings == {"mcpServers": {"relay": {
        "command": "relay", "args": ["mcp", "--folder", ".", "--agent", "Claude Code"]}}}
    assert "allow" in agent.note
    assert connect.connected(tmp_path)["claude-code"]


def test_the_folder_is_never_a_full_path_because_the_file_syncs_to_teammates(tmp_path):
    for key in connect.AGENTS:
        connect.connect(tmp_path, key)
    for key, agent in connect.AGENTS.items():
        text = (tmp_path / agent.file).read_text()
        assert str(tmp_path) not in text and str(tmp_path).replace("\\", "\\\\") not in text, key


def test_cursor_uses_its_own_name_for_the_project_folder(tmp_path):
    connect.connect(tmp_path, "cursor")
    server = json.loads((tmp_path / ".cursor" / "mcp.json").read_text())["mcpServers"]["relay"]
    assert server["args"] == ["mcp", "--folder", "${workspaceFolder}", "--agent", "Cursor"]


def test_other_servers_in_the_file_are_kept(tmp_path):
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"github": {"command": "gh-mcp"}}, "other": 1}))
    connect.connect(tmp_path, "claude-code")
    settings = json.loads((tmp_path / ".mcp.json").read_text())
    assert settings["mcpServers"]["github"] == {"command": "gh-mcp"} and settings["other"] == 1
    assert "relay" in settings["mcpServers"]


def test_connecting_twice_changes_nothing(tmp_path):
    connect.connect(tmp_path, "claude-code")
    first = (tmp_path / ".mcp.json").read_text()
    connect.connect(tmp_path, "claude-code")
    assert (tmp_path / ".mcp.json").read_text() == first


def test_a_file_relay_cant_read_is_left_alone_and_the_message_says_what_to_add(tmp_path):
    (tmp_path / ".mcp.json").write_text("{ // a comment\n}")
    with pytest.raises(connect.CantConnect, match='"relay"'):
        connect.connect(tmp_path, "claude-code")
    assert (tmp_path / ".mcp.json").read_text() == "{ // a comment\n}"
    assert not connect.connected(tmp_path)["claude-code"]


def test_codex_gets_a_section_added_to_its_toml_and_keeps_the_rest(tmp_path):
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text('model = "gpt-5"\n\n[mcp_servers.docs]\ncommand = "docs-mcp"\n')
    connect.connect(tmp_path, "codex")
    connect.connect(tmp_path, "codex")  # twice: added once
    settings = tomllib.loads((tmp_path / ".codex" / "config.toml").read_text())
    assert settings["model"] == "gpt-5" and settings["mcp_servers"]["docs"] == {"command": "docs-mcp"}
    assert settings["mcp_servers"]["relay"] == {"command": "relay", "args": ["mcp", "--folder", ".", "--agent", "Codex"]}
    assert connect.connected(tmp_path)["codex"]


def test_a_broken_codex_file_is_left_alone(tmp_path):
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text("model = \n")
    with pytest.raises(connect.CantConnect, match="mistake"):
        connect.connect(tmp_path, "codex")
    assert (tmp_path / ".codex" / "config.toml").read_text() == "model = \n"


def test_antigravity_uses_its_agents_folder(tmp_path):
    connect.connect(tmp_path, "antigravity")
    assert "relay" in json.loads((tmp_path / ".agents" / "mcp_config.json").read_text())["mcpServers"]


def test_an_unknown_agent_is_refused(tmp_path):
    with pytest.raises(connect.CantConnect, match="can't connect"):
        connect.connect(tmp_path, "notepad")
    assert list(tmp_path.iterdir()) == []


def test_nothing_is_connected_in_an_empty_folder(tmp_path):
    assert connect.connected(tmp_path) == {key: False for key in connect.AGENTS}
