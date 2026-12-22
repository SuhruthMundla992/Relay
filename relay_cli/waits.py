"""Waiting for a file a teammate's agent holds, and waking this agent when it's free. See planning/plan/relay_cli/waits.md.

A refused agent used to end its turn and wait for its person to say "it's free now" (the Dec 21
three-agent test). Now:

1. `relay mcp` leaves a wait note in .relay/ when a claim is refused: the task, and who has which file.
2. A hook watches the board until nobody else holds those files, then tells the agent to claim them:
   - Claude Code: a background hook (asyncRewake), started by the refused claim itself. Exiting with
     code 2 wakes the agent, even after its turn ended. Its person can keep talking to it meanwhile.
   - Codex and Grok Build can't be woken once idle, so their Stop hook waits: the turn stays open,
     and blocking the stop makes the agent carry on.
3. The note goes away when the agent gets the files, ends the task, or quits, or after MAX seconds.

The waiting agent is in line for the file (the server's claim_queue): when it's free, the hook claims it
for the agent right away, and anyone who asks later is refused and told who is ahead. Its task can't be
taken from it meanwhile. If it was anyway (taken before it waited, or finished by someone), the hook stops
waiting and says so. Standard library only, like hooks.py: a hook loads this.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from collections.abc import Callable

from relay_cli import hooks

MAX = 30 * 60  # seconds one wait lasts. A claim nobody uses lapses after 20 minutes (claims.IDLE_AFTER)
JUST_NOW = 20  # seconds: a wait note this new belongs to the claim that started this hook
EVERY = 3.0  # seconds between looks at the board


# --- The notes (written by `relay mcp`) ---

def _name(pid: int, task: int) -> str:
    return f"wait-{pid}-{task}.json"


def add(root: Path, session_id, task: int, taken: dict[str, str]) -> bool:
    """This agent was refused `taken` ({file: who has it}) for its task. False: it can't be woken."""
    agent_pid = hooks.agent_process()
    if agent_pid is None:
        return False
    hooks._save(root, _name(os.getpid(), task), {
        "id": os.urandom(6).hex(), "pid": os.getpid(), "agent_pid": agent_pid, "session_id": str(session_id),
        "task": task, "taken": taken, "since": time.time()})
    return True


def got(root: Path, targets: list[str]) -> None:
    """This agent now holds these files: it isn't waiting for them any more."""
    for name, wait in _notes(root):
        left = {f: who for f, who in wait["taken"].items() if f not in targets}
        if wait["pid"] != os.getpid() or len(left) == len(wait["taken"]):
            continue
        if left:
            hooks._save(root, name, {**wait, "taken": left})
        else:
            _remove(root, name)


def drop(root: Path, task: int | None = None) -> None:
    """The task ended (or, with no task, this `relay mcp` is quitting): stop waiting."""
    for name, wait in _notes(root):
        if wait["pid"] == os.getpid() and task in (None, wait["task"]):
            _remove(root, name)


def _notes(root: Path) -> list[tuple[str, dict]]:
    """Every wait note whose `relay mcp` still runs, oldest first. Others are removed."""
    from relay_cli.config import _pid_alive

    found = []
    for file in (root / hooks.STATE_DIR).glob("wait-*.json"):
        wait = hooks._load(root, file.name)
        if wait is None:
            continue
        if not (isinstance(wait.get("taken"), dict) and isinstance(wait.get("since"), (int, float))
                and _pid_alive(wait.get("pid", -1))):
            _remove(root, file.name)
            continue
        found.append((file.name, wait))
    return sorted(found, key=lambda n: n[1]["since"])


def _remove(root: Path, name: str) -> bool:
    """True if it was still there: of two hooks that see the file free, only one tells the agent."""
    try:
        hooks._state(root, name).unlink()
        return True
    except OSError:
        return False


# --- Waiting (in a hook) ---

def mine(root: Path, task: int | None = None, agent_pid: int | None = None) -> list[tuple[str, dict]]:
    """This agent process's waits (for one task, if given)."""
    agent_pid = agent_pid or hooks.agent_process()
    if agent_pid is None:
        return []
    return [(name, w) for name, w in _notes(root)
            if w.get("agent_pid") == agent_pid and task in (None, w.get("task"))]


def until_free(root: Path, task: int | None = None, board: Callable[[], dict | None] | None = None,
               sleep: Callable[[float], None] = time.sleep, agent_pid: int | None = None,
               claim: Callable[[str, dict], dict | None] | None = None) -> str:
    """Wait until the files of one of this agent's waits are free, claim them for it, and say what to
    tell the agent then. Empty: nothing to wait for (any more), or it took longer than MAX.

    task: only that task's wait, as it is now. A newer refusal for it has its own hook watching.
    claim: (path, body) -> the server's answer. Given a board and no claim, the agent claims them itself."""
    agent_pid = agent_pid or hooks.agent_process()
    first = {w["id"] for _, w in mine(root, task, agent_pid)}
    if board is None:
        link = hooks.read_link(root)
        if link is None:
            return ""
        sender = hooks.Sender(*link)
        board = lambda: sender.get("/board")  # noqa: E731
        claim = claim or sender
    while True:
        waits = [(n, w) for n, w in mine(root, task, agent_pid) if task is None or w["id"] in first]
        for name, wait in list(waits):
            if time.time() - wait["since"] > MAX:
                _remove(root, name)
                waits.remove((name, wait))
        if not waits:
            return ""
        try:
            seen = board()
        except hooks.Offline:
            seen = None  # look again soon
        except (hooks.Stop, hooks.Refused) as e:
            if "(429)" not in str(e):  # no access any more: nothing to wait for
                hooks.log(root, f"Stopped waiting for a file: {e}")
                return ""
            seen = None
        if isinstance(seen, dict) and isinstance(seen.get("sessions"), list):
            for name, wait in waits:
                if _still_held(seen, wait):
                    continue
                if claim is None:
                    if _remove(root, name):
                        return _message(wait)
                    continue
                told = _claim_for(root, name, wait, claim)
                if told:
                    return told
        sleep(EVERY)


def _claim_for(root: Path, name: str, wait: dict, claim: Callable[[str, dict], dict | None]) -> str:
    """The files look free: claim them for the agent's task (it's first in line). What to tell it;
    empty: keep waiting (someone got there first, or the server can't be reached)."""
    files = sorted(wait["taken"])
    try:
        answer = claim(f"/sessions/{wait['session_id']}/claims", {"targets": files, "task": wait["task"], "wait": True})
    except (hooks.Offline, hooks.Stop):
        return ""  # look again soon
    except hooks.Refused as e:  # the task isn't this agent's to do any more, or its session ended
        if not _remove(root, name):
            return ""
        if "(409)" not in str(e):
            hooks.log(root, f"Stopped waiting for a file: {e}")
            return ""
        return _lost(wait, str(e))
    if not isinstance(answer, dict) or not answer.get("granted"):
        return ""  # taken again, or someone is ahead in line: keep waiting
    return _message(wait, claimed=True) if _remove(root, name) else ""


def _still_held(board: dict, wait: dict) -> bool:
    return any(claim.get("target") in wait["taken"]
               for s in board["sessions"] if s.get("session_id") != wait["session_id"]
               for claim in s.get("claims") or [])


# How these read matters: an agent ignored the old "Claim it now ... and finish the work your person
# asked for", because it came outside a reply to its own call and read like injected orders (Dec 22
# test). So each says what happened and points back to what the agent itself asked for, starts with
# "[Relay]" like all of Relay's messages, and Relay's tool instructions say what these look like.

def _message(wait: dict, claimed: bool = False) -> str:
    files = sorted(wait["taken"])
    who = " and ".join(sorted(set(wait["taken"].values())))
    them, are = ("it", "is") if len(files) == 1 else ("them", "are")
    task = wait["task"]
    if claimed:
        return (f"{hooks.FREE_NOW} {', '.join(files)} {are} free ({who} had {them}), and Relay claimed {them} for "
                f"your task #{task}, as you asked when you were told to wait. Read {them} again before you edit "
                f"({who} probably changed {them}), then carry on with #{task}. If you no longer need {them}, finish "
                f"or drop #{task}, which releases {them}.")
    return (f"{hooks.FREE_NOW} {', '.join(files)} {are} free ({who} had {them}). You asked Relay to wait for "
            f"{them} for your task #{task}. Claim {them} for #{task}, read {them} again (a teammate probably "
            f"changed {them}), then carry on with #{task}. If you no longer need {them}, finish or drop #{task}.")


def _lost(wait: dict, reason: str) -> str:
    """The task the agent waited for isn't its own any more (the server's reason, first sentence)."""
    why = reason.removesuffix(" (409)").split(". ")[0].rstrip(".")
    return (f"{hooks.STOPPED_WAITING} Relay stopped waiting for {', '.join(sorted(wait['taken']))} for your task "
            f"#{wait['task']}: {why}. So don't do #{wait['task']}; tell your person, and carry on with anything else "
            "they asked for.")


# --- `relay hook wait`: Claude Code's background hook, run after each claim ---

def cli(agent: str, stdin: str | None = None) -> int:
    """2, with the message on stderr, wakes the agent. 0: nothing to say. Never raises."""
    root = None
    try:
        found = hooks.find_agent(agent)
        data = json.loads(sys.stdin.read() if stdin is None else stdin or "{}")
        if found is None or found.wakes != "background" or not isinstance(data, dict):
            return 0
        if not hooks._text(data.get("tool_name")).endswith("relay__claim"):
            return 0
        really = hooks.running_agent()
        if really is not None and really is not found:
            return 0  # another agent running this one's hooks
        folder = hooks._text(data.get("cwd")) or os.environ.get("CLAUDE_PROJECT_DIR")
        root = hooks.find_project(Path(folder) if folder else Path.cwd())
        if root is None:
            return 0
        hooks.save_payload(root, found, "wait", data)
        task = hooks._dict(data.get("tool_input")).get("task")
        if task is None:  # claimed with a plan: the task was posted by the claim itself, so its note is brand new
            new = [w["task"] for _, w in mine(root) if time.time() - w["since"] < JUST_NOW]
            task = new[-1] if new else None
        if task is None or not mine(root, int(task)):
            return 0  # the claim was granted
        task = int(task)
        text = until_free(root, task)
        turn = hooks._turn_file(hooks._text(data.get("session_id")) or "default")
        if not text:
            hooks.end_held_turn(root, turn, found.name)
            return 0
        hooks.resume_held_turn(root, turn)
        sys.stderr.buffer.write((text + "\n").encode("utf-8"))
        sys.stderr.flush()
        return 2
    except BaseException as e:  # noqa: BLE001  (never fail the agent, whatever went wrong)
        if root is not None:
            hooks.log(root, f"wait --agent {agent}: {type(e).__name__}: {e}")
        return 0
