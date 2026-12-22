"""Connecting a coding agent: Relay's MCP server and hooks go into that agent's settings files. See planning/plan/tests/test_connect.md."""

import json
import tomllib

import pytest

from relay_cli import connect, waits, hooks

REAL_PROGRAM = connect.relay_program  # before conftest swaps it (relay_by_name)


def read(path):
    return json.loads(path.read_text())


def commands(found):
    """Every hook command string anywhere in a settings object."""
    if isinstance(found, dict):
        return [c for k, v in found.items() for c in ([v] if k == "command" and isinstance(v, str) else commands(v))]
    if isinstance(found, list):
        return [c for item in found for c in commands(item)]
    return []


# --- The MCP server (as on the app-team branch) ---

def test_claude_code_gets_a_mcp_json_that_starts_relay_in_the_project_folder(tmp_path):
    agent = connect.connect(tmp_path, "claude-code")
    settings = read(tmp_path / ".mcp.json")
    assert settings == {"mcpServers": {"relay": {
        "command": "relay", "args": ["mcp", "--folder", ".", "--agent", "Claude Code"]}}}
    assert "allow" in agent.note and "trust this folder" in agent.note
    assert connect.connected(tmp_path)["claude-code"]


def test_the_folder_is_never_a_full_path_because_the_file_syncs_to_teammates(tmp_path):
    for key in connect.AGENTS:
        connect.connect(tmp_path, key)
    for key, agent in connect.AGENTS.items():
        for name in (agent.file, agent.hooks_file):
            text = (tmp_path / name).read_text()
            assert str(tmp_path) not in text and str(tmp_path).replace("\\", "\\\\") not in text, key


def test_cursor_uses_its_own_name_for_the_project_folder(tmp_path):
    connect.connect(tmp_path, "cursor")
    server = read(tmp_path / ".cursor" / "mcp.json")["mcpServers"]["relay"]
    assert server["args"] == ["mcp", "--folder", "${workspaceFolder}", "--agent", "Cursor"]


def test_other_servers_in_the_file_are_kept(tmp_path):
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"github": {"command": "gh-mcp"}}, "other": 1}))
    connect.connect(tmp_path, "claude-code")
    settings = read(tmp_path / ".mcp.json")
    assert settings["mcpServers"]["github"] == {"command": "gh-mcp"} and settings["other"] == 1
    assert "relay" in settings["mcpServers"]


def test_connecting_twice_changes_nothing(tmp_path):
    for key in connect.AGENTS:
        connect.connect(tmp_path, key)
    first = {p: p.read_text() for p in tmp_path.rglob("*") if p.is_file()}
    for key in connect.AGENTS:
        assert connect.plan(tmp_path, key) == []
        connect.connect(tmp_path, key)
    assert {p: p.read_text() for p in tmp_path.rglob("*") if p.is_file()} == first


def test_a_file_relay_cant_read_is_left_alone_and_the_message_says_what_to_add(tmp_path):
    (tmp_path / ".mcp.json").write_text("{ // a comment\n}")
    with pytest.raises(connect.CantConnect, match='"relay"'):
        connect.connect(tmp_path, "claude-code")
    assert (tmp_path / ".mcp.json").read_text() == "{ // a comment\n}"
    assert not (tmp_path / ".claude").exists()  # nothing half done
    assert not connect.connected(tmp_path)["claude-code"]


def test_codex_gets_a_section_added_to_its_toml_and_keeps_the_rest(tmp_path):
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text('model = "gpt-5"\n\n[mcp_servers.docs]\ncommand = "docs-mcp"\n')
    connect.connect(tmp_path, "codex")
    connect.connect(tmp_path, "codex")  # twice: added once
    settings = tomllib.loads((tmp_path / ".codex" / "config.toml").read_text())
    assert settings["model"] == "gpt-5" and settings["mcp_servers"]["docs"] == {"command": "docs-mcp"}
    assert settings["mcp_servers"]["relay"] == {"command": "relay", "args": ["mcp", "--folder", ".", "--agent", "Codex"],
                                                "env_vars": ["RELAY_HOME"]}  # Codex passes MCP servers few variables
    assert connect.connected(tmp_path)["codex"]


def test_a_broken_codex_file_is_left_alone(tmp_path):
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text("model = \n")
    with pytest.raises(connect.CantConnect, match="mistake"):
        connect.connect(tmp_path, "codex")
    assert (tmp_path / ".codex" / "config.toml").read_text() == "model = \n"


def test_an_unknown_agent_is_refused(tmp_path):
    with pytest.raises(connect.CantConnect, match="can't connect"):
        connect.connect(tmp_path, "notepad")
    assert list(tmp_path.iterdir()) == []


def test_nothing_is_connected_in_an_empty_folder(tmp_path):
    assert connect.connected(tmp_path) == {key: False for key in connect.AGENTS}


# --- The hooks ---

def test_every_agent_gets_three_hooks_named_for_it(tmp_path):
    for key, agent in connect.AGENTS.items():
        connect.connect(tmp_path, key)
        found = commands(read(tmp_path / agent.hooks_file))
        for event in hooks.EVENTS:
            wanted = f"relay hook {event} --agent {key}"
            if event == "tool":  # only agents whose other hooks can't reach the model (Cursor)
                assert (wanted in found) == hooks.find_agent(key).tool_hook, key
            else:
                assert wanted in found, (key, event)
        assert hooks.find_agent(key).name == agent.name  # the board and the hooks use one name


def test_claude_code_hooks_have_explicit_timeouts(tmp_path):
    connect.connect(tmp_path, "claude-code")
    events = read(tmp_path / ".claude" / "settings.json")["hooks"]
    prompt = events["UserPromptSubmit"][0]["hooks"][0]
    assert prompt == {"type": "command", "command": "relay hook prompt --agent claude-code", "timeout": 15}
    assert events["PostToolUse"][0]["matcher"] == "Edit|Write|MultiEdit|NotebookEdit|Bash"
    assert "matcher" not in events["Stop"][0]


def test_the_hooks_that_tell_a_waiting_agent_its_file_is_free(tmp_path):
    assert not connect.can_wake(tmp_path, "Claude Code")
    connect.connect(tmp_path, "claude-code")
    connect.connect(tmp_path, "claude-code")  # twice: still one of each
    after_tool = read(tmp_path / ".claude" / "settings.json")["hooks"]["PostToolUse"]
    assert [g["matcher"] for g in after_tool] == ["Edit|Write|MultiEdit|NotebookEdit|Bash", "mcp__relay__claim"]
    assert after_tool[1]["hooks"] == [{"type": "command", "command": "relay hook wait --agent claude-code",
                                       "timeout": connect.WAIT_TIMEOUT, "asyncRewake": True}]
    for key, file in (("codex", ".codex/hooks.json"), ("grok", ".grok/hooks/relay.json")):
        connect.connect(tmp_path, key)
        assert read(tmp_path / file)["hooks"]["Stop"][0]["hooks"][0]["timeout"] == connect.WAIT_TIMEOUT
    connect.connect(tmp_path, "gemini")
    assert [connect.can_wake(tmp_path, a.name) for a in connect.AGENTS.values()] == [
        a.key in ("claude-code", "codex", "grok") for a in connect.AGENTS.values()]

    old = tmp_path / ".codex" / "hooks.json"  # connected by an older Relay: its Stop hook is cut off after 10 s
    old.write_text(old.read_text().replace(str(connect.WAIT_TIMEOUT), "10"))
    assert not connect.can_wake(tmp_path, "Codex")


def test_other_hooks_and_settings_are_kept(tmp_path):
    (tmp_path / ".claude").mkdir()
    theirs = {"permissions": {"allow": ["Bash(ls)"]}, "hooks": {
        "PostToolUse": [{"matcher": "Write", "hooks": [{"type": "command", "command": "prettier --write"},
                                                       {"type": "command", "command": "relay hook edit --agent x"}]}],
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard"}]}]}}
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps(theirs))
    connect.connect(tmp_path, "claude-code")
    settings = read(tmp_path / ".claude" / "settings.json")
    assert settings["permissions"] == theirs["permissions"]
    assert settings["hooks"]["PreToolUse"] == theirs["hooks"]["PreToolUse"]
    after_edit = settings["hooks"]["PostToolUse"]
    assert after_edit[0] == {"matcher": "Write", "hooks": [{"type": "command", "command": "prettier --write"}]}
    assert commands(after_edit).count("relay hook edit --agent claude-code") == 1  # an old Relay hook replaced
    assert "relay hook edit --agent x" not in commands(after_edit)


def test_gemini_gets_its_server_and_hooks_in_one_file_with_milliseconds(tmp_path):
    connect.connect(tmp_path, "gemini")
    settings = read(tmp_path / ".gemini" / "settings.json")
    assert "relay" in settings["mcpServers"]
    handler = settings["hooks"]["BeforeAgent"][0]["hooks"][0]
    assert handler["timeout"] == 15000 and handler["name"] == "relay"
    assert settings["hooks"]["AfterTool"][0]["matcher"] == "write_file|replace"


def test_antigravity_gets_a_named_hook_with_seconds(tmp_path):
    (tmp_path / ".agents").mkdir()
    (tmp_path / ".agents" / "hooks.json").write_text(json.dumps({"lint": {"Stop": [{"command": "lint"}]}}))
    connect.connect(tmp_path, "antigravity")
    settings = read(tmp_path / ".agents" / "hooks.json")
    assert settings["lint"] == {"Stop": [{"command": "lint"}]}
    ours = settings["relay"]
    assert ours["PreInvocation"] == [{"type": "command", "command": "relay hook prompt --agent antigravity",
                                      "timeout": 15}]
    assert ours["PostToolUse"][0]["matcher"] == "write_file|edit_file"
    assert "relay" in read(tmp_path / ".agents" / "mcp_config.json")["mcpServers"]


def test_copilot_gets_its_own_hooks_file_and_shares_claude_codes_mcp_entry(tmp_path):
    connect.connect(tmp_path, "claude-code")
    before = read(tmp_path / ".mcp.json")
    connect.connect(tmp_path, "copilot")
    assert read(tmp_path / ".mcp.json") == before  # Claude Code's entry stays; relay mcp tells them apart
    settings = read(tmp_path / ".github" / "hooks" / "relay.json")
    assert settings["version"] == 1
    assert settings["hooks"]["agentStop"] == [{"type": "command", "command": "relay hook stop --agent copilot",
                                               "timeoutSec": 15}]
    assert connect.connected(tmp_path)["copilot"]


def test_grok_gets_a_toml_section_and_its_own_hooks_file(tmp_path):
    (tmp_path / ".grok").mkdir()
    (tmp_path / ".grok" / "config.toml").write_text('[mcp_servers.docs]\ncommand = "docs-mcp"\n')
    connect.connect(tmp_path, "grok")
    connect.connect(tmp_path, "grok")  # twice: added once
    settings = tomllib.loads((tmp_path / ".grok" / "config.toml").read_text())
    assert settings["mcp_servers"]["docs"] == {"command": "docs-mcp"}
    assert settings["mcp_servers"]["relay"] == {"command": "relay",  # no Codex-only env_vars
                                                "args": ["mcp", "--folder", ".", "--agent", "Grok Build"]}
    found = read(tmp_path / ".grok" / "hooks" / "relay.json")["hooks"]
    assert found["UserPromptSubmit"] == [{"hooks": [{"type": "command", "command": "relay hook prompt --agent grok",
                                                     "timeout": 15}]}]
    assert "matcher" not in found["PostToolUse"][0]  # every tool: the briefing waits for the first one
    assert found["Stop"][0]["hooks"][0]["command"] == "relay hook stop --agent grok"
    assert connect.connected(tmp_path)["grok"]
    assert "MCPTool(relay__*)" in connect.AGENTS["grok"].note  # a blocked post looked like a skipped one (Dec 20)
    connect.disconnect(tmp_path, "grok")
    assert not (tmp_path / ".grok" / "hooks" / "relay.json").exists()
    assert "relay" not in tomllib.loads((tmp_path / ".grok" / "config.toml").read_text()).get("mcp_servers", {})


def test_cursor_hooks(tmp_path):
    connect.connect(tmp_path, "cursor")
    settings = read(tmp_path / ".cursor" / "hooks.json")
    assert settings["version"] == 1
    assert settings["hooks"]["afterFileEdit"] == [{"command": "relay hook edit --agent cursor", "timeout": 10}]
    assert settings["hooks"]["beforeSubmitPrompt"] == [{"command": "relay hook prompt --agent cursor", "timeout": 15}]
    # Its stop hook waits (up to waits.MAX) for a file it was refused, then wakes it: a followup_message.
    [stop] = settings["hooks"]["stop"]
    assert stop["command"] == "relay hook stop --agent cursor" and stop["timeout"] >= waits.MAX
    assert connect.can_wake(tmp_path, "Cursor")
    mcp = read(tmp_path / ".cursor" / "mcp.json")["mcpServers"]["relay"]
    assert mcp == {"command": "relay", "args": ["mcp", "--folder", "${workspaceFolder}", "--agent", "Cursor"]}


def test_cursor_keeps_other_hooks_and_connecting_twice_changes_nothing(tmp_path):
    (tmp_path / ".cursor").mkdir()
    theirs = {"command": "./format.sh", "timeout": 5}
    (tmp_path / ".cursor" / "hooks.json").write_text(json.dumps(
        {"version": 1, "hooks": {"afterFileEdit": [theirs], "beforeShellExecution": [{"command": "audit"}]}}))
    connect.connect(tmp_path, "cursor")
    first = (tmp_path / ".cursor" / "hooks.json").read_text()
    connect.connect(tmp_path, "cursor")
    assert (tmp_path / ".cursor" / "hooks.json").read_text() == first and connect.plan(tmp_path, "cursor") == []
    hooks_now = read(tmp_path / ".cursor" / "hooks.json")["hooks"]
    assert hooks_now["afterFileEdit"][0] == theirs and len(hooks_now["afterFileEdit"]) == 2
    assert hooks_now["beforeShellExecution"] == [{"command": "audit"}]
    connect.disconnect(tmp_path, "cursor")
    left = read(tmp_path / ".cursor" / "hooks.json")["hooks"]
    assert left == {"afterFileEdit": [theirs], "beforeShellExecution": [{"command": "audit"}]}


def test_an_older_cursor_connection_is_noticed_and_redone(tmp_path):
    # Connected by an older Relay: no timeouts, so its stop hook can't wait for a free file.
    (tmp_path / ".cursor").mkdir()
    (tmp_path / ".cursor" / "hooks.json").write_text(json.dumps({"version": 1, "hooks": {
        "stop": [{"command": "relay hook stop --agent cursor"}]}}))
    assert not connect.can_wake(tmp_path, "Cursor")
    connect.connect(tmp_path, "cursor")
    assert connect.can_wake(tmp_path, "Cursor")
    assert len(read(tmp_path / ".cursor" / "hooks.json")["hooks"]["stop"]) == 1  # replaced, not added


def test_grok_build_connects_cursor_too():
    assert connect.with_partners(["grok"]) == ["grok", "cursor"]
    assert connect.with_partners(["cursor", "grok"]) == ["cursor", "grok"]  # once each
    assert connect.with_partners(["claude-code"]) == ["claude-code"]
    assert connect.with_partners([]) == []
    assert "cursor" in connect.OFFERED


def test_hooks_laid_out_unexpectedly_are_left_alone(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps({"hooks": ["not", "a", "dict"]}))
    with pytest.raises(connect.CantConnect, match="relay hook prompt --agent claude-code"):
        connect.connect(tmp_path, "claude-code")
    assert read(tmp_path / ".claude" / "settings.json") == {"hooks": ["not", "a", "dict"]}
    assert not (tmp_path / ".mcp.json").exists()


def test_the_plan_shows_each_file_before_and_after(tmp_path):
    (tmp_path / ".mcp.json").write_text("{}")
    changes = {c.file: c for c in connect.plan(tmp_path, "claude-code")}
    assert set(changes) == {".mcp.json", ".claude/settings.json"}
    assert changes[".mcp.json"].before == "{}" and changes[".claude/settings.json"].before is None
    assert not (tmp_path / ".claude").exists()  # planning writes nothing


def test_every_file_relay_writes_is_personal_so_it_never_syncs():
    from relay_core.ignore import is_personal

    for agent in connect.AGENTS.values():
        assert is_personal(agent.file) and is_personal(agent.hooks_file), agent.key


# --- Disconnecting ---

def files_of(folder):
    """Every file under the folder, with its text."""
    return {p.relative_to(folder).as_posix(): p.read_text() for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize("key", list(connect.AGENTS))
def test_disconnecting_an_agent_relay_set_up_alone_leaves_no_trace(tmp_path, key):
    connect.connect(tmp_path, key)
    connect.disconnect(tmp_path, key)
    assert files_of(tmp_path) == {}  # every file held only Relay's settings, so it's gone
    assert not connect.connected(tmp_path)[key]


def test_disconnecting_keeps_everything_else_in_the_files(tmp_path):
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"github": {"command": "gh-mcp"}}, "other": 1}))
    (tmp_path / ".claude").mkdir()
    theirs = {"permissions": {"allow": ["Bash(npm test)"]},
              "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]}}
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps(theirs))
    connect.connect(tmp_path, "claude-code")
    connect.disconnect(tmp_path, "claude-code")
    assert read(tmp_path / ".mcp.json") == {"mcpServers": {"github": {"command": "gh-mcp"}}, "other": 1}
    assert read(tmp_path / ".claude" / "settings.json") == theirs


def test_only_that_agents_hooks_come_out(tmp_path):
    # Codex and Claude Code use the same hook layout, in different files; Gemini keeps both in one.
    connect.connect(tmp_path, "claude-code")
    connect.connect(tmp_path, "gemini")
    connect.disconnect(tmp_path, "gemini")
    assert not (tmp_path / ".gemini" / "settings.json").exists()
    assert connect.connected(tmp_path) == {**{k: False for k in connect.AGENTS}, "claude-code": True}


def test_the_shared_mcp_file_keeps_relay_while_another_agent_uses_it(tmp_path):
    connect.connect(tmp_path, "claude-code")
    connect.connect(tmp_path, "copilot")  # both read .mcp.json
    connect.disconnect(tmp_path, "claude-code")
    assert "relay" in read(tmp_path / ".mcp.json")["mcpServers"]  # Copilot still needs it
    assert not (tmp_path / ".claude" / "settings.json").exists()
    assert connect.connected(tmp_path)["copilot"] and not connect.connected(tmp_path)["claude-code"]
    connect.disconnect(tmp_path, "copilot")
    assert files_of(tmp_path) == {}


def test_codex_loses_only_its_relay_table(tmp_path):
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text('model = "o4"\n\n[mcp_servers.docs]\ncommand = "docs-mcp"\n')
    connect.connect(tmp_path, "codex")
    connect.disconnect(tmp_path, "codex")
    left = tomllib.loads((tmp_path / ".codex" / "config.toml").read_text())
    assert left == {"model": "o4", "mcp_servers": {"docs": {"command": "docs-mcp"}}}


def test_codex_relay_table_written_inline_is_left_with_a_message(tmp_path):
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text('mcp_servers = { relay = { command = "relay" } }\n')
    with pytest.raises(connect.CantConnect, match="by hand"):
        connect.disconnect(tmp_path, "codex")
    assert "relay" in (tmp_path / ".codex" / "config.toml").read_text()


def test_disconnecting_what_isnt_connected_changes_nothing(tmp_path):
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"github": {"command": "gh-mcp"}}}))
    assert connect.plan_disconnect(tmp_path, "claude-code") == []
    connect.disconnect(tmp_path, "claude-code")
    assert read(tmp_path / ".mcp.json") == {"mcpServers": {"github": {"command": "gh-mcp"}}}
    with pytest.raises(connect.CantConnect):
        connect.disconnect(tmp_path, "notepad")


def test_a_file_relay_cant_read_is_left_alone_when_disconnecting(tmp_path):
    connect.connect(tmp_path, "claude-code")
    (tmp_path / ".claude" / "settings.json").write_text("{ // a comment\n}")
    with pytest.raises(connect.CantConnect, match="relay hook"):
        connect.disconnect(tmp_path, "claude-code")
    assert (tmp_path / ".claude" / "settings.json").read_text() == "{ // a comment\n}"
    assert "relay" in read(tmp_path / ".mcp.json")["mcpServers"]  # nothing was changed at all


def test_the_disconnect_plan_writes_nothing(tmp_path):
    connect.connect(tmp_path, "cursor")
    before = files_of(tmp_path)
    changes = connect.plan_disconnect(tmp_path, "cursor")
    assert {c.file for c in changes} == {".cursor/mcp.json", ".cursor/hooks.json"}
    assert all(c.after is None for c in changes) and files_of(tmp_path) == before


def test_grok_builds_app_window_can_be_woken_through_cursors_hooks(tmp_path):
    connect.connect(tmp_path, "cursor")  # Cursor only: Grok Build's app window runs these
    assert connect.can_wake(tmp_path, "Grok Build") and connect.can_wake(tmp_path, "Cursor")
    assert not connect.can_wake(tmp_path / "elsewhere", "Grok Build")


# --- The server entry starts Relay by its full path (Dec 22: an agent opened before Relay was installed
# found an old, broken `relay` on its own PATH, so Relay's tools never connected) ---

def test_relay_program_is_the_relay_next_to_this_python(tmp_path, monkeypatch):
    import shutil
    import sys

    name = "relay.exe" if sys.platform == "win32" else "relay"
    scripts = tmp_path / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    monkeypatch.setattr(sys, "executable", str(scripts / "python.exe"))
    monkeypatch.setattr(shutil, "which", lambda command: None)
    assert REAL_PROGRAM() == "relay"  # none there: the plain name
    (scripts / name).write_text("")
    assert REAL_PROGRAM() == str(scripts / name)  # a venv (uv's install, pip's): its own relay
    monkeypatch.setattr(sys, "executable", str(tmp_path / "venv" / "python.exe"))
    assert REAL_PROGRAM() == str(scripts / name)  # a Python with a Scripts folder (Windows)
    (scripts / name).unlink()
    monkeypatch.setattr(shutil, "which", lambda command: "/usr/local/bin/relay")
    assert REAL_PROGRAM() == "/usr/local/bin/relay"  # else whatever PATH finds now


def test_agents_get_relays_full_path_and_reconnecting_updates_it(tmp_path, monkeypatch):
    path = r"C:\Users\A B\AppData\Roaming\uv\tools\relay\Scripts\relay.exe"
    monkeypatch.setattr(connect, "relay_program", lambda: path)
    connect.connect(tmp_path, "cursor")
    assert read(tmp_path / ".cursor" / "mcp.json")["mcpServers"]["relay"]["command"] == path
    hooks_text = (tmp_path / ".cursor" / "hooks.json").read_text()
    assert '"relay hook prompt --agent cursor"' in hooks_text and path.replace("\\", "\\\\") not in hooks_text
    # TOML (Grok, Codex): an older connection that said plain "relay" is updated; the rest is kept.
    (tmp_path / ".grok").mkdir()
    (tmp_path / ".grok" / "config.toml").write_text(
        'model = "grok-4"\n\n[mcp_servers.relay]\ncommand = "relay"\nargs = ["mcp", "--folder", ".", "--agent", "Grok Build"]\n'
        '\n[mcp_servers.other]\ncommand = "other"\n')
    connect.connect(tmp_path, "grok")
    import tomllib
    toml = tomllib.loads((tmp_path / ".grok" / "config.toml").read_text())
    assert toml["mcp_servers"]["relay"]["command"] == path and toml["model"] == "grok-4"
    assert toml["mcp_servers"]["other"] == {"command": "other"}
    assert connect.plan(tmp_path, "grok") == []  # right now: nothing more to change


def test_someone_elses_relay_server_in_toml_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(connect, "relay_program", lambda: "/opt/relay/bin/relay")
    (tmp_path / ".grok").mkdir()
    theirs = '[mcp_servers.relay]\ncommand = "node"\nargs = ["relay-for-something-else.js"]\n'
    (tmp_path / ".grok" / "config.toml").write_text(theirs)
    connect.connect(tmp_path, "grok")
    assert (tmp_path / ".grok" / "config.toml").read_text() == theirs


def linked(folder, project_id="1c44bf9f-47b7-470c-af69-dbb99e1c368d"):
    (folder / ".relay").mkdir(parents=True, exist_ok=True)
    (folder / ".relay" / "settings.json").write_text(json.dumps({"project_id": project_id}))
    return folder


def test_each_project_gets_its_own_cursor_server_name(tmp_path):
    """Dec 22: Grok Build's window (Cursor's) used another project's "relay" server, so its claims and
    tasks went to the old project. A name of its own per project can't be mixed up with another's."""
    new = linked(tmp_path / "My Test Projet")
    (new / ".cursor").mkdir()
    (new / ".cursor" / "mcp.json").write_text(json.dumps({"mcpServers": {
        "relay": {"command": "relay", "args": ["mcp", "--folder", "${workspaceFolder}", "--agent", "Cursor"]},
        "other": {"command": "node", "args": ["x.js"]}}}))  # an older Relay's entry, and someone else's
    connect.connect(new, "cursor")
    servers = read(new / ".cursor" / "mcp.json")["mcpServers"]
    assert set(servers) == {"relay-my-test-projet-1c44", "other"}  # the old "relay" is replaced, not doubled
    assert connect.connected(new)["cursor"]
    old = linked(tmp_path / "testing_relay_1", "a8042a75-0000-0000-0000-000000000000")
    connect.connect(old, "cursor")
    assert list(read(old / ".cursor" / "mcp.json")["mcpServers"]) == ["relay-testing-relay-1-a804"]

    connect.disconnect(new, "cursor")
    assert read(new / ".cursor" / "mcp.json")["mcpServers"] == {"other": {"command": "node", "args": ["x.js"]}}
    # Not linked yet (no project): plain "relay", as before. Other agents keep "relay" everywhere.
    assert connect.server_name(connect.AGENTS["cursor"], tmp_path / "loose") == "relay"
    assert connect.server_name(connect.AGENTS["claude-code"], new) == "relay"
