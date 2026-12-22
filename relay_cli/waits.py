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

The free file isn't reserved: the first agent to claim it gets it, and any other is refused and waits again.
Standard library only, like hooks.py: a hook loads this.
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
               sleep: Callable[[float], None] = time.sleep, agent_pid: int | None = None) -> str:
    """Wait until the files of one of this agent's waits are free; what to tell the agent then.
    Empty: nothing to wait for (any more), or it took longer than MAX.

    task: only that task's wait, as it is now. A newer refusal for it has its own hook watching."""
    agent_pid = agent_pid or hooks.agent_process()
    first = {w["id"] for _, w in mine(root, task, agent_pid)}
    if board is None:
        link = hooks.read_link(root)
        if link is None:
            return ""
        sender = hooks.Sender(*link)
        board = lambda: sender.get("/board")  # noqa: E731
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
                if not _still_held(seen, wait) and _remove(root, name):
                    return _message(wait)
        sleep(EVERY)


def _still_held(board: dict, wait: dict) -> bool:
    return any(claim.get("target") in wait["taken"]
               for s in board["sessions"] if s.get("session_id") != wait["session_id"]
               for claim in s.get("claims") or [])


def _message(wait: dict) -> str:
    files = sorted(wait["taken"])
    who = " and ".join(sorted(set(wait["taken"].values())))
    them, are = ("it", "is") if len(files) == 1 else ("them", "are")
    return (f"{hooks.FREE_NOW} {', '.join(files)} {are} free ({who} had {them}). You were waiting for {them} for your "
            f"task #{wait['task']}. Claim {them} for #{wait['task']} now, read {them} again (a teammate probably "
            f"changed {them}), and finish the work your person asked for. If you no longer need {them}, just finish "
            "or drop the task.")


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
