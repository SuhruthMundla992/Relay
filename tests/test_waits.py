"""Tests for relay_cli/waits.py: a refused agent hears when its file is free. See planning/plan/tests/test_waits.md."""

import asyncio
import io
import json
import os
import sys
import time

import pytest
from test_hooks import FakeSend, edit, outbox, project, prompt, stop, turn
from test_main import server  # noqa: F401  (a fixture: the real server on a free port)

from relay_cli import connect, hooks, waits
from relay_cli.api_client import ApiClient
from relay_cli.daemon import link_folder
from relay_cli.mcp_server import Relay

ME, SAM = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"


@pytest.fixture(autouse=True)
def one_agent(monkeypatch):
    """The hook and `relay mcp` see the same agent process, whatever runs these tests."""
    monkeypatch.setattr(hooks, "running_agent", lambda *a, **k: None)
    monkeypatch.setattr(hooks, "agent_process", lambda *a, **k: 4242)


def board(*held, by=SAM):
    return {"sessions": [{"session_id": ME, "claims": []},
                         {"session_id": by, "claims": [{"target": f} for f in held]}]}


def boards(*replies):
    """Each look at the board gives the next of these (an exception is raised); the last one repeats."""
    left = list(replies)

    def look():
        now = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(now, Exception):
            raise now
        return now
    return look


def notes(root):
    return sorted(f.name for f in (root / ".relay").glob("wait-*.json"))


def no_sleep(seconds):
    pass


def test_it_waits_until_nobody_else_holds_the_files_then_says_so_once(tmp_path):
    root = project(tmp_path)
    assert waits.add(root, ME, 2, {"a.py": "Sam", "b.py": "Alex"})
    looks = boards(board("a.py", "b.py"), hooks.Offline(), hooks.Stop("Too many tries (429)"), board("b.py"),
                   board("other.py"))
    told = waits.until_free(root, 2, looks, no_sleep)
    assert told.startswith(hooks.FREE_NOW) and "a.py, b.py are free (Alex and Sam had them)" in told
    assert "You asked Relay to wait for them for your task #2. Claim them for #2" in told
    assert notes(root) == []  # said once
    assert waits.until_free(root, 2, looks, no_sleep) == ""


def test_it_stops_waiting_when_the_agent_no_longer_needs_the_file(tmp_path):
    root = project(tmp_path)
    waits.add(root, ME, 2, {"a.py": "Sam", "b.py": "Sam"})
    waits.got(root, ["b.py"])  # claimed one of them
    assert waits.mine(root)[0][1]["taken"] == {"a.py": "Sam"}
    waits.got(root, ["a.py"])
    assert notes(root) == []

    waits.add(root, ME, 2, {"a.py": "Sam"})
    waits.add(root, ME, 3, {"c.py": "Sam"})
    waits.drop(root, 2)  # task 2 ended
    assert [w["task"] for _, w in waits.mine(root)] == [3]
    waits.drop(root)  # relay mcp quit
    assert notes(root) == []


def test_a_newer_refusal_for_the_same_task_replaces_the_older_wait(tmp_path):
    root = project(tmp_path)
    waits.add(root, ME, 2, {"a.py": "Sam"})

    def refused_again(seconds):
        waits.add(root, ME, 2, {"a.py": "Alex"})
    assert waits.until_free(root, 2, boards(board("a.py")), refused_again) == ""  # the first hook gives way
    assert len(notes(root)) == 1


def test_it_gives_up_after_the_limit_or_without_access(tmp_path):
    root = project(tmp_path)
    waits.add(root, ME, 2, {"a.py": "Sam"})
    assert waits.until_free(root, 2, boards(hooks.Stop("Who are you? (401)")), no_sleep) == ""
    name = notes(root)[0]
    hooks._save(root, name, {**hooks._load(root, name), "since": time.time() - waits.MAX - 1})
    assert waits.until_free(root, 2, boards(board("a.py")), no_sleep) == "" and notes(root) == []


def test_only_this_agents_waits_count_and_a_crashed_ones_are_removed(tmp_path):
    root = project(tmp_path)
    waits.add(root, ME, 2, {"a.py": "Sam"})
    assert waits.mine(root, agent_pid=99) == []  # another window in the same folder
    name = notes(root)[0]
    hooks._save(root, name, {**hooks._load(root, name), "pid": 2 ** 30})
    assert waits.mine(root) == [] and notes(root) == []


# --- The turn stays open while the agent waits ---

def hold(root, send):
    return hooks.handle(root, "stop", "Claude Code", hooks.HookInput("c1"), send=send, wakes="background")


def test_claude_codes_turn_stays_open_until_the_work_after_waking_is_done(tmp_path):
    root, send = project(tmp_path), FakeSend()
    prompt(root, send)
    asked = turn(root)["client_id"]
    waits.add(root, ME, 2, {"a.py": "Sam"})
    assert hold(root, send).context == "" and "finished" not in send.kinds()
    waits.drop(root, 2)
    hooks.resume_held_turn(root, hooks._turn_file("c1"))
    ours = f"{hooks.FREE_NOW} a.py is free (Sam had it)."
    wrapped = (f"<task-notification>\n<summary>Stop hook feedback</summary>\n</task-notification>\n<system-reminder>\n"
               f"Stop hook blocking error from command \"PostToolUse:mcp__relay__claim\": {ours}\n</system-reminder>")
    for text in (ours, wrapped):  # wrapped: what Claude Code 2.1.353 really sends
        assert prompt(root, send, text) == "" and send.kinds().count("prompts") == 1  # not a new prompt
    assert not hooks._wakes_us(f"what does \"{ours}\" mean?")
    edit(root, send, "a.py")
    assert send.sent[-1][0] == f"/prompts/{asked}/edited"
    stop(root, send)
    assert send.kinds()[-1] == "finished"


def test_a_paused_turn_ends_when_the_wait_or_the_agent_does(tmp_path):
    root, send = project(tmp_path), FakeSend()
    name = hooks._turn_file("c1")
    prompt(root, send)
    waits.add(root, ME, 2, {"a.py": "Sam"})
    hold(root, send)
    hooks.end_held_turn(root, name, "Claude Code", send=send)
    assert "finished" not in send.kinds()  # still waiting for a file
    waits.drop(root, 2)
    hooks.end_held_turn(root, name, "Claude Code", send=send)
    assert send.kinds()[-1] == "finished"

    prompt(root, send)
    hooks.end_held_turn(root, name, "Claude Code", send=send)
    assert send.kinds()[-1] == "prompts"  # working: its own Stop ends it
    waits.add(root, ME, 3, {"a.py": "Sam"})
    hold(root, send)
    waits.drop(root)
    hooks.close_held_turns(root)  # the agent quit
    assert json.loads(outbox(root)[0].read_text())["kind"] == "finished"


def test_codex_and_grok_wait_in_their_stop_hook(tmp_path, monkeypatch):
    root, send = project(tmp_path), FakeSend()
    prompt(root, send)
    monkeypatch.setattr(waits, "until_free", lambda root: hooks.FREE_NOW + " a.py")
    got = hooks.HookInput("c1")
    assert hooks.handle(root, "stop", "Codex", got, send=send, wakes="stop").context == ""  # not waiting: it ends
    assert send.kinds()[-1] == "finished"

    prompt(root, send)
    waits.add(root, ME, 2, {"a.py": "Sam"})
    assert hooks.handle(root, "stop", "Codex", got, send=send, wakes="stop").context.startswith(hooks.FREE_NOW)
    assert send.kinds()[-1] == "turn-end"  # the turn goes on: nothing said it finished
    closing = hooks.HookInput("c1", quitting=True)
    assert hooks.handle(root, "stop", "Codex", closing, send=send, wakes="stop").context == ""
    assert send.kinds()[-1] == "finished"


# --- `relay hook wait` ---

def claimed(root, **more):
    return json.dumps({"session_id": "c1", "cwd": str(root), "tool_name": "mcp__relay__claim",
                       "tool_input": {"files": ["a.py"], "task": "2"}, **more})


def test_the_background_hook_wakes_claude_with_exit_code_2(tmp_path, monkeypatch):
    root = project(tmp_path)
    said = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")  # a Windows console: "ż.py" must still go through
    monkeypatch.setattr(sys, "stderr", said)
    monkeypatch.setattr(waits, "until_free", lambda root, task: f"{hooks.FREE_NOW} ż.py, #{task}")
    assert waits.cli("claude-code", claimed(root)) == 0  # granted: no wait note
    waits.add(root, ME, 2, {"a.py": "Sam"})
    assert waits.cli("claude-code", claimed(root, tool_name="mcp__relay__post")) == 0
    assert waits.cli("codex", claimed(root)) == 0  # it waits in its Stop hook instead
    assert waits.cli("claude-code", "nonsense") == 0
    assert said.buffer.getvalue() == b""
    assert waits.cli("claude-code", claimed(root)) == 2
    by_plan = claimed(root, tool_input={"files": ["a.py"], "plan": "Rework a.py."})  # its task: the newest wait
    assert waits.cli("claude-code", by_plan) == 2
    assert said.buffer.getvalue().decode("utf-8").split("\n")[:2] == [f"{hooks.FREE_NOW} ż.py, #2"] * 2


# --- With the real server ---

@pytest.mark.real_db
async def test_a_refused_agent_hears_when_the_holder_finishes(server, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(waits, "EVERY", 0.1)
    monkeypatch.setattr(waits, "MAX", 15)  # a failure mustn't leave the waiting thread running for long
    url = f"http://{server}"
    async with ApiClient(url) as api:
        made = await api.create_project("Team", "Alex")
        sams = await api.join(made.code, "Sam")
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home"))
    root = tmp_path / "alex"
    root.mkdir()
    link_folder(root, made.project_id, url, made.device_token)
    async with ApiClient(url, made.device_token, made.project_id) as a, \
            ApiClient(url, sams.device_token, made.project_id) as s:
        alex, sam = Relay(a, folder=root), Relay(s)
        await alex.start()
        await sam.start()
        plan = "Rework this file and add tests for it."
        await sam.post("task", "Rework", plan)
        await sam.claim(["a.py"], 1)
        await alex.post("task", "Extend", plan)

        assert "in line" not in await alex.claim(["a.py"], 2)  # its hooks aren't set up: no promise
        assert waits.mine(root) == []
        connect.connect(root, "claude-code")
        refused = await alex.claim(["a.py"], 2)
        assert "You're in line for a.py" in refused and "Sam (Claude Code)" in refused

        waiting = asyncio.create_task(asyncio.to_thread(waits.until_free, root, 2))
        await asyncio.sleep(0.5)
        assert not waiting.done()
        await sam.respond(1, "finish", "Reworked a.py and added tests for it; they all pass.")
        told = await asyncio.wait_for(waiting, 10)
        assert "a.py is free (Sam had it), and Relay claimed it for your task #2" in told
        board = await a.board()
        assert [c.target for s in board.sessions if s.session_id == alex.session_id for c in s.claims] == ["a.py"]
        assert (await alex.claim(["a.py"], 2)).startswith("Claimed for #2")  # it holds it already: renewed

        await alex.release()
        await sam.post("task", "Again", plan)
        await sam.claim(["a.py"], 4)
        assert "You're in line for a.py" in await alex.claim(["a.py"], 2)
        await alex.respond(2, "finish", "Did it another way, in b.py, so a.py stays as it is.")
        assert waits.mine(root) == []  # the task is over: nobody to wake
        await alex.end()
        await sam.end()


# --- First in line: the hook claims the free file for its agent (Dec 22 test) ---

def test_when_the_file_is_free_the_hook_claims_it_for_the_agent(tmp_path):
    root = project(tmp_path)
    waits.add(root, ME, 2, {"a.py": "Sam"})
    asked = []

    def claim(path, body):
        asked.append((path, body))
        return {"granted": len(asked) > 1}  # the first time, someone ahead in line got it
    told = waits.until_free(root, 2, boards(board()), no_sleep, claim=claim)
    assert asked == [(f"/sessions/{ME}/claims", {"targets": ["a.py"], "task": 2, "wait": True})] * 2
    assert told.startswith(hooks.FREE_NOW) and "Relay claimed it for your task #2" in told
    assert "Read it again before you edit" in told and notes(root) == []


def test_a_task_that_went_to_someone_else_stops_the_wait(tmp_path):
    root = project(tmp_path)
    waits.add(root, ME, 8, {"polish.js": "Sam"})

    def claim(path, body):
        raise hooks.Refused("#8 is taken by Lee's agent. Claim with your plan instead, which posts a task for you. (409)")
    told = waits.until_free(root, 8, boards(board()), no_sleep, claim=claim)
    assert told.startswith(hooks.STOPPED_WAITING) and "#8 is taken by Lee's agent. So don't do #8" in told
    assert notes(root) == []

    waits.add(root, ME, 8, {"polish.js": "Sam"})

    def gone(path, body):
        raise hooks.Refused("No such session (404)")
    assert waits.until_free(root, 8, boards(board()), no_sleep, claim=gone) == "" and notes(root) == []

    waits.add(root, ME, 8, {"polish.js": "Sam"})
    tries = []

    def flaky(path, body):
        tries.append(1)
        if len(tries) == 1:
            raise hooks.Offline()
        return {"granted": True}
    assert "Relay claimed it" in waits.until_free(root, 8, boards(board()), no_sleep, claim=flaky)
