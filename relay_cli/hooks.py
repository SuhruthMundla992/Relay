"""`relay hook <event> --agent <name>`: what a coding agent runs at each prompt, edit and turn end. See hooks.md.

The agent starts this as a short-lived program and passes its own JSON on
stdin. One adapter per agent turns that JSON into the same three things:
which conversation, the prompt's text, and which files were edited. The rest
is shared by every agent:

- prompt: remove secrets (relay_core/scrub.py), give the prompt a new client_id,
  remember it as this conversation's current turn, and send it.
- edit:   send the edited files (as project paths) for the current turn.
- stop:   send "the turn finished" and forget the turn. If the agent is waiting for a file a
  teammate holds, the turn stays open instead, until the file is free (waits.py).
- wait:   (Claude Code only) watch for that file in the background, and wake the agent.

Rules, because the agent waits for us and reads what we print:
- Fast: short timeouts, and no work beyond what this event needs. It also loads
  only Python's standard library and the pure scrubber: httpx, Pydantic and
  asyncio each take most of a second to load, and the agent waits on every
  prompt. That's why it sends with urllib, not api_client.py, and why `relay`
  starts at entry.py, which comes straight here for `relay hook`.
- Quiet: stdout goes into the agent's context, so it prints only what the agent
  should read: the server's briefing (prompt) or note about a file (first edit
  of it this turn), and only when that reply is to this hook's own item.
- Never fails the agent: every error is caught and the exit code is always 0.
  (Exit code 2 would block the person's prompt in Claude Code.)

Offline: everything to send is first saved as an outbox file in .relay/, then
sent oldest first. Whatever can't be sent stays there and goes out on the next
hook. Resending is safe: the server stores each client_id once, and edits and
"finished" change nothing the second time.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

# Slow to load, so only where they're used: urllib (sending), hashlib and scrub (prompts).
# dataclasses too: it loads `inspect`, about 60 ms, so the classes below are written out.

STATE_DIR = ".relay"
SETTINGS_FILE = "settings.json"  # daemon.SETTINGS_FILE: the folder's link to its project
LOG_FILE = "hook.log"
LOG_MAX = 64 * 1024  # bytes; then the log starts again (the old one is kept as hook.log.old)

EVENTS = ("prompt", "edit", "stop", "tool")  # "tool": after any tool, only for agents with tool_hook
EDITED_BATCH = 50  # the server takes at most 50 files per request
SEND_BUDGET = 2.5  # seconds: after this, leave the rest of the outbox for the next hook
OUTBOX_MAX_AGE = 7 * 24 * 3600  # seconds: older unsent items are dropped
TURN_MAX_AGE = 24 * 3600  # seconds: a turn file this old is a leftover (the agent never said "stop")
ENV_FILE_LIMIT = 256 * 1024  # bytes: .env files bigger than this aren't read
PROMPT_MAX = 4000  # = schemas.PROMPT_MAX (a test checks); not imported, because Pydantic is slow to load
REQUEST_TIMEOUT = 3.0  # seconds, for each request
STARTUP_WAIT = 3.0  # seconds the prompt hook waits for a relay mcp that's starting (note_starting)
STARTING_MAX = 15.0  # seconds a "starting" note counts; after that relay mcp is stuck or gave up
PAYLOADS_KEPT = 50  # saved payloads kept, when saving is on (save_payload)
FREE_NOW = "[Relay] Free now:"  # how the message that wakes a waiting agent starts (waits.py)
STOPPED_WAITING = "[Relay] Stopped waiting:"  # ... or tells it the task it waited for went to someone else
BEFORE_FINISHING = "[Relay] Before you finish:"  # = briefing.END_HEAD's start (a test checks)
# Relay's own messages that keep an agent going: Cursor sends them back through its prompt hook as the
# next "prompt", and Claude Code inside <task-notification>. They're not its person's prompts.
WAKES = (FREE_NOW, STOPPED_WAITING, BEFORE_FINISHING)
KEEP_GOING_MAX = 3  # "before you finish" messages in one turn: two agents asking each other can't go on forever
REPLY_MAX = 1_000_000  # bytes of a reply read at most (a briefing is capped at 4000 characters)


# --- What every adapter produces ---

class HookInput:
    def __init__(self, conversation: str, folder: str | None = None, prompt: str | None = None,
                 files: list[str] | None = None, quitting: bool = False, repeats: bool = False):
        self.conversation = conversation  # the agent's own id for this conversation, to find its current turn
        self.folder = folder  # where the agent says it's working
        self.prompt = prompt  # prompt: what the person typed
        self.files = files or []  # edit: the files changed, as the agent gave them
        self.quitting = quitting  # stop: the session is closing, not only the turn
        self.repeats = repeats  # prompt: sent before every model call, so the same prompt comes again in a turn


class Outcome:
    """What the hook found worth telling the agent: the server's reply to this hook's own item."""

    def __init__(self, context: str = ""):
        self.context = context  # text for the model to read (a briefing, or a note about a file); empty: say nothing


class Agent:
    def __init__(self, name: str, read: Callable[[str, dict], HookInput | None], reply: Callable[[str, Outcome], str],
                 programs: tuple[str, ...] = (), notes_later: bool = False, brief_later: bool = False,
                 wakes: str = "", run_by: tuple[str, ...] = (), tool_hook: bool = False):
        self.name = name  # as teammates see it; must match `relay mcp --agent`, because the server compares them
        self.read = read  # (event, the agent's JSON) -> what happened, or None
        self.reply = reply  # (event, outcome) -> what to print, in this agent's format
        self.programs = programs  # its program's name, lower case, without ".exe" (see running_agent)
        self.notes_later = notes_later  # can't show a note after an edit: keep it for the next prompt event
        self.brief_later = brief_later  # can't show a briefing at a prompt: keep it for the turn's first tool call
        # How a waiting agent hears its file is free (waits.py): "background", a hook that can wake it
        # when it's idle; "stop", its Stop hook waits and keeps the turn going; "", it can't be told.
        self.wakes = wakes
        self.run_by = run_by  # other agents (keys) whose programs run this one's hooks: named after them
        # A separate hook after every tool ("tool"), the only one whose output reaches the agent: what
        # waits (brief_later, notes_later) goes out there. Cursor: its afterFileEdit can't reply.
        self.tool_hook = tool_hook


# Said once a turn, before the first edit, to agents briefed at their first tool call (brief_later).
# The server's reminder comes only after an unclaimed edit: in the Dec 20 two-computer test Grok
# edited with no task or claim, so its teammate saw a changed file and no reason.
CLAIM_FIRST = ("Relay: if you're going to edit files, claim them first with your plan "
               "(skip this if you already have, or if you're only reading).")


# --- The adapters (planning/plan/relay_cli/hook_adapters.md) ---
# Parse defensively: a missing key, an extra key or an odd type must never fail the hook.
# Facts marked "unconfirmed" in hook_adapters.md are read from several likely keys; turn on
# saving payloads (see save_payload) to check them against a real agent.

def _get(data, *path):
    """data["a"]["b"]..., or None if anything on the way is missing or not a dict."""
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _dict(value) -> dict:
    if isinstance(value, str):  # some agents send tool arguments as a JSON string
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _path_in(args: dict, *keys: str) -> list[str]:
    for key in keys:
        if _text(args.get(key)):
            return [_windows_path(_text(args.get(key)))]
    return []


def _windows_path(path: str) -> str:
    """"/c:/Users/x" (a web-style path some editors send on Windows) as "c:/Users/x"; others as they are."""
    return path[1:] if re.match(r"^/[A-Za-z]:[/\\]", path) else path


def _context_json(event_name: str, outcome: Outcome) -> str:
    """The `hookSpecificOutput.additionalContext` form (Claude Code, Codex, Gemini CLI)."""
    return json.dumps({"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": outcome.context}})


def _keep_going(outcome: Outcome) -> str:
    """Stop, for Claude Code, Codex and Grok Build: don't end the turn, carry on with this. Nothing: it ends."""
    return json.dumps({"decision": "block", "reason": outcome.context}) if outcome.context else ""


# Claude Code: UserPromptSubmit, PostToolUse, Stop.
CLAUDE_EDIT_TOOLS = {"Edit", "Write", "MultiEdit"}


def claude_code_read(event: str, data: dict) -> HookInput | None:
    got = HookInput(conversation=_text(data.get("session_id")) or "default",
                    folder=_text(data.get("cwd")) or os.environ.get("CLAUDE_PROJECT_DIR"))
    if event == "prompt":
        got.prompt = _text(data.get("prompt"))
        return got if got.prompt else None
    if event == "edit":
        tool = data.get("tool_name")
        given = _dict(data.get("tool_input"))
        if tool in CLAUDE_EDIT_TOOLS:
            got.files = _path_in(given, "file_path")
        elif tool == "NotebookEdit":
            got.files = _path_in(given, "notebook_path")
        elif tool == "Bash":  # listed only with bashEditDiffEnabled, or in auto / bypass modes (a beta)
            diff = _dict(_get(data, "tool_response", "bashEditDiff"))
            for key in ("changedFiles", "createdFiles", "deletedFiles"):
                for item in diff.get(key) or []:
                    got.files.append(_text(item.get("path") or item.get("file_path")) if isinstance(item, dict)
                                     else _text(item))
        got.files = [f for f in got.files if f]
        return got if got.files else None
    return got  # stop


def claude_code_reply(event: str, outcome: Outcome) -> str:
    if not outcome.context:
        return ""
    if event == "prompt":
        return outcome.context  # plain text on the prompt hook goes into the model's context
    if event == "edit":  # after an edit, only this JSON field reaches the model
        return _context_json("PostToolUse", outcome)
    return _keep_going(outcome)  # stop: teammates need something first (a file it waits for wakes it in the background)


# Codex: the same events and output as Claude Code. Edits come as `apply_patch`, with the
# file names inside the patch text (unconfirmed: log a real payload).
PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+?)\s*$|^\*\*\* Move to: (.+?)\s*$", re.MULTILINE)


def codex_read(event: str, data: dict) -> HookInput | None:
    got = HookInput(conversation=_text(data.get("session_id")) or "default", folder=_text(data.get("cwd")) or None)
    if event == "prompt":
        got.prompt = _text(data.get("prompt"))
        return got if got.prompt else None
    if event == "edit":
        given = _dict(data.get("tool_input"))
        patch = given.get("command") if "command" in given else data.get("tool_input")
        if isinstance(patch, list):  # ["apply_patch", "<patch>"]
            patch = "\n".join(p for p in patch if isinstance(p, str))
        got.files = [a or b for a, b in PATCH_FILE.findall(patch)] if isinstance(patch, str) else []
        got.files = got.files or _path_in(given, "file_path", "path")
        return got if got.files else None
    return got


def codex_reply(event: str, outcome: Outcome) -> str:
    if not outcome.context or event == "stop":
        return _keep_going(outcome) if event == "stop" else ""  # Stop expects JSON or nothing
    # Always JSON: Codex reads any output starting with "{" or "[" as JSON (looks_like_json in
    # codex-rs/hooks/src/engine/output_parser.rs), and a briefing starts with "[Relay 12:00 UTC]".
    return _context_json("UserPromptSubmit" if event == "prompt" else "PostToolUse", outcome)


# Gemini CLI: BeforeAgent, AfterTool (write_file, replace), AfterAgent. stdout must be JSON, always.
def gemini_read(event: str, data: dict) -> HookInput | None:
    got = HookInput(conversation=_text(data.get("session_id")) or os.environ.get("GEMINI_SESSION_ID") or "default",
                    folder=_text(data.get("cwd")) or os.environ.get("GEMINI_PROJECT_DIR"))
    if event == "prompt":
        got.prompt = _text(data.get("prompt"))
        return got if got.prompt else None
    if event == "edit":
        got.files = _path_in(_dict(data.get("tool_input")), "file_path", "absolute_path", "path")
        return got if got.files else None
    return got


def gemini_reply(event: str, outcome: Outcome) -> str:
    if outcome.context and event == "prompt":
        return _context_json("BeforeAgent", outcome)
    if outcome.context and event == "edit":
        return _context_json("AfterTool", outcome)
    return "{}"


# Antigravity: PreInvocation (before every model call; the prompt is `lastUserInput`),
# PostToolUse (edit_file, write_file; the path is `toolCall.args.Path`), Stop.
def antigravity_read(event: str, data: dict) -> HookInput | None:
    roots = data.get("workspacePaths")
    folder = roots[0] if isinstance(roots, list) and roots and isinstance(roots[0], str) else _text(data.get("cwd"))
    got = HookInput(conversation=_text(data.get("conversationId")) or "default", folder=folder or None)
    if event == "prompt":
        got.prompt = _text(data.get("lastUserInput"))
        got.repeats = True  # PreInvocation runs before every model call, not once per prompt
        return got if got.prompt else None
    if event == "edit":
        got.files = _path_in(_dict(_get(data, "toolCall", "args")), "Path", "path", "TargetFile", "file_path")
        return got if got.files else None
    # Stop: carry on only after a turn that ended normally; never after the person cancelled, an
    # error, or a limit (antigravity.google/docs/hooks: terminationReason, Dec 22).
    got.quitting = _text(data.get("terminationReason")) in ANTIGRAVITY_STOPPED
    return got


ANTIGRAVITY_STOPPED = {"USER_CANCELED", "ERROR", "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS",
                       "MAX_TOKEN_BUDGET_EXCEEDED"}


def antigravity_reply(event: str, outcome: Outcome) -> str:
    if event == "prompt" and outcome.context:
        return json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": outcome.context}}]})
    if event == "stop":  # "continue" re-enters the loop, with reason as a system message; nothing: it stops
        return json.dumps({"decision": "continue", "reason": outcome.context}) if outcome.context else ""
    return "{}"


# GitHub Copilot: userPromptSubmitted (its output is ignored), postToolUse (edit, create;
# the path key isn't documented), agentStop (the end of a turn; sessionEnd is the whole session).
def copilot_read(event: str, data: dict) -> HookInput | None:
    got = HookInput(conversation=_text(data.get("sessionId")) or _text(data.get("session_id")) or "default",
                    folder=_text(data.get("cwd")) or None)
    if event == "prompt":
        got.prompt = _text(data.get("prompt"))
        return got if got.prompt else None
    if event == "edit":
        if _text(data.get("toolName")) not in ("edit", "create"):
            return None
        got.files = _path_in(_dict(data.get("toolArgs")), "path", "file_path", "filePath", "file")
        return got if got.files else None
    return got


def copilot_reply(event: str, outcome: Outcome) -> str:
    if event == "edit" and outcome.context:
        return json.dumps({"additionalContext": outcome.context})
    return ""  # the prompt hook can't add context (Copilot's agent calls get_briefing instead)


# Cursor, and Grok Build's app window (Cursor's, docs.grok.com/build/agents-window/hooks, Dec 22):
# beforeSubmitPrompt (can't add context: its agent calls get_briefing), afterFileEdit (file_path),
# stop (status: completed, aborted or error; a followup_message is sent as the next user message).
# Every hook gets conversation_id and hook_event_name. Something else running these hooks (Grok
# Build's terminal reads some of .cursor/) sends another shape: ignored, its own hooks count it.
def cursor_read(event: str, data: dict) -> HookInput | None:
    if "hook_event_name" not in data or "conversation_id" not in data:
        return None
    roots = data.get("workspace_roots")
    folder = roots[0] if isinstance(roots, list) and roots and isinstance(roots[0], str) else None
    got = HookInput(conversation=_text(data.get("conversation_id")) or _text(data.get("session_id")) or "default",
                    folder=_windows_path(folder) if folder else None)
    if event == "prompt":
        got.prompt = _text(data.get("prompt"))
        return got if got.prompt else None
    if event == "edit":
        got.files = _path_in(data, "file_path", "path")
        return got if got.files else None
    if event == "tool":
        return got  # no files (afterFileEdit has them): it carries what waits for the agent
    got.quitting = _text(data.get("status")) not in ("", "completed")  # stopped or failed: don't hold it
    return got


def cursor_reply(event: str, outcome: Outcome) -> str:
    if event == "tool" and outcome.context:  # postToolUse: additional_context reaches the agent
        return json.dumps({"additional_context": outcome.context})
    if event == "stop" and outcome.context:  # a file it waited for is free: carry on with this
        return json.dumps({"followup_message": outcome.context})
    return ""


# Grok Build (xAI): UserPromptSubmit, PostToolUse, Stop, in Claude Code's file format. Fields
# are camelCase, with Claude's snake_case copies of some (session_id, tool_name, tool_input).
# Its own edit tools are search_replace, hashline_edit and write; under its Cursor preset,
# StrReplace and Write. A prompt hook's output never reaches the model (Grok's docs: "an
# allowing hook's stdout / additionalContext is discarded"), so its agent calls get_briefing;
# after an edit, hookSpecificOutput.additionalContext does reach it.
GROK_EDIT_TOOLS = {"search_replace", "hashline_edit", "write", "StrReplace", "Write", "Edit", "MultiEdit"}


def grok_read(event: str, data: dict) -> HookInput | None:
    got = HookInput(conversation=_text(data.get("sessionId")) or _text(data.get("session_id"))
                    or os.environ.get("GROK_SESSION_ID") or "default",
                    folder=_text(data.get("cwd")) or _text(data.get("workspaceRoot"))
                    or os.environ.get("GROK_WORKSPACE_ROOT"))
    if event == "prompt":
        got.prompt = _text(data.get("prompt"))
        return got if got.prompt else None
    if event == "edit":
        if (_text(data.get("toolName")) or _text(data.get("tool_name"))) not in GROK_EDIT_TOOLS:
            return got  # any other tool: no files, but it can carry the prompt's briefing (brief_later)
        given = _dict(data.get("toolInput") if "toolInput" in data else data.get("tool_input"))
        got.files = _path_in(given, "file_path", "path", "target_file", "filePath")
        return got
    got.quitting = _text(data.get("reason")) not in ("", "end_turn")  # it also stops as the session closes
    return got


def grok_reply(event: str, outcome: Outcome) -> str:
    if event == "edit" and outcome.context:
        return _context_json("PostToolUse", outcome)
    if event == "stop":
        return _keep_going(outcome)
    return ""  # the prompt hook can't add context (its agent calls get_briefing)


AGENTS = {
    "claude-code": Agent("Claude Code", claude_code_read, claude_code_reply, programs=("claude",),
                         wakes="background"),
    "codex": Agent("Codex", codex_read, codex_reply, programs=("codex",), wakes="stop"),
    "gemini": Agent("Gemini CLI", gemini_read, gemini_reply, programs=("gemini",)),
    "antigravity": Agent("Antigravity", antigravity_read, antigravity_reply, programs=("antigravity",),
                         notes_later=True),
    "copilot": Agent("GitHub Copilot", copilot_read, copilot_reply, programs=("copilot", "code")),
    # Briefings and edit notes wait for its next tool call (postToolUse), like Grok Build's: neither its
    # prompt hook nor its afterFileEdit can reach the agent. Grok Build's app window runs these hooks.
    "cursor": Agent("Cursor", cursor_read, cursor_reply, programs=("cursor",), wakes="stop", run_by=("grok",),
                    brief_later=True, notes_later=True, tool_hook=True),
    # Grok Build installs as ~/.grok/bin/agent-host.exe (Windows, 2.0.25), with `grok` as its command.
    "grok": Agent("Grok Build", grok_read, grok_reply, programs=("grok", "agent-host"), brief_later=True,
                  wakes="stop"),
}


def find_agent(given: str) -> Agent | None:
    """By key ("claude-code") or display name ("Claude Code"), any case."""
    key = given.strip().lower()
    return AGENTS.get(key) or next((a for a in AGENTS.values() if a.name.lower() == key), None)


def running_agent(me: int | None = None, processes: Callable | None = None) -> Agent | None:
    """The agent whose program started this one, by the program's name, or None if it's not one we know.

    Needed because files are shared between agents: Copilot also runs the hooks in
    .claude/settings.json, and VS Code reads the same .mcp.json as Claude Code. Programs
    that run under Node or Python ("node") can't be told apart this way: then None.
    """
    found = agent_process_info(me, processes)
    if found is None:
        return None
    program = found[1].lower().rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    stem = program.removesuffix(".exe")  # a whole name with a dash, like Grok's "agent-host"
    name = re.split(r"[\s._-]", program, maxsplit=1)[0]  # "codex-x86_64.exe" is Codex
    return next((a for a in AGENTS.values() if stem in a.programs or name in a.programs), None)


def agent_name(given: str) -> str:
    """For `relay mcp --agent`: the agent that really started it if we can tell, else what was given."""
    try:
        found = running_agent()
    except Exception:  # noqa: BLE001  (a guess; never stop relay mcp over it)
        found = None
    return found.name if found else given


# --- The command ---

def cli(args: list[str]) -> int:
    """`relay hook EVENT --agent NAME`, from entry.py. Always exit code 0 (but see `wait`)."""
    event, agent, rest = "", "claude-code", list(args)
    while rest:
        word = rest.pop(0)
        if word == "--agent" and rest:
            agent = rest.pop(0)
        elif word.startswith("--agent="):
            agent = word.split("=", 1)[1]
        elif not word.startswith("-") and not event:
            event = word
    if event == "wait":
        from relay_cli import waits

        return waits.cli(agent)  # the one hook that may exit with 2: that wakes the agent
    printed = main(event, agent)
    if printed:
        sys.stdout.write(printed + "\n")
        sys.stdout.flush()
    return 0


def main(event: str, agent: str, stdin: str | None = None, env: dict | None = None) -> str:
    """Run one hook and return what to print. Never raises."""
    root, found = None, None
    try:
        found = find_agent(agent)
        if found is None or event not in EVENTS or (event == "tool" and not found.tool_hook):
            return ""  # an unknown agent or event: do nothing rather than break the agent
        data = json.loads(sys.stdin.read() if stdin is None else stdin or "{}")
        if not isinstance(data, dict):
            return ""
        got = found.read(event, data)
        if got is None:
            return found.reply(event, Outcome())  # nothing for us (Gemini CLI still needs its "{}")
        root = find_project(Path(got.folder) if got.folder else Path.cwd())
        if root is None and got.folder:  # a folder written oddly: project hooks run in the project (Cursor)
            root = find_project(Path.cwd())
        if root is None:
            return found.reply(event, Outcome())  # not a Relay project: nothing to do
        save_payload(root, found, event, data)
        really = running_agent()
        name = found.name
        if really is not None and really is not found:
            if not any(AGENTS.get(k) is really for k in found.run_by):
                # Another agent running this one's hooks (Copilot reads .claude/settings.json):
                # its own hooks record the prompt, under its own name.
                return found.reply(event, Outcome())
            name = really.name  # Grok Build's app window, with Cursor's hooks: say Grok Build
        if event != "stop":
            note_working(root)  # which project this agent really works in (relay mcp checks it: working_elsewhere)
        # The after-every-tool hook is an "edit" with no files: it hands over what waits (brief_later).
        outcome = handle(root, "edit" if event == "tool" else event, name, got, env=env, notes_later=found.notes_later,
                         brief_later=found.brief_later, wakes=found.wakes)
        return found.reply(event, outcome)
    except BaseException as e:  # noqa: BLE001  (never fail the agent, whatever went wrong)
        if root is not None:
            log(root, f"{event} --agent {agent}: {type(e).__name__}: {e}")
        return "{}" if found is not None and found.reply is gemini_reply else ""  # Gemini CLI: JSON, always


def handle(root: Path, event: str, agent: str, got: HookInput, env: dict | None = None,
           send: Callable | None = None, home: Path | None = None, notes_later: bool = False,
           brief_later: bool = False, wakes: str = "") -> Outcome:
    """Record the event in the outbox, then send what can be sent.

    notes_later: the agent can't show a note after an edit (Antigravity), so file notes wait
    in the turn file and go out with its next prompt event, which runs before every model call.
    brief_later: the agent can't show a briefing at a prompt (Grok Build drops that output), so
    it waits in the turn file and goes out after the turn's first tool call, usually a read,
    before the agent edits anything. Its "edit" hook runs after every tool, with no files
    for tools that aren't edits.
    wakes: how the agent hears that a file it waits for is free (Agent.wakes)."""
    outcome = Outcome()
    if event == "prompt" and _wakes_us(got.prompt):
        return outcome  # our own message waking the agent, not its person's prompt: the turn goes on
    briefing = ""  # brief_later: the prompt's briefing, taken from the turn file at a tool call
    turn_name = _turn_file(got.conversation)
    if event == "prompt" and got.repeats:
        heard = _fingerprint(got.prompt)
        with locked(root, turn_name):
            turn = _load(root, turn_name)
            if turn and turn.get("prompt_hash") == heard:  # the same turn, another model call
                waiting = [t for t in turn.pop("waiting", None) or [] if isinstance(t, str)]
                if waiting:
                    _save(root, turn_name, turn)
                outcome.context = "\n\n".join(waiting)
                return outcome
    if event == "prompt":
        from relay_core.scrub import scrub

        _tidy_turns(root)
        text = scrub(got.prompt, env_values(root) if env is None else env.values()).text
        text = text.strip()[:PROMPT_MAX]
        if not text:
            return outcome
        client_id = uuid.uuid4()
        session = find_session(root, agent, wait=STARTUP_WAIT)
        prompt = {"client_id": str(client_id), "agent": agent, "session_id": str(session) if session else None,
                  "text": text, "sent_at": datetime.now(timezone.utc).isoformat()}
        heard = _fingerprint(got.prompt)  # to spot the same prompt again
        turn = {"client_id": str(client_id), "started": time.time(), "edited": [], "prompt_hash": heard}
        if brief_later:  # so `relay mcp` (get_briefing) can find this agent's waiting briefing
            turn["agent_pid"] = agent_process()
            turn["remind"] = True  # CLAIM_FIRST is still to be said this turn
        with locked(root, turn_name):
            open_before = _load(root, turn_name)
            _save(root, turn_name, turn)
        if open_before and open_before.get("client_id"):
            # A prompt sent while the agent is still working joins the same turn (Claude Code gives
            # it the same prompt_id, and only one Stop comes). The earlier prompt ends here, or it
            # would stay open for good (seen in the Dec 18 manual test).
            queue(root, "finished", uuid.UUID(open_before["client_id"]), None)
        mine = [queue(root, "prompt", client_id, prompt)]
        answer = "briefing"
    elif event == "edit":
        files = unique_paths(project_path(root, f) for f in got.files)
        if brief_later:  # an edit already: the server's own reminder says it, if it's needed
            outcome.context = _take_waiting(root, turn_name, remind=not files)
        if not files:
            return outcome
        # Several edit hooks can run at once (an agent editing files in parallel): the lock
        # makes each read-and-update of the turn file wait for the one before it.
        with locked(root, turn_name):
            turn = _load(root, turn_name)
            if not turn:
                return outcome  # no prompt seen for this conversation (e.g. installed mid-turn)
            done = set(turn.get("edited") or [])
            first_time = [f for f in files if same_file(f) not in done]
            if first_time:
                turn["edited"] = sorted(done | {same_file(f) for f in first_time})
                _save(root, turn_name, turn)
        client_id = uuid.UUID(turn["client_id"])
        briefing = outcome.context
        running = _running_session(root, agent)
        # All files go up: the server works out which are new this turn and gives a note only for those.
        mine = [queue(root, "edited", client_id, {"files": files[start:start + EDITED_BATCH], **running})
                for start in range(0, len(files), EDITED_BATCH)]
        answer = "note"
    else:  # stop
        if not got.quitting:  # teammates need something from it: the turn goes on, no new prompt needed (#50)
            outcome.context = _before_finishing(root, turn_name, agent, send, home)
            if outcome.context:
                return outcome
        if wakes and not got.quitting:
            from relay_cli import waits

            if waits.mine(root):  # it was refused a file: the turn isn't over, only paused
                if wakes == "background":
                    _hold_turn(root, turn_name)
                    return outcome
                send_outbox(root, send=send, home=home)
                outcome.context = waits.until_free(root)
                if outcome.context:
                    return outcome
        with locked(root, turn_name):
            turn = _load(root, turn_name)
            _state(root, turn_name).unlink(missing_ok=True)
        if not turn:
            return outcome
        queue(root, "finished", uuid.UUID(turn["client_id"]), _running_session(root, agent) or None)
        mine, answer = [], ""
    replies = dict.fromkeys(mine)
    send_outbox(root, send=send, home=home, replies=replies)
    # Only the replies to this hook's own items: a briefing for an older prompt sent late
    # (after being offline) is about a turn that's over, and a stale briefing is worse than none.
    found = [r.get(answer) for r in replies.values() if isinstance(r, dict) and answer]
    outcome.context = "\n\n".join(t.strip() for t in found if isinstance(t, str) and t.strip())
    if event == "edit" and brief_later and briefing:
        outcome.context = "\n\n".join(t for t in (briefing, outcome.context) if t)
    if event == "prompt" and brief_later and outcome.context:
        with locked(root, turn_name):
            turn = _load(root, turn_name)
            if turn and turn.get("client_id") == str(client_id):  # still this prompt's turn
                turn["waiting"] = [*(turn.get("waiting") or []), outcome.context]
                _save(root, turn_name, turn)
        outcome.context = ""
    if event == "edit" and notes_later and outcome.context:
        with locked(root, turn_name):
            turn = _load(root, turn_name)
            if turn:
                turn["waiting"] = [*(turn.get("waiting") or []), outcome.context]
                _save(root, turn_name, turn)
        outcome.context = ""
    return outcome


def _before_finishing(root: Path, turn_name: str, agent: str, send: Callable | None = None,
                      home: Path | None = None) -> str:
    """At the end of a turn: questions and tasks teammates aimed at this person, and flags on their
    notes, that it hasn't been told about at a turn's end yet. Empty: the turn can end. At most
    KEEP_GOING_MAX times a turn, so two agents asking each other questions can't keep going forever."""
    with locked(root, turn_name):
        turn = _load(root, turn_name)
    if not turn or not turn.get("client_id") or turn.get("kept_going", 0) >= KEEP_GOING_MAX:
        return ""
    if send is None:
        link = read_link(root, home)
        if link is None:
            return ""
        send = Sender(*link)
    send_outbox(root, send=send, home=home)  # the server must have the prompt first
    try:
        answer = send(f"/prompts/{turn['client_id']}/turn-end", _running_session(root, agent) or None)
    except (Offline, Stop, Refused):
        return ""  # can't ask now: the turn ends as usual, and the next briefing has it
    text = answer.get("text") if isinstance(answer, dict) else None
    if not isinstance(text, str) or not text.strip():
        return ""
    with locked(root, turn_name):
        now = _load(root, turn_name)
        if not now or now.get("client_id") != turn["client_id"]:
            return ""  # a new prompt came meanwhile: it gets the briefing
        _save(root, turn_name, {**now, "kept_going": now.get("kept_going", 0) + 1})
    return text.strip()


# --- Which project an agent really works in (Dec 22) ---
# Grok Build's window synced files to a new project while its Relay tools (relay mcp) were tied to the
# old one, so its claims and tasks went to the wrong project and its teammate never saw it. The hooks get
# the right folder from the agent at every prompt and tool; relay mcp gets its folder once, from its
# settings. So the hooks note where the agent works, per agent process, in the Relay home, and relay mcp
# refuses to act for a project the agent has moved away from.

WORKING_RECENT = 15 * 60  # seconds: activity this recent counts as "working there now"


def _working_file(agent_pid: int) -> str:
    return f"working-{agent_pid}.json"


def _relay_home() -> Path:
    return Path(os.environ["RELAY_HOME"]) if os.environ.get("RELAY_HOME") else Path.home()


def note_working(root: Path, agent_pid: int | None = None, now: float | None = None,
                 home: Path | None = None) -> None:
    """This agent process just did something in `root` (a prompt, an edit, a tool). Never raises."""
    try:
        agent_pid = agent_pid or agent_process()
        if agent_pid is None:
            return
        home = home or _relay_home()
        now = time.time() if now is None else now
        name = _working_file(agent_pid)
        seen = _load(home, name) or {}
        folders = {f: t for f, t in (seen.get("folders") or {}).items()
                   if isinstance(t, (int, float)) and now - t < 24 * 3600}
        folders[same_file(str(root.resolve()))] = now
        _save(home, name, {"folders": folders})
    except Exception:  # noqa: BLE001  (a safety net; never fail the hook over it)
        pass


def working_elsewhere(root: Path, agent_pid: int | None, now: float | None = None,
                      home: Path | None = None) -> str | None:
    """The folder this agent process works in now, if it isn't `root`: it was busy there lately, and not
    in `root`. None: it works here (or Relay can't tell). Two windows used in turn both count as here."""
    if agent_pid is None:
        return None
    seen = _load(home or _relay_home(), _working_file(agent_pid)) or {}
    now = time.time() if now is None else now
    recent = {f: t for f, t in (seen.get("folders") or {}).items()
              if isinstance(t, (int, float)) and now - t < WORKING_RECENT}
    here = same_file(str(root.resolve()))
    if not recent or here in recent:
        return None
    return max(recent, key=recent.get)


def _fingerprint(prompt: str) -> str:
    import hashlib

    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def _wakes_us(prompt: str) -> bool:
    """Is this "prompt" our own message (waits.py)? Claude Code sends it through the prompt hook too,
    inside its own <task-notification> tags. A person quoting it in a prompt is still a person's prompt."""
    return prompt.startswith(WAKES) or (prompt.lstrip().startswith("<task-notification>")
                                        and any(w in prompt for w in WAKES))


def _hold_turn(root: Path, turn_name: str) -> None:
    """Keep the turn open: edits made after the agent is woken still belong to its person's prompt."""
    with locked(root, turn_name):
        turn = _load(root, turn_name)
        if turn:
            _save(root, turn_name, {**turn, "held": agent_process() or True})


def resume_held_turn(root: Path, turn_name: str) -> None:
    """The agent is being woken: its next Stop ends the turn as usual."""
    with locked(root, turn_name):
        turn = _load(root, turn_name)
        if turn and turn.pop("held", False):
            _save(root, turn_name, turn)


def end_held_turn(root: Path, turn_name: str, agent: str, send: Callable | None = None) -> None:
    """The wait is over without the file (it took too long): if the agent stopped meanwhile, its turn
    ends now. Not if it waits for another file, or is working (then its Stop ends the turn)."""
    from relay_cli import waits

    if waits.mine(root):
        return
    with locked(root, turn_name):
        turn = _load(root, turn_name)
        if not turn or not turn.get("held"):
            return
        _state(root, turn_name).unlink(missing_ok=True)
    queue(root, "finished", uuid.UUID(turn["client_id"]), _running_session(root, agent) or None)
    send_outbox(root, send=send)


def close_held_turns(root: Path) -> None:
    """`relay mcp` calls this as it quits: this agent's paused turns won't go on. Sent by the next hook."""
    mine = agent_process()
    for file in (root / STATE_DIR).glob("turn-*.json") if mine else ():
        with locked(root, file.name):
            turn = _load(root, file.name)
            if not turn or turn.get("held") != mine:
                continue
            file.unlink(missing_ok=True)
        queue(root, "finished", uuid.UUID(turn["client_id"]), None)


def take_waiting(root: Path, agent_pid: int | None) -> tuple[str, list[uuid.UUID]]:
    """For `relay mcp`'s get_briefing: the briefing waiting for this agent's next tool call
    (brief_later), handed over now instead, and removed so the hook doesn't show it again.
    Without this, an agent that asked first heard "nothing new", then got the news a step later.

    Also this agent's open prompts, oldest first, so the server can move them to the session
    asking, with what they were shown. Prompts with nothing waiting count too: when the hook had
    already shown the briefing, get_briefing repeated it (Dec 20 two-computer test)."""
    if agent_pid is None:
        return "", []
    turns = []
    for file in (root / STATE_DIR).glob("turn-*.json"):
        turn = _load(root, file.name)
        if turn and turn.get("agent_pid") == agent_pid:
            turns.append((turn.get("started") or 0, file.name, turn.get("client_id")))
    found, prompts = [], []
    for _, name, client_id in sorted(turns, key=lambda t: t[:2]):
        found.append(_take_waiting(root, name))
        try:
            prompts.append(uuid.UUID(client_id))
        except (AttributeError, TypeError, ValueError):
            pass
    return "\n\n".join(t for t in found if t), prompts


def _running_session(root: Path, agent: str) -> dict:
    """{"session_id": ...} for the Relay session this agent process runs now, or {} if unclear.
    Sent with edits and the turn's end: the session found at the prompt can be gone by then
    (Grok Build's first MCP server only lists tools), and the server moves the prompt to this one."""
    try:
        found = find_session(root, agent)
    except Exception:  # noqa: BLE001  (a hint for the server; never fail the hook over it)
        return {}
    return {"session_id": str(found)} if found else {}


def _take_waiting(root: Path, turn_name: str, remind: bool = True) -> str:
    """The text waiting in the turn file for the agent (brief_later), removed so it's shown once.
    remind: add CLAIM_FIRST if it hasn't been said this turn. False: it's too late to say it."""
    with locked(root, turn_name):
        turn = _load(root, turn_name)
        if not turn:
            return ""
        waiting = [w for w in (turn.pop("waiting", None) or []) if isinstance(w, str)]
        unsaid = turn.pop("remind", False)
        if waiting or unsaid:
            _save(root, turn_name, turn)
    return "\n\n".join([*waiting, *([CLAIM_FIRST] if unsaid and remind else [])])


# --- Finding things on the laptop ---

def find_project(start: Path) -> Path | None:
    """The linked Relay folder holding `start` (it may be a subfolder), or None."""
    try:
        start = start.resolve()
    except OSError:
        return None
    for folder in (start, *start.parents):
        if (folder / STATE_DIR / SETTINGS_FILE).is_file():
            return folder
    return None


def project_path(root: Path, path: str) -> str | None:
    """A path as the project knows it, or None if it's outside the project or in .relay/.

    One form, whatever the agent sent: from the project folder, with "/" ("src/app.py").
    A file that exists keeps its real name's case, even if the agent wrote it differently
    (Windows finds src\\auth.py for src/Auth.py, and resolve() gives back "Auth.py").
    """
    path = path.strip().replace("\\", "/")  # a Windows path on any system: Relay paths only use "/"
    if not path:
        return None
    full = Path(path) if Path(path).is_absolute() else root / path
    try:
        inside = full.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return None
    if not inside.parts or same_file(inside.parts[0]) == same_file(STATE_DIR):
        return None
    return inside.as_posix()


def env_values(root: Path) -> list[str]:
    """Every value in the project's .env files, for scrub() to remove. Never sent anywhere."""
    from dotenv import dotenv_values  # comes with pydantic-settings

    values = []
    for file in sorted(root.glob(".env*")):
        try:
            if file.is_file() and file.stat().st_size <= ENV_FILE_LIMIT:
                values += [v for v in dotenv_values(file).values() if v]
        except (OSError, ValueError, UnicodeDecodeError):
            continue
    return values


def same_file(path: str) -> str:
    """The key for "is this the same file?": Windows ignores case (src/Auth.py is src/auth.py)."""
    return path.casefold() if os.name == "nt" else path


def unique_paths(paths) -> list[str]:
    """Project paths, each file once (the first spelling wins), sorted."""
    kept = {}
    for p in paths:
        if p:
            kept.setdefault(same_file(p), p)
    return sorted(kept.values())


# --- Which Relay session: the note `relay mcp` leaves (planning/plan/shared_context.md, "Prompts") ---
# The hook and `relay mcp` are both started by the agent app, through small helper programs
# (the `relay` launcher, a shell). Each walks up its parent processes, skipping those helpers;
# the first real program it reaches is the agent. Same agent process, same session.

WRAPPERS = {"relay", "cmd", "sh", "bash", "zsh", "fish", "dash", "powershell", "pwsh", "conhost", "uv", "uvx",
            "env", "nohup", "timeout"}


def write_session_note(root: Path, session_id: uuid.UUID, agent: str) -> None:
    """`relay mcp` calls this when its session starts or is replaced."""
    _save(root, _session_file(os.getpid()), {"pid": os.getpid(), "session_id": str(session_id), "agent": agent,
                                             "agent_pid": agent_process()})


def remove_session_note(root: Path) -> None:
    """`relay mcp` calls this as it quits."""
    _state(root, _session_file(os.getpid())).unlink(missing_ok=True)


def note_starting(args: list[str]) -> None:
    """`relay mcp`, first thing (from entry.py, before the slow imports): say a session is coming.

    Starting a session takes a second or two (loading the MCP library, asking the server). A
    prompt sent meanwhile, like one given on the agent's command line, would find no session
    and get no briefing. With this note, the prompt hook knows to wait for it. Never raises."""
    try:
        folder, agent, rest = ".", "Claude Code", list(args)
        while rest:
            word = rest.pop(0)
            if word in ("--folder", "-f", "--agent") and rest:
                value = rest.pop(0)
                folder, agent = (folder, value) if word == "--agent" else (value, agent)
            elif word.startswith("--folder="):
                folder = word.split("=", 1)[1]
            elif word.startswith("--agent="):
                agent = word.split("=", 1)[1]
        root = find_project(Path(folder))
        if root is not None:
            _save(root, _session_file(os.getpid()), {"pid": os.getpid(), "agent": agent_name(agent),
                                                     "agent_pid": agent_process(), "starting": time.time()})
    except Exception:  # noqa: BLE001  (relay mcp must start whatever happens here)
        pass


def find_session(root: Path, agent: str, me: int | None = None, wait: float = 0.0) -> uuid.UUID | None:
    """The Relay session of the `relay mcp` started by the same agent process, or None.

    None when there's no such note, or two or more (an app running several conversations
    in one process): the server then guesses, and no link beats a wrong one.

    wait: if that `relay mcp` is still starting (its "starting" note), wait up to this many
    seconds for its session. Only then: with no `relay mcp` at all, there's no waiting."""
    mine = agent_process(me)
    if mine is None:
        return None
    deadline = time.monotonic() + wait
    while True:
        found, starting = _session_notes(root, agent, mine)
        if found or not starting or time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    if len(found) != 1:
        return None
    try:
        return uuid.UUID(found[0])
    except (TypeError, ValueError):
        return None


def _session_notes(root: Path, agent: str, mine: int) -> tuple[list, bool]:
    """(the session ids of notes for this agent process, whether one of its relay mcp is still starting)."""
    from relay_cli.config import _pid_alive

    found, starting = [], False
    for file in (root / STATE_DIR).glob("mcp-*.json"):
        try:
            note = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(note, dict):
            continue
        if not _pid_alive(note.get("pid", -1)):
            file.unlink(missing_ok=True)  # left by a relay mcp that crashed
            continue
        if note.get("agent_pid") != mine or str(note.get("agent", "")).lower() != agent.lower():
            continue
        if note.get("session_id"):
            found.append(note["session_id"])
        elif isinstance(note.get("starting"), (int, float)) and time.time() - note["starting"] < STARTING_MAX:
            starting = True  # an older one gave up or is stuck (server unreachable): don't keep waiting on it
    return found, starting


def agent_process(me: int | None = None, processes: Callable[[int], tuple[int, str] | None] | None = None
                  ) -> int | None:
    """The process id of the first parent that isn't Python, the relay launcher or a shell."""
    found = agent_process_info(me, processes)
    return found[0] if found else None


def agent_process_info(me: int | None = None, processes: Callable[[int], tuple[int, str] | None] | None = None
                       ) -> tuple[int, str] | None:
    """(process id, program name) of the first parent that isn't Python, the relay launcher or a shell."""
    info = processes or process_info
    current = me or os.getpid()
    for _ in range(16):
        mine = info(current)
        if mine is None:
            return None
        parent = mine[0]
        if parent <= 0 or parent == current:
            return None
        above = info(parent)
        if above is None:
            return None
        if not _is_wrapper(above[1]):
            return parent, above[1]
        current = parent
    return None


def _is_wrapper(name: str) -> bool:
    name = name.lower().rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    name = name[:-4] if name.endswith(".exe") else name
    return name.startswith("python") or name in WRAPPERS


_windows_table: dict[int, tuple[int, str]] | None = None


def process_info(pid: int) -> tuple[int, str] | None:
    """(parent id, program name) of a running process, or None."""
    global _windows_table
    if os.name == "nt":
        if _windows_table is None:
            _windows_table = _windows_processes()
        return _windows_table.get(pid)
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists():  # Linux
        try:
            text = stat.read_text()
            name = text[text.index("(") + 1:text.rindex(")")]
            return int(text[text.rindex(")") + 2:].split()[1]), name
        except (OSError, ValueError, IndexError):
            return None
    import subprocess  # macOS

    try:
        out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True,
                             timeout=2).stdout.strip()
        parent, name = out.split(None, 1)
        return int(parent), name
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _windows_processes() -> dict[int, tuple[int, str]]:
    """Every process's (parent id, program name), from one Windows snapshot."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):  # PROCESSENTRY32W
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
    kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == wintypes.HANDLE(-1).value:
        return {}
    table = {}
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(Entry)
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            table[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return table


# --- The outbox: what's waiting to be sent ---

def queue(root: Path, kind: str, client_id: uuid.UUID, body: dict | None) -> str:
    """One file per item, so two hooks running at once (parallel edits) never overwrite each other.
    Returns the file's name, so the hook can pick out the server's reply to it."""
    # Sorts oldest first. Windows' clock can give two items the same time, so each new one
    # is numbered after the newest already waiting (a prompt must go before its edits).
    newest = max((int(f.name.split("-")[1]) for f in (root / STATE_DIR).glob("outbox-*.json")
                  if f.name.split("-")[1].isdigit()), default=0)
    name = f"outbox-{max(time.time_ns(), newest + 1):020d}-{os.urandom(3).hex()}.json"
    _save(root, name, {"kind": kind, "client_id": str(client_id), "body": body, "queued": time.time()})
    return name


class Offline(Exception):
    """Can't reach the server, or it's having trouble: keep the item and try next time."""


class Stop(Exception):
    """The server won't take anything right now (too many tries, or no access): keep it all."""


def send_outbox(root: Path, send: Callable | None = None, home: Path | None = None,
                replies: dict | None = None) -> int:
    """Send waiting items, oldest first, until done, offline, or out of time. How many were sent.

    `replies`: outbox file names whose server reply is wanted; each is filled in when sent."""
    items = sorted((root / STATE_DIR).glob("outbox-*.json"))
    if not items:
        return 0
    if send is None:
        link = read_link(root, home)
        if link is None:
            log(root, "Can't send prompts: this computer has no key for the project. Run `relay join` again.")
            return 0
        send = Sender(*link)
    began, sent = time.monotonic(), 0
    for file in items:
        if time.monotonic() - began > SEND_BUDGET:
            break
        try:
            item = json.loads(file.read_text(encoding="utf-8"))
            kind, client_id = item["kind"], uuid.UUID(item["client_id"])
        except FileNotFoundError:
            continue  # another hook sent it a moment ago
        except (OSError, ValueError, KeyError, TypeError):
            file.unlink(missing_ok=True)
            continue
        if time.time() - item.get("queued", 0) > OUTBOX_MAX_AGE:
            file.unlink(missing_ok=True)
            continue
        path = {"prompt": "/prompts", "edited": f"/prompts/{client_id}/edited",
                "finished": f"/prompts/{client_id}/finished"}.get(kind)
        try:
            if path is None:
                raise Refused(f"unknown outbox item {kind!r}")
            reply = send(path, item.get("body"))
            if replies is not None and file.name in replies:
                replies[file.name] = reply
        except Offline:
            break  # keep it, and everything after it, for next time
        except Stop as e:
            log(root, f"Can't send prompts: {e}")
            break
        except Refused as e:
            log(root, f"Dropped a {kind} the server refused: {e}")  # it never will accept it
        file.unlink(missing_ok=True)
        sent += 1
    return sent


class Refused(Exception):
    """The server said no to this item, for good."""


class Sender:
    """POSTs to the project's prompt routes with the standard library (see the module docstring)."""

    def __init__(self, server_url: str, token: str, project_id: str, timeout: float = REQUEST_TIMEOUT):
        self.base = f"{server_url}/projects/{project_id}"
        self.token = token
        self.timeout = timeout
        # Redirects aren't followed: a redirect could send the token somewhere else.
        from urllib import request

        class NoRedirects(request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None  # urllib then raises HTTPError with the 3xx code

        self.opener = request.build_opener(NoRedirects)

    def __call__(self, path: str, body: dict | None) -> dict | None:
        """The server's JSON reply (None if it isn't JSON)."""
        return self._ask("POST", path, body)

    def get(self, path: str) -> dict | None:
        return self._ask("GET", path, None)

    def _ask(self, method: str, path: str, body: dict | None) -> dict | None:
        from urllib import error, request

        data = json.dumps(body).encode("utf-8") if body is not None else (b"" if method == "POST" else None)
        headers = {"Authorization": f"Bearer {self.token}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            with self.opener.open(request.Request(self.base + path, data=data, headers=headers, method=method),
                                  timeout=self.timeout) as answer:
                raw = answer.read(REPLY_MAX)
        except error.HTTPError as e:
            reason = _reason(e)
            if e.code >= 500:
                raise Offline() from None
            if e.code in (401, 403, 429):
                raise Stop(f"{reason} ({e.code})") from None
            raise Refused(f"{reason} ({e.code})") from None
        except (error.URLError, OSError, TimeoutError) as e:  # can't connect, timed out, dropped
            raise Offline() from e
        try:
            reply = json.loads(raw)
        except ValueError:
            return None  # saved all the same; there's just nothing to pass on
        return reply if isinstance(reply, dict) else None


def _reason(e) -> str:
    try:
        detail = json.loads(e.read()).get("detail")
    except (ValueError, AttributeError, OSError):
        detail = None
    return detail if isinstance(detail, str) else "The server refused it."


def read_link(root: Path, home: Path | None = None) -> tuple[str, str, str] | None:
    """(server URL, token, project id) for this folder, like daemon.read_link without its slow imports."""
    from relay_cli import config

    settings = config.load(root, SETTINGS_FILE, {})
    project_id = settings.get("project_id")
    if not project_id:
        return None
    if home is None:
        home = Path(os.environ["RELAY_HOME"]) if os.environ.get("RELAY_HOME") else Path.home()
    found = config.load_token(project_id, home=home)
    if found is None:
        return None
    return found[0], found[1], project_id


# --- Small helpers ---

LOCK_WAIT = 2.0  # seconds to wait for another hook's lock before going ahead anyway
LOCK_STALE = 10.0  # seconds: a lock this old was left by a hook that was killed


@contextmanager
def locked(root: Path, name: str):
    """Only one hook at a time inside, for the state file `name`.

    The lock is a file made with O_EXCL: creating it fails if it already exists, on every
    system, so only one hook can hold it. A hook never waits long: the agent is waiting too.
    """
    path = _state(root, name + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline, held = time.monotonic() + LOCK_WAIT, False
    while not held:
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            held = True
        except (FileExistsError, PermissionError):  # Windows: PermissionError while it's being deleted
            try:
                if time.time() - path.stat().st_mtime > LOCK_STALE:
                    path.unlink(missing_ok=True)
                    continue
            except OSError:
                continue  # it was just released: try again at once
            if time.monotonic() > deadline:
                log(root, f"Went ahead without the lock on {name}: another hook held it too long")
                break
            time.sleep(0.01)
    try:
        yield
    finally:
        if held:
            path.unlink(missing_ok=True)


def save_payload(root: Path, agent: Agent, event: str, data: dict) -> None:
    """Keep what the agent sent, to check the unconfirmed field names against a real agent.

    Off unless .relay/save-payloads exists. Kept in .relay/payloads/ (newest PAYLOADS_KEPT).
    Prompts are saved as sent, secrets and all: turn it on only to test, and delete the folder after."""
    if not _state(root, "save-payloads").exists():
        return
    try:
        folder = _state(root, "payloads")
        folder.mkdir(exist_ok=True)
        key = next(k for k, a in AGENTS.items() if a is agent)
        name = f"{time.time_ns():020d}-{key}-{event}.json"
        try:  # which program ran the hook: how to tell agents apart that share files (Cursor, Grok Build)
            program = (agent_process_info() or (0, ""))[1]
        except Exception:  # noqa: BLE001
            program = ""
        saved = {**data, "_relay_program": program}
        (folder / name).write_text(json.dumps(saved, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        for old in sorted(folder.glob("*.json"))[:-PAYLOADS_KEPT]:
            old.unlink(missing_ok=True)
    except OSError as e:
        log(root, f"Couldn't save a payload: {e}")


def log(root: Path, text: str) -> None:
    """A line in .relay/hook.log: hooks can't print errors (the agent would read them)."""
    try:
        path = _state(root, LOG_FILE)
        if path.exists() and path.stat().st_size > LOG_MAX:
            path.replace(path.with_name(LOG_FILE + ".old"))
        with path.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')} {text}\n")
    except OSError:
        pass


def _turn_file(conversation: str) -> str:
    return "turn-" + (re.sub(r"[^A-Za-z0-9_-]", "_", conversation)[:80] or "default") + ".json"


def _session_file(pid: int) -> str:
    return f"mcp-{pid}.json"


def _tidy_turns(root: Path) -> None:
    for file in (root / STATE_DIR).glob("turn-*.json"):
        try:
            if time.time() - file.stat().st_mtime > TURN_MAX_AGE:
                file.unlink(missing_ok=True)
        except OSError:
            continue


def _state(root: Path, name: str) -> Path:
    return root / STATE_DIR / name


def _load(root: Path, name: str) -> dict | None:
    try:
        data = json.loads(_state(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _save(root: Path, name: str, data: dict) -> None:
    from relay_cli.files import write_atomic

    write_atomic(root, _state(root, name), (json.dumps(data, sort_keys=True) + "\n").encode("utf-8"))


def _text(value) -> str:
    return value if isinstance(value, str) else ""
