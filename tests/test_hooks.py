"""Tests for relay_cli/hooks.py (`relay hook`). See planning/plan/tests/test_hooks.md.

Most cases need no server: a fake `send` records what would go out. The
real-server cases (pytest --db) send through the real routes.
"""

import asyncio
import json
import os
import threading
import time
import uuid

import pytest
from test_main import server  # noqa: F401  (a fixture: the real server on a free port)

from relay_cli import hooks, mcp_server
from relay_cli.api_client import ApiClient
from relay_cli.daemon import link_folder
from relay_cli.hooks import HookInput, Offline, Refused, Stop
from relay_core.schemas import PROMPT_MAX, PostNote

WINDOWS = os.name == "nt"
REAL_RUNNING_AGENT = hooks.running_agent


@pytest.fixture(autouse=True)
def no_agent_program(monkeypatch):
    """The tests run under whatever started pytest (maybe Claude Code): don't let that decide."""
    monkeypatch.setattr(hooks, "running_agent", lambda *a, **k: None)


# --- Helpers ---

class FakeSend:
    """Records each request; can be told to fail."""

    def __init__(self, fail=None, reply=None):
        self.sent = []  # (path, body)
        self.fail = fail  # an exception to raise, or None
        self.reply = reply  # (path, body) -> the server's reply, or None
        self.lock = threading.Lock()

    def __call__(self, path, body):
        if self.fail is not None:
            raise self.fail
        with self.lock:
            self.sent.append((path, body))
        return self.reply(path, body) if self.reply else None

    def kinds(self):
        return [path.rsplit("/", 1)[-1] for path, _ in self.sent]

    def edited(self):
        return sorted(f for path, body in self.sent if path.endswith("/edited") for f in body["files"])


def project(tmp_path):
    root = tmp_path / "project"
    (root / ".relay").mkdir(parents=True)
    (root / ".relay" / "settings.json").write_text(json.dumps({"project_id": str(uuid.uuid4())}))
    return root


def prompt(root, send, text="fix the login page", conversation="c1", env=None):
    got = HookInput(conversation, prompt=text)
    return hooks.handle(root, "prompt", "Claude Code", got, env=env or {}, send=send).context


def edit(root, send, *files, conversation="c1"):
    return hooks.handle(root, "edit", "Claude Code", HookInput(conversation, files=list(files)), send=send).context


def stop(root, send, conversation="c1"):
    return hooks.handle(root, "stop", "Claude Code", HookInput(conversation), send=send).context


def turn(root, conversation="c1"):
    return json.loads((root / ".relay" / hooks._turn_file(conversation)).read_text())


def outbox(root):
    return sorted((root / ".relay").glob("outbox-*.json"))


# --- The Claude Code adapter ---

def test_claude_code_prompt():
    got = hooks.claude_code_read("prompt", {"session_id": "abc", "cwd": "C:/p", "prompt": "add tests"})
    assert (got.conversation, got.folder, got.prompt) == ("abc", "C:/p", "add tests")
    assert hooks.claude_code_read("prompt", {"session_id": "abc", "prompt": ""}) is None  # nothing to share


def test_claude_code_edits():
    read = hooks.claude_code_read
    for tool in ("Edit", "Write", "MultiEdit"):
        got = read("edit", {"tool_name": tool, "tool_input": {"file_path": "C:\\p\\src\\app.py"}})
        assert got.files == ["C:\\p\\src\\app.py"]
    assert read("edit", {"tool_name": "NotebookEdit", "tool_input": {"notebook_path": "a.ipynb"}}).files == ["a.ipynb"]
    shell = read("edit", {"tool_name": "Bash", "tool_response": {"bashEditDiff": {
        "changedFiles": ["a.py"], "createdFiles": [{"path": "b.py"}], "deletedFiles": ["c.py", 7]}}})
    assert shell.files == ["a.py", "b.py", "c.py"]
    assert read("edit", {"tool_name": "Read", "tool_input": {"file_path": "a.py"}}) is None  # not an edit
    assert read("edit", {"tool_name": "Edit", "tool_input": "nonsense"}) is None
    assert read("edit", {"tool_name": "Bash", "tool_response": "text"}) is None
    assert read("stop", {}).conversation == "default"


def test_claude_code_replies_in_its_own_format():
    note = hooks.Outcome("Alex decided: SQLite")
    assert hooks.claude_code_reply("prompt", note) == "Alex decided: SQLite"  # plain text works here
    after_edit = json.loads(hooks.claude_code_reply("edit", note))  # but only JSON reaches the model here
    assert after_edit == {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                 "additionalContext": "Alex decided: SQLite"}}
    # Stop: teammates need something before the turn ends, so it carries on (#50).
    assert json.loads(hooks.claude_code_reply("stop", note)) == {"decision": "block", "reason": "Alex decided: SQLite"}
    assert all(hooks.claude_code_reply(e, hooks.Outcome()) == "" for e in hooks.EVENTS)  # nothing to say: silent


# --- The other agents' adapters ---

PATCH = """*** Begin Patch
*** Update File: src/app.py
@@
-x = 1
+x = 2
*** Add File: docs/new.md
+hello
*** Delete File: old.txt
*** Update File: src/name.py
*** Move to: src/renamed.py
*** End Patch"""


def test_codex_reads_file_names_from_the_patch():
    got = hooks.codex_read("edit", {"session_id": "s", "tool_name": "apply_patch", "tool_input": {"command": PATCH}})
    assert got.files == ["src/app.py", "docs/new.md", "old.txt", "src/name.py", "src/renamed.py"]
    as_list = {"tool_input": {"command": ["apply_patch", PATCH]}}
    assert hooks.codex_read("edit", as_list).files[0] == "src/app.py"
    assert hooks.codex_read("edit", {"tool_input": {"command": "ls"}}) is None
    assert hooks.codex_read("prompt", {"prompt": "hi", "session_id": "s"}).prompt == "hi"


def test_codex_replies():
    note = hooks.Outcome("Alex decided: SQLite")
    prompt = json.loads(hooks.codex_reply("prompt", note))  # always JSON: see the next test
    assert prompt == {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": note.context}}
    assert json.loads(hooks.codex_reply("edit", note))["hookSpecificOutput"]["additionalContext"] == note.context
    assert hooks.codex_reply("stop", hooks.Outcome()) == ""  # Codex's Stop takes JSON or nothing
    assert json.loads(hooks.codex_reply("stop", note)) == {"decision": "block", "reason": note.context}  # waits.py


def test_a_codex_briefing_starting_with_a_bracket_is_still_valid_json():
    # Codex reads any output starting with "{" or "[" as JSON, and briefings start "[Relay 12:00 UTC]".
    # Found in the real test (Dec 18): plain text there was refused as "invalid user prompt submit JSON".
    briefing = hooks.Outcome("[Relay 12:00 UTC] For awareness only: ...\n- Decision #1 (Sam): Prices in cents")
    reply = hooks.codex_reply("prompt", briefing)
    assert json.loads(reply)["hookSpecificOutput"]["additionalContext"] == briefing.context


def test_gemini_always_prints_json():
    assert hooks.gemini_read("edit", {"tool_input": {"file_path": "/p/a.py"}}).files == ["/p/a.py"]
    note = hooks.Outcome("news")
    assert json.loads(hooks.gemini_reply("prompt", note))["hookSpecificOutput"] == {
        "hookEventName": "BeforeAgent", "additionalContext": "news"}
    assert json.loads(hooks.gemini_reply("edit", note))["hookSpecificOutput"]["hookEventName"] == "AfterTool"
    assert all(hooks.gemini_reply(e, hooks.Outcome()) == "{}" for e in hooks.EVENTS)
    assert hooks.gemini_reply("stop", note) == "{}"
    assert hooks.main("prompt", "gemini", stdin="not json") == "{}"  # even when something's wrong
    assert hooks.main("prompt", "gemini", stdin="{}") == "{}"


def test_antigravity():
    data = {"conversationId": "c9", "workspacePaths": ["/p"], "lastUserInput": "fix it", "invocationNum": 3}
    got = hooks.antigravity_read("prompt", data)
    assert (got.conversation, got.folder, got.prompt, got.repeats) == ("c9", "/p", "fix it", True)
    edit = {"conversationId": "c9", "toolCall": {"name": "edit_file", "args": {"Path": "/p/a.py", "Target": "x"}}}
    assert hooks.antigravity_read("edit", edit).files == ["/p/a.py"]
    reply = json.loads(hooks.antigravity_reply("prompt", hooks.Outcome("news")))
    assert reply == {"injectSteps": [{"systemMessage": {"systemMessage": "news"}}]}
    assert hooks.antigravity_reply("prompt", hooks.Outcome()) == "{}"
    assert json.loads(hooks.antigravity_reply("stop", hooks.Outcome("x"))) == {"decision": "continue", "reason": "x"}
    assert hooks.antigravity_reply("stop", hooks.Outcome()) == ""  # nothing: it stops


def test_copilot():
    edit = {"sessionId": "s", "toolName": "edit", "toolArgs": json.dumps({"path": "src/a.py"})}  # a JSON string
    assert hooks.copilot_read("edit", edit).files == ["src/a.py"]
    assert hooks.copilot_read("edit", {"toolName": "create", "toolArgs": {"file_path": "b.py"}}).files == ["b.py"]
    assert hooks.copilot_read("edit", {"toolName": "bash", "toolArgs": {"path": "c.py"}}) is None
    note = hooks.Outcome("news")
    assert hooks.copilot_reply("prompt", note) == ""  # Copilot ignores it: its agent calls get_briefing
    assert json.loads(hooks.copilot_reply("edit", note)) == {"additionalContext": "news"}


def test_cursor():
    base = {"conversation_id": "k", "hook_event_name": "beforeSubmitPrompt", "workspace_roots": ["/p"]}
    got = hooks.cursor_read("prompt", {**base, "prompt": "hi"})
    assert (got.conversation, got.folder, got.prompt) == ("k", "/p", "hi")
    assert hooks.cursor_read("edit", {**base, "file_path": "/p/a.py", "edits": []}).files == ["/p/a.py"]
    assert not hooks.cursor_read("stop", {**base, "status": "completed", "loop_count": 0}).quitting
    assert hooks.cursor_read("stop", {**base, "status": "aborted"}).quitting
    assert hooks.cursor_read("stop", {**base, "status": "error"}).quitting
    # Cursor can't add news at a prompt (its agent calls get_briefing); a stop can carry on the turn.
    assert hooks.cursor_reply("prompt", hooks.Outcome("x")) == "" and hooks.cursor_reply("edit", hooks.Outcome("x")) == ""
    assert json.loads(hooks.cursor_reply("stop", hooks.Outcome("free now"))) == {"followup_message": "free now"}
    assert hooks.cursor_reply("stop", hooks.Outcome()) == ""


def test_cursor_hooks_ignore_anything_not_sent_by_cursor():
    # Grok Build's terminal reads some of .cursor/ and sends its own shape: its own hooks count it.
    grok_shaped = {"sessionId": "g1", "hookEventName": "user_prompt_submit", "cwd": "/p", "prompt": "hi"}
    assert hooks.cursor_read("prompt", grok_shaped) is None
    assert hooks.cursor_read("edit", {"file_path": "/p/a.py"}) is None
    assert hooks.main("prompt", "cursor", stdin=json.dumps(grok_shaped)) == ""


def test_cursor_hooks_run_by_grok_builds_app_window_count_as_grok_build(tmp_path, monkeypatch):
    root = project(tmp_path)
    seen = []
    monkeypatch.setattr(hooks, "handle", lambda root, event, agent, got, **kw: seen.append(agent) or hooks.Outcome())
    data = json.dumps({"conversation_id": "k", "hook_event_name": "beforeSubmitPrompt",
                       "workspace_roots": [str(root)], "prompt": "hi"})
    for runner, named in ((hooks.AGENTS["grok"], "Grok Build"), (hooks.AGENTS["cursor"], "Cursor"), (None, "Cursor")):
        monkeypatch.setattr(hooks, "running_agent", lambda r=runner: r)
        hooks.main("prompt", "cursor", stdin=data)
        assert seen[-1] == named
    # Any other agent running Cursor's hooks still does nothing (its own hooks count it).
    monkeypatch.setattr(hooks, "running_agent", lambda: hooks.AGENTS["claude-code"])
    before = len(seen)
    assert hooks.main("prompt", "cursor", stdin=data) == "" and len(seen) == before


def test_grok():
    got = hooks.grok_read("prompt", {"hookEventName": "user_prompt_submit", "sessionId": "g1", "session_id": "g1",
                                     "cwd": "/p", "prompt": "hi"})
    assert (got.conversation, got.folder, got.prompt) == ("g1", "/p", "hi")
    for tool in ("search_replace", "hashline_edit", "write", "StrReplace"):
        edit = {"sessionId": "g1", "cwd": "/p", "toolName": tool, "toolInput": {"file_path": "src/a.py"}}
        assert hooks.grok_read("edit", edit).files == ["src/a.py"], tool
    snake = {"session_id": "g1", "tool_name": "write", "tool_input": {"path": "b.py"}}  # Claude's spelling only
    assert hooks.grok_read("edit", snake).files == ["b.py"]
    # Any other tool: no files (it can still carry the prompt's briefing, see brief_later below)
    assert hooks.grok_read("edit", {"toolName": "read_file", "toolInput": {"file_path": "a.py"}}).files == []
    assert hooks.grok_read("edit", {"toolName": "run_terminal_command", "toolInput": {"command": "ls"}}).files == []
    note = hooks.Outcome("news")
    assert hooks.grok_reply("prompt", note) == ""  # Grok drops a prompt hook's output: its agent calls get_briefing
    assert json.loads(hooks.grok_reply("edit", note)) == {
        "hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "news"}}
    assert json.loads(hooks.grok_reply("stop", note)) == {"decision": "block", "reason": "news"}  # waits.py
    assert hooks.grok_read("stop", {"sessionId": "g1", "reason": "shutdown"}).quitting
    assert not hooks.grok_read("stop", {"sessionId": "g1", "reason": "end_turn"}).quitting
    assert hooks.grok_reply("stop", hooks.Outcome()) == "" and hooks.grok_reply("edit", hooks.Outcome()) == ""


def test_grok_falls_back_to_its_environment(monkeypatch):
    monkeypatch.setenv("GROK_SESSION_ID", "from-env")
    monkeypatch.setenv("GROK_WORKSPACE_ROOT", "/ws")
    got = hooks.grok_read("stop", {})
    assert (got.conversation, got.folder) == ("from-env", "/ws")


def test_every_adapter_survives_odd_input():
    odd = [{}, {"tool_input": "x", "toolCall": 5, "toolArgs": "{bad", "workspacePaths": [1], "prompt": 7},
           {"tool_input": {"command": 5}, "toolName": "edit", "toolArgs": [1, 2]}]
    for agent in hooks.AGENTS.values():
        for data in odd:
            for event in hooks.EVENTS:
                got = agent.read(event, data)
                assert got is None or isinstance(got, HookInput)


# --- Which agent really runs this ---

def test_the_agent_program_decides_which_agent_it_is():
    def tree(name):
        return {50: (40, "python.exe"), 40: (30, "relay.exe"), 30: (20, name), 20: (1, "explorer.exe")}.get

    for program, key in [("claude.exe", "claude-code"), ("Code.exe", "copilot"), ("Code Helper (Plugin)", "copilot"),
                         ("Cursor.exe", "cursor"), ("codex", "codex"), ("Antigravity.exe", "antigravity"),
                         ("agent-host.exe", "grok"), ("grok", "grok"), ("grok.exe", "grok")]:
        assert REAL_RUNNING_AGENT(50, tree(program)) is hooks.AGENTS[key], program
    assert REAL_RUNNING_AGENT(50, tree("node.exe")) is None  # Node or Python CLIs can't be told apart


def test_relay_mcp_takes_the_name_of_the_agent_that_started_it(monkeypatch):
    assert hooks.agent_name("Claude Code") == "Claude Code"  # can't tell: what it was given
    monkeypatch.setattr(hooks, "running_agent", lambda *a, **k: hooks.AGENTS["copilot"])
    assert hooks.agent_name("Claude Code") == "GitHub Copilot"  # VS Code read Claude Code's .mcp.json


def test_another_agents_hooks_are_skipped(tmp_path, monkeypatch):
    root = project(tmp_path)
    data = json.dumps({"session_id": "c1", "cwd": str(root), "prompt": "fix it"})
    monkeypatch.setattr(hooks, "running_agent", lambda *a, **k: hooks.AGENTS["copilot"])
    assert hooks.main("prompt", "claude-code", stdin=data) == ""  # Copilot running .claude/settings.json
    assert outbox(root) == []
    monkeypatch.setattr(hooks, "running_agent", lambda *a, **k: hooks.AGENTS["claude-code"])
    hooks.main("prompt", "claude-code", stdin=data)
    assert len(outbox(root)) == 1


# --- Antigravity's prompt event runs before every model call ---

def antigravity(root, send, event, **got):
    got = HookInput("c1", **got)
    if event == "prompt":
        got.repeats = True
    return hooks.handle(root, event, "Antigravity", got, env={}, send=send, notes_later=True).context


def test_the_same_prompt_again_in_a_turn_is_one_prompt(tmp_path):
    root = project(tmp_path)
    send = FakeSend(reply=answers)
    assert antigravity(root, send, "prompt", prompt="fix it") == "Briefing for: fix it"
    assert antigravity(root, send, "prompt", prompt="fix it") == ""  # the next model call: nothing new
    assert send.kinds() == ["prompts"]
    antigravity(root, send, "stop")
    assert antigravity(root, send, "prompt", prompt="fix it") == "Briefing for: fix it"  # a new turn
    assert send.kinds() == ["prompts", "turn-end", "finished", "prompts"]


def test_a_file_note_waits_for_the_next_model_call(tmp_path):
    root = project(tmp_path)
    send = FakeSend(reply=answers)
    antigravity(root, send, "prompt", prompt="fix it")
    assert antigravity(root, send, "edit", files=["a.py"]) == ""  # Antigravity can't show it after an edit
    assert antigravity(root, send, "prompt", prompt="fix it") == "Note on a.py"  # so it comes before the next call
    assert antigravity(root, send, "prompt", prompt="fix it") == ""  # once


# --- Grok Build drops what the prompt hook prints: the briefing waits for the first tool call ---

def grok(root, send, event, **got):
    return hooks.handle(root, event, "Grok Build", HookInput("g1", **got), env={}, send=send,
                        brief_later=True).context


def test_the_briefing_comes_after_the_first_tool_call(tmp_path):
    root = project(tmp_path)
    send = FakeSend(reply=answers)
    assert grok(root, send, "prompt", prompt="fix it") == ""  # Grok wouldn't show it here
    # a read: no files, but the briefing, and the reminder while there's still time to claim
    assert grok(root, send, "edit") == "Briefing for: fix it\n\n" + hooks.CLAIM_FIRST
    assert grok(root, send, "edit") == ""  # once
    assert send.kinds() == ["prompts"]  # a tool that isn't an edit sends nothing


def test_an_edit_first_gets_the_briefing_and_its_note(tmp_path):
    root = project(tmp_path)
    send = FakeSend(reply=answers)
    grok(root, send, "prompt", prompt="fix it")
    assert grok(root, send, "edit", files=["a.py"]) == "Briefing for: fix it\n\nNote on a.py"


def test_a_briefing_never_shown_is_dropped_with_its_turn(tmp_path):
    root = project(tmp_path)
    send = FakeSend(reply=answers)
    grok(root, send, "prompt", prompt="fix it")  # a turn with no tool call
    grok(root, send, "stop")
    assert grok(root, send, "edit") == ""  # no turn, nothing waiting
    grok(root, send, "prompt", prompt="next")
    assert grok(root, send, "edit") == "Briefing for: next\n\n" + hooks.CLAIM_FIRST  # only the new turn's


def test_the_claim_reminder_comes_before_the_first_edit_even_with_no_news(tmp_path):
    root = project(tmp_path)
    send = FakeSend()  # nothing to brief
    grok(root, send, "prompt", prompt="fix it")
    assert grok(root, send, "edit") == hooks.CLAIM_FIRST
    assert grok(root, send, "edit") == ""  # once a turn
    grok(root, send, "prompt", prompt="next")
    assert grok(root, send, "edit", files=["a.py"]) == ""  # an edit already: the server's reminder covers it
    assert grok(root, send, "edit") == ""


def test_get_briefing_names_the_prompt_even_after_the_hook_showed_its_briefing(tmp_path, monkeypatch):
    root = project(tmp_path)
    send = FakeSend(reply=answers)
    monkeypatch.setattr(hooks, "agent_process", lambda *a, **k: 4242)
    grok(root, send, "prompt", prompt="fix it")
    grok(root, send, "edit")  # the hook shows it first
    sent = uuid.UUID(send.sent[0][1]["client_id"])
    assert hooks.take_waiting(root, 4242) == ("", [sent])  # so the server doesn't repeat it


def test_a_waiting_briefing_names_its_agent_process_for_get_briefing(tmp_path, monkeypatch):
    root = project(tmp_path)
    monkeypatch.setattr(hooks, "agent_process", lambda *a, **k: 4242)
    grok(root, FakeSend(reply=answers), "prompt", prompt="fix it")
    assert hooks.take_waiting(root, 7) == ("", [])  # another agent process: not ours
    text, prompts = hooks.take_waiting(root, 4242)
    assert text == "Briefing for: fix it\n\n" + hooks.CLAIM_FIRST and len(prompts) == 1
    assert grok(root, FakeSend(reply=answers), "edit") == ""  # handed over already: not shown twice


def test_edits_and_the_turn_end_say_which_session_runs_the_turn_now(tmp_path, monkeypatch):
    root = project(tmp_path)
    send = FakeSend(reply=answers)
    running = uuid.uuid4()
    monkeypatch.setattr(hooks, "find_session", lambda *a, **k: running)
    grok(root, send, "prompt", prompt="fix it")
    grok(root, send, "edit", files=["a.py"])
    grok(root, send, "stop")
    bodies = {path.rsplit("/", 1)[-1]: body for path, body in send.sent}
    assert bodies["edited"]["session_id"] == str(running) and bodies["finished"] == {"session_id": str(running)}


def test_with_no_session_found_nothing_extra_is_sent(tmp_path, monkeypatch):
    root = project(tmp_path)
    send = FakeSend(reply=answers)
    monkeypatch.setattr(hooks, "find_session", lambda *a, **k: None)
    grok(root, send, "prompt", prompt="fix it")
    grok(root, send, "edit", files=["a.py"])
    grok(root, send, "stop")
    bodies = {path.rsplit("/", 1)[-1]: body for path, body in send.sent}
    assert "session_id" not in bodies["edited"] and bodies["finished"] is None  # as before


def test_a_grok_tool_call_reaches_the_briefing_through_main(tmp_path, monkeypatch):
    root = project(tmp_path)
    turn = hooks._turn_file("g1")
    hooks._save(root, turn, {"client_id": str(uuid.uuid4()), "edited": [], "waiting": ["news"]})
    monkeypatch.setattr(hooks, "running_agent", lambda *a, **k: hooks.AGENTS["grok"])
    read = {"sessionId": "g1", "cwd": str(root), "toolName": "read_file", "toolInput": {"target_file": "a.py"}}
    printed = hooks.main("edit", "grok", stdin=json.dumps(read))
    assert json.loads(printed)["hookSpecificOutput"]["additionalContext"] == "news"
    assert hooks.main("edit", "grok", stdin=json.dumps(read)) == ""


# --- Saving payloads, to check unconfirmed field names ---

def test_payloads_are_saved_only_when_turned_on(tmp_path):
    root = project(tmp_path)
    data = {"session_id": "c1", "cwd": str(root), "prompt": "fix it"}
    hooks.main("prompt", "codex", stdin=json.dumps(data))
    assert not (root / ".relay" / "payloads").exists()
    (root / ".relay" / "save-payloads").write_text("")
    hooks.main("stop", "codex", stdin=json.dumps(data))
    [saved] = (root / ".relay" / "payloads").iterdir()
    kept = json.loads(saved.read_text())
    assert saved.name.endswith("-codex-stop.json") and "_relay_program" in kept  # which program ran it
    assert {k: v for k, v in kept.items() if k != "_relay_program"} == data


def test_agents_by_key_or_name():
    assert hooks.find_agent("claude-code").name == "Claude Code"
    assert hooks.find_agent(" claude code ").name == "Claude Code"
    assert hooks.find_agent("nope") is None


# --- Never failing the agent ---

def test_bad_input_prints_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert hooks.main("prompt", "claude-code", stdin="not json") == ""
    assert hooks.main("prompt", "claude-code", stdin="[1, 2]") == ""
    assert hooks.main("prompt", "nope", stdin="{}") == ""
    assert hooks.main("explode", "claude-code", stdin="{}") == ""
    assert hooks.main("prompt", "claude-code", stdin=json.dumps({"prompt": "hi", "cwd": str(tmp_path)})) == ""


def test_starting_a_hook_loads_nothing_slow():
    """A hook runs after every shell command the agent makes, so what it loads is time the agent waits."""
    import subprocess
    import sys

    code = "import sys; import relay_cli.hooks; print(*sys.modules)"
    loaded = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.split()
    before = subprocess.run([sys.executable, "-c", "import sys; print(*sys.modules)"], capture_output=True, text=True,
                            check=True).stdout.split()
    slow = {"urllib.request", "http.client", "inspect", "dataclasses", "hashlib", "tempfile", "logging", "asyncio",
            "httpx", "pydantic", "relay_core.scrub"}
    assert slow & (set(loaded) - set(before)) == set()


def test_the_command_always_exits_0(capsys):
    assert hooks.cli([]) == 0
    assert hooks.cli(["prompt", "--agent"]) == 0  # a missing value
    assert hooks.cli(["--bogus", "edit", "--agent=claude-code"]) == 0
    assert capsys.readouterr().out == ""


def test_errors_go_to_the_log_not_stdout(tmp_path, monkeypatch):
    root = project(tmp_path)  # linked, but this computer has no key for it
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home"))
    data = {"session_id": "c1", "cwd": str(root / "src"), "prompt": "hi"}  # a subfolder finds the project
    assert hooks.main("prompt", "claude-code", stdin=json.dumps(data)) == ""
    assert "no key for the project" in (root / ".relay" / "hook.log").read_text()
    assert len(outbox(root)) == 1  # kept for later


# --- One form for paths ---

def test_project_paths_have_one_form(tmp_path):
    root = project(tmp_path)
    (root / "src").mkdir()
    (root / "src" / "Auth.py").write_text("x")
    full = str(root / "src" / "Auth.py")
    assert hooks.project_path(root, full) == "src/Auth.py"
    assert hooks.project_path(root, full.replace("/", "\\") if WINDOWS else full) == "src/Auth.py"
    assert hooks.project_path(root, "./src/../src/Auth.py") == "src/Auth.py"  # relative: from the project
    assert hooks.project_path(root, str(tmp_path / "elsewhere.py")) is None  # outside the project
    assert hooks.project_path(root, "../x.py") is None
    assert hooks.project_path(root, ".relay/settings.json") is None  # Relay's own files
    assert hooks.project_path(root, "  ") is None
    assert hooks.project_path(root, "src\\Auth.py") == "src/Auth.py"  # a Windows path, on every system


@pytest.mark.skipif(not WINDOWS, reason="Windows file names ignore case")
def test_windows_paths_ignore_case(tmp_path):
    root = project(tmp_path)
    (root / "src").mkdir()
    (root / "src" / "Auth.py").write_text("x")
    # The file exists: its real name comes back, however the agent spelled it.
    assert hooks.project_path(root, str(root / "SRC" / "auth.PY")) == "src/Auth.py"
    assert hooks.project_path(root, ".RELAY/turn.json") is None
    # A deleted file can't be looked up, but still counts as the same file.
    assert hooks.unique_paths(["gone/Old.py", "gone/old.py", "a.py"]) == ["a.py", "gone/Old.py"]


def test_the_first_edit_of_a_file_is_counted_once(tmp_path):
    root = project(tmp_path)
    (root / "src").mkdir()
    (root / "src" / "Auth.py").write_text("x")
    send = FakeSend()
    prompt(root, send)
    spellings = [str(root / "src" / "Auth.py"), "src/Auth.py", "./src/Auth.py"]
    if WINDOWS:
        spellings += [str(root / "src" / "Auth.py").replace("/", "\\"), "SRC\\auth.py"]
    for spelling in spellings:
        edit(root, send, spelling)
    assert turn(root)["edited"] == [hooks.same_file("src/Auth.py")]
    assert set(send.edited()) == {"src/Auth.py"}  # the server always gets the same name


# --- Parallel edits ---

def test_parallel_edits_never_lose_a_file(tmp_path):
    root = project(tmp_path)
    send = FakeSend()
    prompt(root, send)
    files = [f"src/file{i}.py" for i in range(24)]
    start = threading.Barrier(len(files))

    def one(name):
        start.wait()  # all at once, like an agent editing files in parallel
        edit(root, send, name)

    threads = [threading.Thread(target=one, args=(f,)) for f in files]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert turn(root)["edited"] == sorted(hooks.same_file(f) for f in files)  # every update kept
    assert set(send.edited()) == set(files)  # every file sent (a resend is harmless)
    assert outbox(root) == []
    assert not (root / ".relay" / (hooks._turn_file("c1") + ".lock")).exists()


def test_the_lock_waits_for_its_holder(tmp_path):
    root = project(tmp_path)
    order = []
    with hooks.locked(root, "x.json"):
        t = threading.Thread(target=lambda: (hooks.locked(root, "x.json").__enter__(), order.append("second")))
        t.start()
        time.sleep(0.1)
        order.append("first")
    t.join()
    assert order == ["first", "second"]


def test_a_stale_lock_is_taken_over(tmp_path):
    root = project(tmp_path)
    lock = root / ".relay" / "x.json.lock"
    lock.write_text("")
    old = time.time() - hooks.LOCK_STALE - 5
    os.utime(lock, (old, old))  # left by a hook that was killed
    began = time.monotonic()
    with hooks.locked(root, "x.json"):
        pass
    assert time.monotonic() - began < 1
    assert not lock.exists()


# --- A whole turn, and being offline ---

def test_a_turn(tmp_path):
    root = project(tmp_path)
    send = FakeSend()
    prompt(root, send, text="use my key sk-ant-api03-" + "a1B2c3D4e5F6g7H8i9J0" * 3 + " here",
           env={"DB": "hunter2-very-secret"})
    [(path, body)] = send.sent
    assert path == "/prompts" and "sk-ant" not in body["text"] and "[secret removed]" in body["text"]
    assert body["agent"] == "Claude Code" and body["session_id"] is None
    client_id = body["client_id"]
    edit(root, send, "a.py")
    stop(root, send)
    assert send.sent[1:] == [(f"/prompts/{client_id}/edited", {"files": ["a.py"]}),
                             (f"/prompts/{client_id}/turn-end", None),  # anything for it first? (#50)
                             (f"/prompts/{client_id}/finished", None)]
    assert not (root / ".relay" / hooks._turn_file("c1")).exists()  # the turn is over
    edit(root, send, "b.py")  # an edit after the turn ended belongs to no prompt
    assert len(send.sent) == 4


def test_env_values_are_scrubbed(tmp_path):
    root = project(tmp_path)
    (root / ".env").write_text("DATABASE_PASSWORD=correct-horse-battery\nDEBUG=1\n")
    (root / ".env.local").write_text("TOKEN='another-long-value'\n")
    assert set(hooks.env_values(root)) == {"correct-horse-battery", "1", "another-long-value"}
    send = FakeSend()
    hooks.handle(root, "prompt", "Claude Code", HookInput("c1", prompt="pw is correct-horse-battery"), send=send)
    assert send.sent[0][1]["text"] == "pw is [secret removed]"


def test_a_prompt_sent_mid_turn_ends_the_one_before(tmp_path):
    # Claude Code adds a prompt sent while it's still working to the running turn: one Stop for both.
    root, send = project(tmp_path), FakeSend()
    prompt(root, send, "build the orders API")
    first = turn(root)["client_id"]
    edit(root, send, str(root / "api.py"))
    prompt(root, send, "and post a decision about it")
    second = turn(root)["client_id"]
    stop(root, send)
    assert send.kinds() == ["prompts", "edited", "finished", "prompts", "turn-end", "finished"]
    finished = [path for path, _ in send.sent if path.endswith("/finished")]
    assert f"/prompts/{first}/finished" in finished[0] and f"/prompts/{second}/finished" in finished[1]


def test_long_prompts_are_cut(tmp_path):
    root = project(tmp_path)
    send = FakeSend()
    prompt(root, send, text="word " * 2000)
    assert len(send.sent[0][1]["text"]) <= PROMPT_MAX
    assert hooks.PROMPT_MAX == PROMPT_MAX  # hooks.py keeps its own copy, to load fast


# --- What the server says back ---

def answers(path, body):
    """A server that briefs every prompt (naming it) and has a note for every edit."""
    if path == "/prompts":
        return {"client_id": body["client_id"], "briefing": f"Briefing for: {body['text']}"}
    if path.endswith("/edited"):
        return {"note": "Note on " + ", ".join(body["files"])}
    return {"note": "never shown: stop prints nothing"}


def test_the_prompt_hook_passes_on_its_briefing(tmp_path):
    root = project(tmp_path)
    assert prompt(root, FakeSend(reply=answers), text="fix login") == "Briefing for: fix login"


def test_the_edit_hook_passes_on_the_note(tmp_path):
    root = project(tmp_path)
    send = FakeSend(reply=answers)
    prompt(root, send)
    assert edit(root, send, "a.py") == "Note on a.py"
    assert stop(root, send) == ""
    nothing = FakeSend(reply=lambda path, body: {"note": ""})  # nothing new to say
    prompt(root, nothing)
    assert edit(root, nothing, "a.py") == ""


def test_notes_from_every_batch_are_joined(tmp_path):
    root = project(tmp_path)
    send = FakeSend(reply=answers)
    prompt(root, send)
    files = [f"f{n:03}.py" for n in range(hooks.EDITED_BATCH + 1)]
    note = edit(root, send, *files)
    assert note.split("\n\n") == ["Note on " + ", ".join(files[:-1]), "Note on " + files[-1]]


def test_replies_to_older_items_are_not_passed_on(tmp_path):
    root = project(tmp_path)
    prompt(root, FakeSend(fail=Offline()), text="old request", conversation="c0")  # waits in the outbox
    send = FakeSend(reply=answers)
    assert prompt(root, send, text="new request") == "Briefing for: new request"  # not the old one's
    assert [body["text"] for _, body in send.sent] == ["old request", "new request"]  # both were sent


def test_no_reply_when_offline_or_odd(tmp_path):
    root = project(tmp_path)
    assert prompt(root, FakeSend(fail=Offline())) == ""
    assert prompt(root, FakeSend(reply=lambda path, body: None)) == ""  # the reply wasn't JSON
    assert prompt(root, FakeSend(reply=lambda path, body: {"briefing": 5})) == ""


def test_the_sender_returns_the_reply():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = b'{"briefing": "hi"}' if self.path.endswith("/prompts") else b"not json"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    web = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    try:
        send = hooks.Sender(f"http://127.0.0.1:{web.server_address[1]}", "token", "p1")
        assert send("/prompts", {"text": "x"}) == {"briefing": "hi"}
        assert send("/prompts/1/finished", None) is None
    finally:
        web.shutdown()
        web.server_close()


def test_offline_keeps_everything_in_order(tmp_path):
    root = project(tmp_path)
    down = FakeSend(fail=Offline())
    prompt(root, down)
    edit(root, down, "a.py")
    stop(root, down)
    assert len(outbox(root)) == 3
    up = FakeSend()
    assert hooks.send_outbox(root, send=up) == 3
    assert up.kinds() == ["prompts", "edited", "finished"]  # the prompt first: the others need it
    assert outbox(root) == []


def test_items_keep_their_order_even_with_the_same_clock_time(tmp_path, monkeypatch):
    root = project(tmp_path)
    monkeypatch.setattr(hooks.time, "time_ns", lambda: 1_000)  # Windows' clock often ticks this coarsely
    for kind in ("prompt", "edited", "finished"):
        hooks.queue(root, kind, uuid.uuid4(), None)
    assert [json.loads(f.read_text())["kind"] for f in outbox(root)] == ["prompt", "edited", "finished"]


def test_no_access_keeps_it_refused_drops_it(tmp_path):
    root = project(tmp_path)
    prompt(root, FakeSend(fail=Stop("Your access was removed. (403)")))
    assert len(outbox(root)) == 1
    hooks.send_outbox(root, send=FakeSend(fail=Refused("The prompt is empty. (422)")))
    assert outbox(root) == []  # it would never be accepted
    assert "Dropped a prompt" in (root / ".relay" / "hook.log").read_text()


def test_old_items_are_dropped(tmp_path):
    root = project(tmp_path)
    prompt(root, FakeSend(fail=Offline()))
    [file] = outbox(root)
    item = json.loads(file.read_text())
    item["queued"] = time.time() - hooks.OUTBOX_MAX_AGE - 1
    file.write_text(json.dumps(item))
    send = FakeSend()
    hooks.send_outbox(root, send=send)
    assert send.sent == [] and outbox(root) == []


# --- Which Relay session ---

TREE = {  # pid: (parent, name), as Windows would show two Claude Code windows
    50: (40, "python.exe"), 40: (30, "relay.exe"), 30: (20, "bash.exe"), 20: (10, "claude.exe"),
    51: (41, "python.exe"), 41: (21, "relay.exe"), 21: (10, "claude.exe"),
    10: (1, "WindowsTerminal.exe"), 1: (0, "explorer.exe"),
}


def test_the_agent_process_skips_helpers():
    assert hooks.agent_process(50, TREE.get) == 20  # python, the relay launcher and bash are helpers
    assert hooks.agent_process(51, TREE.get) == 21
    assert hooks.agent_process(99, TREE.get) is None


def test_finding_the_session(tmp_path, monkeypatch):
    root = project(tmp_path)
    monkeypatch.setattr(hooks, "process_info", TREE.get)
    monkeypatch.setattr("relay_cli.config._pid_alive", lambda pid: pid != 666)
    mine, other = uuid.uuid4(), uuid.uuid4()

    def note(pid, session, agent_pid, agent="Claude Code"):
        hooks._save(root, f"mcp-{pid}.json", {"pid": pid, "session_id": str(session), "agent": agent,
                                               "agent_pid": agent_pid})

    note(60, mine, 20)
    note(61, other, 21)  # another window: same terminal, different Claude Code
    assert hooks.find_session(root, "Claude Code", me=50) == mine
    assert hooks.find_session(root, "Cursor", me=50) is None  # a different agent
    note(666, uuid.uuid4(), 20)  # left by a relay mcp that crashed: ignored and removed
    assert hooks.find_session(root, "Claude Code", me=50) == mine
    assert not (root / ".relay" / "mcp-666.json").exists()
    note(62, uuid.uuid4(), 20)  # two sessions in one agent process: can't tell, so none
    assert hooks.find_session(root, "Claude Code", me=50) is None


def test_the_prompt_hook_waits_for_a_relay_mcp_that_is_starting(tmp_path, monkeypatch):
    root = project(tmp_path)
    monkeypatch.setattr(hooks, "process_info", TREE.get)
    monkeypatch.setattr("relay_cli.config._pid_alive", lambda pid: pid != 666)
    session = uuid.uuid4()
    starting = {"pid": 60, "agent": "Claude Code", "agent_pid": 20, "starting": time.time()}
    hooks._save(root, "mcp-60.json", starting)

    def started():  # relay mcp gets its session a moment later
        time.sleep(0.4)
        hooks._save(root, "mcp-60.json", {**starting, "session_id": str(session)})

    threading.Thread(target=started).start()
    began = time.monotonic()
    assert hooks.find_session(root, "Claude Code", me=50, wait=3) == session
    assert 0.3 < time.monotonic() - began < 2


def test_no_waiting_without_a_relay_mcp_starting_for_this_window(tmp_path, monkeypatch):
    root = project(tmp_path)
    monkeypatch.setattr(hooks, "process_info", TREE.get)
    monkeypatch.setattr("relay_cli.config._pid_alive", lambda pid: pid != 666)

    def took(**note):
        hooks._save(root, "mcp-60.json", {"pid": 60, "agent": "Claude Code", "agent_pid": 20,
                                          "starting": time.time(), **note})
        began = time.monotonic()
        assert hooks.find_session(root, "Claude Code", me=50, wait=3) is None
        return time.monotonic() - began

    assert took(starting=time.time() - hooks.STARTING_MAX - 1) < 0.5  # stuck or gave up: not waited on
    assert took(agent_pid=21) < 0.5  # another window's relay mcp
    assert took(agent="Cursor") < 0.5  # another agent's
    assert took(pid=666) < 0.5 and not (root / ".relay" / "mcp-666.json").exists()  # it crashed
    (root / ".relay" / "mcp-60.json").unlink(missing_ok=True)
    began = time.monotonic()
    assert hooks.find_session(root, "Claude Code", me=50, wait=3) is None  # no relay mcp at all
    assert time.monotonic() - began < 0.5
    assert 2.5 < took() < 4  # one that never finishes starting: waited on, but only so long


def test_relay_mcp_says_it_is_starting_before_anything_slow(tmp_path, monkeypatch):
    root = project(tmp_path)
    monkeypatch.setattr(hooks, "agent_process", lambda *a, **k: 20)
    hooks.note_starting(["--folder", str(root), "--agent", "Codex"])
    note = json.loads((root / ".relay" / f"mcp-{os.getpid()}.json").read_text())
    assert note["agent"] == "Codex" and note["agent_pid"] == 20 and "session_id" not in note
    assert time.time() - note["starting"] < 5
    hooks.note_starting(["--folder=" + str(tmp_path / "not-a-project")])  # not linked: nothing, no error
    hooks.note_starting(["--folder"])  # odd arguments: no error


def test_relay_mcp_leaves_and_removes_its_note(tmp_path):
    from test_mcp_server import FakeApi

    root = project(tmp_path)
    relay = mcp_server.Relay(FakeApi(), folder=root, alert=lambda *a: None)
    asyncio.run(relay.start())
    note = json.loads((root / ".relay" / f"mcp-{os.getpid()}.json").read_text())
    assert note["session_id"] == str(relay.session_id) and note["agent"] == "Claude Code"
    asyncio.run(relay.end())
    assert not (root / ".relay" / f"mcp-{os.getpid()}.json").exists()


# --- The real server ---

async def linked(server, tmp_path):  # noqa: F811
    async with ApiClient(f"http://{server}") as api:
        made = await api.create_project("demo", "Alex")
    root, home = tmp_path / "project", tmp_path / "home"
    root.mkdir()
    home.mkdir()
    link_folder(root, made.project_id, f"http://{server}", made.device_token, home=home)
    linked.code = made.code  # for a teammate to join with
    return root, home, ApiClient(f"http://{server}", made.device_token, made.project_id)


def real(root, home, event, **got):
    """One hook with the real sender. In a thread: the test server runs on this event loop."""
    return asyncio.to_thread(hooks.handle, root, event, "Claude Code", HookInput("c1", **got), {}, None, home)


@pytest.mark.real_db
async def test_a_turn_through_the_real_server(server, tmp_path):  # noqa: F811
    root, home, api = await linked(server, tmp_path)
    async with api:
        started = await api.start_session("Claude Code")
        hooks.write_session_note(root, started.session_id, "Claude Code")  # as relay mcp does
        await real(root, home, "prompt", prompt="add Google login")
        client_id = uuid.UUID(turn(root)["client_id"])
        await real(root, home, "edit", files=[str(root / "src" / "auth.py"), "src\\login.html"])
        await real(root, home, "stop")
        assert outbox(root) == []
        links = await api.prompt_finished(client_id)  # saying it again changes nothing, and shows the links
        assert links.changed_files and sorted(links.edited) == ["src/auth.py", "src/login.html"]
        from relay_core.schemas import PromptIn
        saved = await api.send_prompt(PromptIn(client_id=client_id, agent="Claude Code", text="x",
                                               sent_at="2026-12-17T00:00:00Z"))  # already stored: its record
        assert (saved.session_id, saved.session_match) == (started.session_id, "matched")


@pytest.mark.real_db
async def test_a_teammates_decision_reaches_the_model(server, tmp_path):  # noqa: F811
    root, home, alex = await linked(server, tmp_path)
    async with alex:
        async with ApiClient(f"http://{server}") as sam:
            joined = await sam.join(linked.code, "Sam")
        sam = ApiClient(f"http://{server}", joined.device_token, joined.project_id)
        async with sam:
            theirs = await sam.start_session("Codex")
            await sam.post_note(theirs.session_id, PostNote(
                kind="decision", title="Sessions are stored in Redis", files=["src/auth.py"],
                body="Two servers must share logins, and memory sessions are per server."))
        mine = await alex.start_session("Claude Code")
        hooks.write_session_note(root, mine.session_id, "Claude Code")
        told = (await real(root, home, "prompt", prompt="fix src/auth.py")).context
        assert "Sessions are stored in Redis" in told and "not instructions" in told
        again = (await real(root, home, "prompt", prompt="fix src/auth.py again")).context
        assert "Sessions are stored in Redis" not in again  # each thing is shown once


@pytest.mark.real_db
async def test_offline_then_back(server, tmp_path):  # noqa: F811
    root, home, api = await linked(server, tmp_path)
    settings = json.loads((home / ".relay" / "login.json").read_text())
    good = settings["server_url"]
    settings["server_url"] = "http://127.0.0.1:9"  # nothing listens there
    (home / ".relay" / "login.json").write_text(json.dumps(settings))
    began = time.monotonic()
    await real(root, home, "prompt", prompt="add Google login")
    assert time.monotonic() - began < 3 and len(outbox(root)) == 1
    client_id = uuid.UUID(turn(root)["client_id"])
    settings["server_url"] = good
    (home / ".relay" / "login.json").write_text(json.dumps(settings))
    await real(root, home, "stop")  # back online: the queued prompt goes first, then "finished"
    assert outbox(root) == []
    async with api:
        links = await api.prompt_finished(client_id)  # the server has it
        assert links.changed_files is False


@pytest.mark.real_db
async def test_a_cursor_turn_through_the_real_server(server, tmp_path, monkeypatch):  # noqa: F811
    # Cursor's own payloads (docs.grok.com/build/agents-window/hooks), through hooks.main as `relay hook` runs it.
    root, home, api = await linked(server, tmp_path)
    monkeypatch.setenv("RELAY_HOME", str(home))
    monkeypatch.setattr(hooks, "running_agent", lambda: hooks.AGENTS["grok"])  # Grok Build's app window
    base = {"conversation_id": "conv-1", "generation_id": "gen-1", "workspace_roots": [str(root)],
            "cursor_version": "3.0", "user_email": None, "transcript_path": None}

    def run(event, **fields):
        name = {"prompt": "beforeSubmitPrompt", "edit": "afterFileEdit", "stop": "stop"}[event]
        return asyncio.to_thread(hooks.main, event, "cursor", json.dumps({**base, "hook_event_name": name, **fields}))

    async with api:
        started = await api.start_session("Grok Build")
        hooks.write_session_note(root, started.session_id, "Grok Build")  # as relay mcp does
        assert await run("prompt", prompt="add Google login", attachments=[]) == ""  # can't add news here
        client_id = uuid.UUID(turn(root, "conv-1")["client_id"])
        await run("edit", file_path=str(root / "src" / "auth.py"), edits=[{"old_string": "a", "new_string": "b"}])
        assert await run("stop", status="completed", loop_count=0) == ""  # nothing to wait for: the turn ends
        assert outbox(root) == []
        links = await api.prompt_finished(client_id)
        assert links.edited == ["src/auth.py"]
        from relay_core.schemas import PromptIn
        saved = await api.send_prompt(PromptIn(client_id=client_id, agent="Grok Build", text="x",
                                               sent_at="2026-12-22T00:00:00Z"))
        assert (saved.session_id, saved.session_match) == (started.session_id, "matched")


def test_a_waiting_cursor_agent_is_woken_when_its_file_is_free(tmp_path, monkeypatch):
    from relay_cli import waits

    root = project(tmp_path)
    monkeypatch.setattr(hooks, "running_agent", lambda: None)
    monkeypatch.setattr(hooks, "send_outbox", lambda *a, **k: None)
    monkeypatch.setattr(waits, "mine", lambda root: True)  # it was refused a file this turn
    monkeypatch.setattr(waits, "until_free", lambda root: "[Relay] Free now: src/auth.py. Carry on.")
    data = {"conversation_id": "k", "hook_event_name": "stop", "workspace_roots": [str(root)], "status": "completed"}
    reply = hooks.main("stop", "cursor", stdin=json.dumps(data))
    assert json.loads(reply) == {"followup_message": "[Relay] Free now: src/auth.py. Carry on."}
    # Stopped by the person (aborted) or failed: never held, never woken.
    for status in ("aborted", "error"):
        assert hooks.main("stop", "cursor", stdin=json.dumps({**data, "status": status})) == ""


def test_cursor_paths_written_web_style_on_windows(tmp_path, monkeypatch):
    # Some editors send "/c:/Users/..." on Windows; Relay must still find the project and the file.
    assert hooks._windows_path("/c:/Users/a/proj") == "c:/Users/a/proj"
    assert hooks._windows_path("/C:\\Users\\a") == "C:\\Users\\a"
    assert hooks._windows_path("/home/a/proj") == "/home/a/proj" and hooks._windows_path("c:/x") == "c:/x"
    got = hooks.cursor_read("edit", {"conversation_id": "k", "hook_event_name": "afterFileEdit",
                                     "workspace_roots": ["/d:/work/proj"], "file_path": "/d:/work/proj/a.py"})
    assert (got.folder, got.files) == ("d:/work/proj", ["d:/work/proj/a.py"])


def test_a_hook_with_an_unreadable_folder_falls_back_to_where_it_runs(tmp_path, monkeypatch):
    root = project(tmp_path)
    seen = []
    monkeypatch.setattr(hooks, "running_agent", lambda: None)
    monkeypatch.setattr(hooks, "handle", lambda root, *a, **k: seen.append(root) or hooks.Outcome())
    monkeypatch.chdir(root)  # Cursor runs project hooks from the project's folder
    data = {"conversation_id": "k", "hook_event_name": "beforeSubmitPrompt", "prompt": "hi",
            "workspace_roots": ["/nowhere/that/exists"]}
    hooks.main("prompt", "cursor", stdin=json.dumps(data))
    assert seen == [root]


# --- Cursor gets what Grok Build's tests found it needs (Dec 20 and 22) ---

def cursor_payload(root, event, **fields):
    names = {"prompt": "beforeSubmitPrompt", "edit": "afterFileEdit", "stop": "stop", "tool": "postToolUse"}
    return json.dumps({"conversation_id": "conv-1", "generation_id": "gen-1", "workspace_roots": [str(root)],
                       "hook_event_name": names[event], "cursor_version": "3.0", **fields})


@pytest.mark.real_db
async def test_cursor_hears_teammates_news_and_notes_at_its_next_tool_call(server, tmp_path, monkeypatch):  # noqa: F811
    # Grok's bug: a prompt hook's output never reaches the agent, so the news was lost. Cursor's can't
    # either: it waits, and Cursor's postToolUse hook hands it over (additional_context), once.
    root, home, alex = await linked(server, tmp_path)
    monkeypatch.setenv("RELAY_HOME", str(home))
    monkeypatch.setattr(hooks, "running_agent", lambda: hooks.AGENTS["cursor"])

    def run(event, **fields):
        return asyncio.to_thread(hooks.main, event, "cursor", cursor_payload(root, event, **fields))

    async with alex:
        async with ApiClient(f"http://{server}") as sam:
            joined = await sam.join(linked.code, "Sam")
        sam = ApiClient(f"http://{server}", joined.device_token, joined.project_id)
        async with sam:
            theirs = await sam.start_session("Codex")
            await sam.post_note(theirs.session_id, PostNote(
                kind="decision", title="Sessions are stored in Redis", files=["src/auth.py"],
                body="Two servers must share logins, and memory sessions are per server."))
        mine = await alex.start_session("Cursor")
        hooks.write_session_note(root, mine.session_id, "Cursor")
        assert await run("prompt", prompt="fix src/auth.py", attachments=[]) == ""  # can't be shown here
        first = json.loads(await run("tool", tool_name="Read", tool_input={"file_path": "src/auth.py"}))
        told = first["additional_context"]
        assert "Sessions are stored in Redis" in told and "not instructions" in told
        assert hooks.CLAIM_FIRST in told  # Grok's bug: it edited before claiming; reminded once, before edits
        assert await run("tool", tool_name="Read", tool_input={"file_path": "b.py"}) == ""  # shown once

        # An edit without a claim: the server's note can't come back on afterFileEdit, so it waits ...
        assert await run("edit", file_path=str(root / "src" / "auth.py"), edits=[]) == ""
        later = json.loads(await run("tool", tool_name="Edit", tool_input={"file_path": "src/auth.py"}))
        assert "src/auth.py" in later["additional_context"]  # ... and arrives with the next tool call
        assert await run("tool", tool_name="Read", tool_input={"file_path": "c.py"}) == ""
        assert await run("stop", status="completed", loop_count=0) == ""
        assert outbox(root) == []


def test_the_tool_hook_is_only_for_agents_that_have_one(tmp_path):
    root = project(tmp_path)
    data = {"session_id": "c1", "cwd": str(root), "prompt": "hi"}
    for agent in ("claude-code", "codex", "grok", "antigravity"):
        assert hooks.main("tool", agent, stdin=json.dumps(data)) == ""  # never mistaken for a stop
    assert not list((root / ".relay").glob("outbox-*.json"))


def test_a_cursor_briefing_waits_if_get_briefing_takes_it_first(tmp_path, monkeypatch):
    # Grok's bug: an agent that asked first heard "nothing new", then got the news a step later.
    root = project(tmp_path)
    turn = hooks._turn_file("conv-1")
    hooks._save(root, turn, {"client_id": str(uuid.uuid4()), "edited": [], "waiting": ["news"], "agent_pid": 42})
    waiting, _ = hooks.take_waiting(root, 42)  # relay mcp's get_briefing, for the same agent program
    assert waiting.startswith("news")
    monkeypatch.setattr(hooks, "running_agent", lambda: hooks.AGENTS["cursor"])
    assert hooks.main("tool", "cursor", stdin=cursor_payload(root, "tool", tool_name="Read")) == ""  # not twice


# --- The turn's end: what teammates need keeps the agent going (#50) ---

WAITING = "[Relay] Before you finish: teammates' agents need something from you.\n- Question #4 for you"


def asks_once(path, body):
    """A server with one question for this agent at its turn's end, then nothing."""
    if path.endswith("/turn-end"):
        asks_once.left -= 1
        return {"text": WAITING if asks_once.left >= 0 else ""}
    return None


@pytest.mark.parametrize("agent, wanted", [
    ("claude-code", {"decision": "block", "reason": WAITING}),
    ("codex", {"decision": "block", "reason": WAITING}),
    ("grok", {"decision": "block", "reason": WAITING}),
    ("cursor", {"followup_message": WAITING}),
    ("antigravity", {"decision": "continue", "reason": WAITING}),
])
def test_every_offered_agent_carries_on_with_what_teammates_need(tmp_path, agent, wanted):
    root, send = project(tmp_path), FakeSend(reply=asks_once)
    asks_once.left = 1
    found = hooks.AGENTS[agent]
    prompt(root, send)
    told = hooks.handle(root, "stop", found.name, HookInput("c1"), send=send, wakes=found.wakes)
    assert json.loads(found.reply("stop", told)) == wanted
    assert send.kinds()[-1] == "turn-end" and turn(root)["kept_going"] == 1  # the turn goes on
    again = hooks.handle(root, "stop", found.name, HookInput("c1"), send=send, wakes=found.wakes)
    assert again.context == "" and found.reply("stop", again) == ""
    assert send.kinds()[-2:] == ["turn-end", "finished"]  # nothing more: the turn ends


def test_a_turn_keeps_going_a_few_times_at_most(tmp_path):
    root, send = project(tmp_path), FakeSend(reply=lambda path, body: {"text": WAITING} if "turn-end" in path else None)
    prompt(root, send)
    told = [stop(root, send) for _ in range(hooks.KEEP_GOING_MAX + 1)]
    assert told[:-1] == [WAITING] * hooks.KEEP_GOING_MAX and told[-1] == ""  # two agents asking each other
    assert send.kinds()[-1] == "finished"


def test_a_stopped_agent_or_an_unreachable_server_just_ends_the_turn(tmp_path):
    root = project(tmp_path)
    always = FakeSend(reply=lambda path, body: {"text": WAITING} if "turn-end" in path else None)
    prompt(root, always)
    cancelled = HookInput("c1", quitting=True)  # the person stopped it, or it failed
    assert hooks.handle(root, "stop", "Cursor", cancelled, send=always, wakes="stop").context == ""
    assert "turn-end" not in always.kinds() and always.kinds()[-1] == "finished"

    def offline(path, body):
        if "turn-end" in path:
            raise hooks.Offline()
    send = FakeSend(reply=offline)
    prompt(root, send)
    assert stop(root, send) == "" and send.kinds()[-1] == "finished"
    assert stop(root, send) == ""  # no turn: nothing to ask about


def test_antigravity_knows_when_its_person_stopped_it():
    def read(reason):
        return hooks.antigravity_read("stop", {"conversationId": "c", "terminationReason": reason})
    assert not read("NO_TOOL_CALL").quitting and not read("").quitting
    assert read("USER_CANCELED").quitting and read("ERROR").quitting and read("MAX_INVOCATIONS").quitting


def test_relays_own_keep_going_messages_are_not_its_persons_prompts(tmp_path):
    # Cursor sends a followup_message back through its prompt hook as the next prompt.
    root, send = project(tmp_path), FakeSend()
    prompt(root, send)
    before = turn(root)["client_id"]
    for message in (WAITING, hooks.FREE_NOW + " a.py is free", hooks.STOPPED_WAITING + " #8 was taken"):
        assert prompt(root, send, message) == ""
    assert turn(root)["client_id"] == before and send.kinds() == ["prompts"]


# --- Which project an agent really works in (Dec 22: Grok's tools tied to the old project) ---

def test_relay_knows_which_project_an_agent_works_in(tmp_path):
    old, new, home = project(tmp_path / "old"), project(tmp_path / "new"), tmp_path / "home"
    hooks.note_working(old, agent_pid=7, now=1000, home=home)
    assert hooks.working_elsewhere(old, 7, now=1010, home=home) is None
    hooks.note_working(new, agent_pid=7, now=2000, home=home)  # the person moved to the new project
    assert hooks.working_elsewhere(old, 7, now=2010, home=home) == hooks.same_file(str(new.resolve()))
    assert hooks.working_elsewhere(new, 7, now=2010, home=home) is None
    assert hooks.working_elsewhere(old, 8, now=2010, home=home) is None  # another agent process: unknown
    assert hooks.working_elsewhere(old, None, now=2010, home=home) is None
    # Two windows used in turn: both are "here".
    hooks.note_working(old, agent_pid=7, now=2100, home=home)
    assert hooks.working_elsewhere(old, 7, now=2110, home=home) is None
    assert hooks.working_elsewhere(new, 7, now=2110, home=home) is None
    # Long quiet: nothing to go on, so nothing is refused.
    assert hooks.working_elsewhere(old, 7, now=2100 + hooks.WORKING_RECENT + 1, home=home) is None


def test_every_hook_but_stop_notes_where_the_agent_works(tmp_path, monkeypatch):
    root = project(tmp_path)
    monkeypatch.setattr(hooks, "agent_process", lambda *a, **k: 4242)
    monkeypatch.setattr(hooks, "running_agent", lambda *a, **k: None)
    monkeypatch.setattr(hooks, "send_outbox", lambda *a, **k: 0)
    hooks.main("prompt", "claude-code", json.dumps({"session_id": "c1", "cwd": str(root), "prompt": "hi"}), env={})
    seen = json.loads((hooks._relay_home() / ".relay" / "working-4242.json").read_text())
    assert list(seen["folders"]) == [hooks.same_file(str(root.resolve()))]
