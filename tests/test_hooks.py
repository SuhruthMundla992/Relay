"""Tests for relay_cli/hooks.py (`relay hook`). See plan/tests/test_hooks.md.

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
    assert hooks.claude_code_reply("stop", note) == ""
    assert all(hooks.claude_code_reply(e, hooks.Outcome()) == "" for e in hooks.EVENTS)  # nothing to say: silent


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
                             (f"/prompts/{client_id}/finished", None)]
    assert not (root / ".relay" / hooks._turn_file("c1")).exists()  # the turn is over
    edit(root, send, "b.py")  # an edit after the turn ended belongs to no prompt
    assert len(send.sent) == 3


def test_env_values_are_scrubbed(tmp_path):
    root = project(tmp_path)
    (root / ".env").write_text("DATABASE_PASSWORD=correct-horse-battery\nDEBUG=1\n")
    (root / ".env.local").write_text("TOKEN='another-long-value'\n")
    assert set(hooks.env_values(root)) == {"correct-horse-battery", "1", "another-long-value"}
    send = FakeSend()
    hooks.handle(root, "prompt", "Claude Code", HookInput("c1", prompt="pw is correct-horse-battery"), send=send)
    assert send.sent[0][1]["text"] == "pw is [secret removed]"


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
