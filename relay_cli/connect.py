"""Connect a coding agent to a Relay project: its MCP server and its hooks, in one step. See connect.md.

Each agent reads project MCP servers from its own file. We add one server, "relay" (in Cursor,
"relay-<folder>-<id>": see server_name), that runs `relay mcp --agent <name>`, and keep every other server already in the file. Then we
add Relay's hooks (`relay hook prompt / edit / stop --agent <key>`, and `wait` for Claude Code; see hooks.py) to
the agent's hook settings, keeping every other hook there.

Connecting is personal (decided Dec 18, 2026): these files sit in the project folder, but
Relay never syncs them (relay_core/ignore.py, PERSONAL_FILES), so connecting your agent
never connects a teammate's, and disconnecting never disconnects one. The folder is still
written as "." (Cursor: ${workspaceFolder}), never a full path, in case a team shares these
files some other way, like git.

A file Relay can't read (comments in JSON, a broken TOML file) is left alone, and the
message says what to add by hand.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

from relay_cli import hooks, waits

SERVER_NAME = "relay"
COMMAND = "relay"
HOOK_NAME = "relay"  # Antigravity and Gemini CLI name each hook
TIMEOUTS = {"prompt": 15, "edit": 10, "stop": 15, "tool": 10}  # seconds; the prompt hook waits for the briefing, stop asks what waits
WAIT_TIMEOUT = waits.MAX + 60  # seconds, for the hook that waits until a teammate's file is free


class CantConnect(Exception):
    """A settings file exists but can't be read, so we won't overwrite it. The message says what to add."""


@dataclass(frozen=True)
class AgentSetup:
    key: str  # what the page sends, and `relay hook --agent`: "claude-code"
    file: str  # the MCP settings file, from the project folder, with "/"
    folder: str  # how the server finds the project folder
    hooks_file: str  # where its hooks go (may be the same file)
    style: str  # how that file lists hooks: "claude", "antigravity", "copilot" or "cursor"
    events: dict  # relay's event: (the agent's event name, matcher or None)
    note: str = ""  # anything the person must do once, shown after connecting
    shares_mcp: bool = False  # its MCP file belongs to another agent too: don't replace an existing entry
    ms: bool = False  # hook timeouts in milliseconds (Gemini CLI)

    @property
    def name(self) -> str:
        """As teammates see it on the board: the same name the hooks report."""
        return hooks.AGENTS[self.key].name


AGENTS = {a.key: a for a in [
    AgentSetup("claude-code", ".mcp.json", ".", ".claude/settings.json", "claude",
               {"prompt": ("UserPromptSubmit", None),
                "edit": ("PostToolUse", "Edit|Write|MultiEdit|NotebookEdit|Bash"),
                "stop": ("Stop", None),
                "wait": ("PostToolUse", "mcp__relay__claim")},  # in the background: wakes it when a file is free
               "Claude Code asks you once to allow the project's \"relay\" server, and runs Relay's hooks only "
               "once you trust this folder."),
    # Also Grok Build's app window (its "Agents Window"), which is Cursor's and reads these files
    # (docs.grok.com/build/agents-window, Dec 22, 2026).
    AgentSetup("cursor", ".cursor/mcp.json", "${workspaceFolder}", ".cursor/hooks.json", "cursor",
               # postToolUse ("tool"): the one hook whose output reaches its agent, so teammates' news and
               # notes about edits wait for it (hooks.py: brief_later, notes_later).
               {"prompt": ("beforeSubmitPrompt", None), "edit": ("afterFileEdit", None), "stop": ("stop", None),
                "tool": ("postToolUse", None)},
               "Turn on Relay's server (\"relay-\" and this project's name) in its MCP settings (Customize) if it's off, and choose \"allow\" when it asks "
               "before Relay's tools, or its agent can't post or claim. It can't show teammates' news when you "
               "send a prompt, so Relay adds it after the agent's first step instead (usually reading a file)."),
    AgentSetup("codex", ".codex/config.toml", ".", ".codex/hooks.json", "claude",
               {"prompt": ("UserPromptSubmit", None), "edit": ("PostToolUse", "apply_patch|Edit|Write"),
                "stop": ("Stop", None)},
               "Codex only reads a project's settings once you trust the project, and asks you to review "
               "Relay's hooks before it runs them."),
    AgentSetup("antigravity", ".agents/mcp_config.json", ".", ".agents/hooks.json", "antigravity",
               {"prompt": ("PreInvocation", None), "edit": ("PostToolUse", "write_file|edit_file"),
                "stop": ("Stop", None)},
               "Antigravity runs a project's hooks only once you trust the folder. It asks before each Relay tool "
               "call; to stop that, add \"mcp(relay/*)\" to \"permissions\" > \"allow\" in "
               "~/.gemini/antigravity-cli/settings.json."),
    AgentSetup("gemini", ".gemini/settings.json", ".", ".gemini/settings.json", "claude",
               {"prompt": ("BeforeAgent", None), "edit": ("AfterTool", "write_file|replace"),
                "stop": ("AfterAgent", None)},
               "Gemini CLI asks before it runs the project's new hooks the first time.", ms=True),
    AgentSetup("copilot", ".mcp.json", ".", ".github/hooks/relay.json", "copilot",
               {"prompt": ("userPromptSubmitted", None), "edit": ("postToolUse", None), "stop": ("agentStop", None)},
               "Copilot loads hooks when it starts, so restart it. It can't add teammates' news when you send a "
               "prompt, so its agent asks for it (get_briefing).", shares_mcp=True),
    AgentSetup("grok", ".grok/config.toml", ".", ".grok/hooks/relay.json", "claude",
               # After every tool, not only edits: Grok drops what the prompt hook prints, so the
               # briefing waits for the turn's first tool call (hooks.handle, brief_later).
               {"prompt": ("UserPromptSubmit", None), "edit": ("PostToolUse", None), "stop": ("Stop", None)},
               "Grok Build runs a project's hooks and MCP servers only once you trust the folder "
               "(/hooks-trust). It can't show teammates' news when you send a prompt, so Relay adds it after "
               "the agent's first step instead (usually reading a file). If it asks before Relay's tools, choose "
               "\"always allow\", or its agent can't post or claim; to allow them in every folder, add "
               "\"MCPTool(relay__*)\" to \"allow\" under [permission] in ~/.grok/config.toml."),
]}

# The agents people are offered (decided Dec 21, 2026; Cursor added Dec 22). The others' code stays,
# and still works if named: `relay connect gemini`.
OFFERED = ("claude-code", "codex", "antigravity", "grok", "cursor")

# Agents connected together (decided Dec 22, 2026): Grok Build's app window is Cursor's and reads
# Cursor's files, while its terminal reads .grok/, so choosing Grok Build connects both.
TOGETHER = {"grok": ("cursor",)}


def with_partners(keys: list[str]) -> list[str]:
    """The chosen agents, each followed by the ones it's connected together with (TOGETHER), once each."""
    return list(dict.fromkeys(k for key in keys for k in (key, *TOGETHER.get(key, ()))))


@dataclass
class Change:
    file: str  # from the project folder, with "/"
    before: str | None  # None: a new file
    after: str | None  # None: the file is deleted (disconnecting left nothing in it)


def relay_program() -> str:
    """The full path of the `relay` in the install running now, for the agent's server entry.

    Agents start their MCP servers with no shell, using their own PATH: one opened before Relay was
    installed, or one that finds an older `relay` first (an old pip install whose code was gone, on
    the Dec 22 laptop), would start the wrong one or none. The full path avoids that. Hooks keep the
    plain name: they go through a shell, and each shell quotes a full Windows path differently.
    """
    name = "relay.exe" if sys.platform == "win32" else "relay"
    here = Path(sys.executable).parent
    for candidate in (here / name, here / "Scripts" / name, here / "bin" / name):
        if candidate.is_file():
            return str(candidate)
    return shutil.which(COMMAND) or COMMAND


def entry(agent: AgentSetup) -> dict:
    """The server entry, the same in every JSON file."""
    return {"command": relay_program(), "args": ["mcp", "--folder", agent.folder, "--agent", agent.name]}


def server_name(agent: AgentSetup, folder: Path) -> str:
    """The name of Relay's server in this agent's settings. Cursor (and Grok Build's app window, which is
    Cursor's) runs one server per name for all its windows: with two projects open, the second window
    used the first project's "relay" server, and its claims and tasks went to the wrong project (Dec 22).
    So there each project's server has its own name. Elsewhere it's "relay"."""
    if agent.style != "cursor":
        return SERVER_NAME
    from relay_cli import config

    project = str(config.load(folder, hooks.SETTINGS_FILE, {}).get("project_id") or "")
    if not project:
        return SERVER_NAME
    words = re.sub(r"[^a-z0-9]+", "-", folder.name.lower()).strip("-")[:24].strip("-")
    return f"{SERVER_NAME}-{words}-{project[:4]}" if words else f"{SERVER_NAME}-{project[:8]}"


def _ours_server(server) -> bool:
    """A server entry Relay wrote: `relay mcp ...`, by name or full path."""
    if not isinstance(server, dict):
        return False
    program = os.path.basename(str(server.get("command", ""))).lower()
    args = server.get("args")
    return program in (COMMAND, f"{COMMAND}.exe") and isinstance(args, list) and args[:1] == ["mcp"]


def hook_command(agent: AgentSetup, event: str) -> str:
    return f"{COMMAND} hook {event} --agent {agent.key}"


def _timeout(agent: AgentSetup, event: str) -> int:
    waiting = event == "wait" or (event == "stop" and hooks.AGENTS[agent.key].wakes == "stop")
    return WAIT_TIMEOUT if waiting else TIMEOUTS[event]


def can_wake(folder: Path, name: str) -> bool:
    """Do this agent's settings here have the hook that tells it a file is free? Not if it was
    connected by an older Relay: connecting it again adds that."""
    agent = next((a for a in AGENTS.values() if a.name == name), None)
    if agent is not None:  # Grok Build's app window runs Cursor's hooks: those can wake it too
        for other in AGENTS.values():
            if agent.key in hooks.AGENTS[other.key].run_by and _can_wake(folder, other):
                return True
    return _can_wake(folder, agent)


def _can_wake(folder: Path, agent: AgentSetup | None) -> bool:
    wakes = hooks.AGENTS[agent.key].wakes if agent else ""
    if not wakes:
        return False
    event = "wait" if wakes == "background" else "stop"
    try:
        groups = json.loads((folder / agent.hooks_file).read_text("utf-8"))["hooks"][agent.events[event][0]]
        if agent.style == "cursor":  # handlers listed straight under the event
            groups = [{"hooks": groups}]
        return any(f"hook {event} --agent {agent.key}" in h.get("command", "") and h.get("timeout", 0) >= waits.MAX
                   for g in groups for h in g["hooks"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def plan(folder: Path, key: str) -> list[Change]:
    """What connecting would change, without writing anything. Raises CantConnect."""
    agent = AGENTS.get(key)
    if agent is None:
        raise CantConnect(f"Relay can't connect \"{key}\" yet.")
    texts: dict[str, str | None] = {}

    def current(name: str) -> str | None:
        if name not in texts:
            path = folder / name
            texts[name] = path.read_text("utf-8") if path.exists() else None
        return texts[name]

    before = {}
    for name in dict.fromkeys([agent.file, agent.hooks_file]):
        before[name] = current(name)
    if agent.file.endswith(".toml"):
        texts[agent.file] = _mcp_toml(current(agent.file), agent)
    else:
        name = server_name(agent, folder)
        texts[agent.file] = _edit_json(current(agent.file), agent.file, lambda s: _add_server(s, agent, name),
                                       f"Add this to its \"mcpServers\": \"{name}\": {json.dumps(entry(agent))}")
    texts[agent.hooks_file] = _edit_json(current(agent.hooks_file), agent.hooks_file,
                                         lambda s: _add_hooks(s, agent),
                                         "Add Relay's hooks to it: " + json.dumps(_add_hooks({}, agent)))
    return [Change(name, before[name], texts[name]) for name in before if texts[name] != before[name]]


def connect(folder: Path, key: str) -> AgentSetup:
    """Add the relay server and Relay's hooks to that agent's settings in `folder`. Safe to run again."""
    for change in plan(folder, key):
        path = folder / change.file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(change.after, "utf-8")
    return AGENTS[key]


def plan_disconnect(folder: Path, key: str) -> list[Change]:
    """What disconnecting would change: Relay's server entry and this agent's Relay hooks come out,
    everything else stays. The server entry stays while another connected agent reads the same
    file (Claude Code and Copilot share .mcp.json). A file left with nothing in it is deleted.
    Raises CantConnect."""
    agent = AGENTS.get(key)
    if agent is None:
        raise CantConnect(f"Relay doesn't know \"{key}\".")
    texts: dict[str, str | None] = {}

    def current(name: str) -> str | None:
        if name not in texts:
            path = folder / name
            texts[name] = path.read_text("utf-8") if path.exists() else None
        return texts[name]

    before = {name: current(name) for name in dict.fromkeys([agent.hooks_file, agent.file])}
    if current(agent.hooks_file) is not None:
        texts[agent.hooks_file] = _edit_json(current(agent.hooks_file), agent.hooks_file,
                                             lambda s: _remove_hooks(s, agent),
                                             f"Remove the hooks that run `{COMMAND} hook ... --agent {key}` from it.")
    still_used = any(other.key != key and other.file == agent.file and hook_command(other, "prompt") in
                     (current(other.hooks_file) or "") for other in AGENTS.values())
    if current(agent.file) is not None and not still_used:
        if agent.file.endswith(".toml"):
            texts[agent.file] = _remove_toml(current(agent.file), agent)
        else:
            texts[agent.file] = _edit_json(current(agent.file), agent.file, _remove_server,
                                           f"Remove the \"{SERVER_NAME}\" entry from its \"mcpServers\".")
    changes = []
    for name, was in before.items():
        after = current(name)
        if after is not None and was is not None and _same_settings(after, was, name):
            continue  # nothing of Relay's was in it: don't even re-format someone's file
        if after is not None and was is not None and _nothing_left(after, name):
            after = None
        if after != was:
            changes.append(Change(name, was, after))
    return changes


def disconnect(folder: Path, key: str) -> AgentSetup:
    """Take the relay server and Relay's hooks out of that agent's settings in `folder`. Safe to run again."""
    for change in plan_disconnect(folder, key):
        path = folder / change.file
        if change.after is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(change.after, "utf-8")
    return AGENTS[key]


def connected(folder: Path) -> dict[str, bool]:
    """Which agents already have the relay server and Relay's hooks in their settings here."""
    found = {}
    for key, agent in AGENTS.items():
        try:
            text = (folder / agent.file).read_text("utf-8")
            if agent.file.endswith(".toml"):
                server = SERVER_NAME in tomllib.loads(text).get("mcp_servers", {})
            else:
                servers = json.loads(text).get("mcpServers", {})
                server = SERVER_NAME in servers or any(_ours_server(v) for v in servers.values())
            hooked = hook_command(agent, "prompt") in (folder / agent.hooks_file).read_text("utf-8")
            found[key] = server and hooked
        except (OSError, ValueError, AttributeError):
            found[key] = False
    return found


# --- Editing the files ---

def _edit_json(text: str | None, name: str, change, how: str) -> str:
    """The file with `change` applied to its settings; keeps everything else in it."""
    settings = {}
    if text is not None:
        try:
            settings = json.loads(text or "{}")
        except ValueError:
            settings = None
        if not isinstance(settings, dict):
            raise CantConnect(f"{name} isn't plain JSON Relay can read, so it wasn't changed. {how}")
    try:
        change(settings)
    except _Unexpected:
        raise CantConnect(f"{name} isn't laid out the way Relay expects, so it wasn't changed. {how}") from None
    return json.dumps(settings, indent=2) + "\n"


class _Unexpected(Exception):
    """A part of the settings isn't the kind of value the agent's docs describe."""


def _part(settings: dict, key: str, kind: type):
    value = settings.setdefault(key, kind())
    if not isinstance(value, kind):
        raise _Unexpected(key)
    return value


def _add_server(settings: dict, agent: AgentSetup, name: str = SERVER_NAME) -> None:
    servers = _part(settings, "mcpServers", dict)
    if agent.shares_mcp and name in servers:
        return  # another agent's entry: relay mcp tells the agents apart by which program started it
    for old in [k for k, v in servers.items() if k != name and _ours_server(v)]:
        del servers[old]  # Relay's entry under another name (Cursor's was "relay" before Dec 22): one per file
    servers[name] = entry(agent)


def _ours(handler) -> bool:
    return isinstance(handler, dict) and any(str(handler.get(k, "")).startswith(f"{COMMAND} hook ")
                                             for k in ("command", "bash", "powershell"))


def _add_hooks(settings: dict, agent: AgentSetup) -> dict:
    """Relay's hooks, replacing any earlier Relay hooks and keeping everyone else's."""
    if agent.style == "antigravity":  # {"relay": {"PreInvocation": [handler], "PostToolUse": [{matcher, hooks}]}}
        ours = {}
        for event, (name, matcher) in agent.events.items():
            handler = {"type": "command", "command": hook_command(agent, event), "timeout": _timeout(agent, event)}
            ours[name] = [{"matcher": matcher, "hooks": [handler]} if matcher else handler]
        settings[HOOK_NAME] = ours
        return settings
    if agent.style in ("copilot", "cursor"):
        settings.setdefault("version", 1)
    events = _part(settings, "hooks", dict)
    for name in dict.fromkeys(name for name, _ in agent.events.values()):  # once each: two of ours can share one
        listed = _part(events, name, list)
        if agent.style in ("copilot", "cursor"):
            listed[:] = [h for h in listed if not _ours(h)]
            continue
        kept = []  # Claude Code's form, also used by Codex and Gemini CLI: groups of handlers
        for group in listed:
            if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                group = {**group, "hooks": [h for h in group["hooks"] if not _ours(h)]}
                if not group["hooks"]:
                    continue  # it held only Relay's hook
            kept.append(group)
        listed[:] = kept
    for event, (name, matcher) in agent.events.items():
        command = hook_command(agent, event)
        listed = events[name]
        if agent.style == "copilot":
            listed.append({"type": "command", "command": command, "timeoutSec": _timeout(agent, event)})
        elif agent.style == "cursor":
            listed.append({"command": command, "timeout": _timeout(agent, event)})  # seconds
        else:
            handler = {"type": "command", "command": command,
                       "timeout": _timeout(agent, event) * (1000 if agent.ms else 1)}
            if event == "wait":
                handler["asyncRewake"] = True
            if agent.ms:
                handler = {"name": HOOK_NAME, **handler}
            listed.append({"matcher": matcher, "hooks": [handler]} if matcher else {"hooks": [handler]})
    return settings


def _mine(handler, agent: AgentSetup) -> bool:
    """One of this agent's Relay hooks (not another agent's)."""
    ours = {hook_command(agent, event) for event in agent.events}
    return isinstance(handler, dict) and any(str(handler.get(k, "")).strip() in ours
                                             for k in ("command", "bash", "powershell"))


def _remove_hooks(settings: dict, agent: AgentSetup) -> None:
    """Take out this agent's Relay hooks; keep every other hook, and drop lists left empty."""
    if agent.style == "antigravity":
        settings.pop(HOOK_NAME, None)
        return
    events = settings.get("hooks")
    if not isinstance(events, dict):
        return
    for name in list(events):
        listed = events[name]
        if not isinstance(listed, list):
            continue
        kept = []
        for item in listed:
            if _mine(item, agent):
                continue  # Copilot and Cursor: handlers straight in the list
            if isinstance(item, dict) and isinstance(item.get("hooks"), list):  # Claude Code's groups
                rest = [h for h in item["hooks"] if not _mine(h, agent)]
                if not rest:
                    continue
                item = {**item, "hooks": rest}
            kept.append(item)
        if kept:
            events[name] = kept
        else:
            del events[name]
    if not events:
        del settings["hooks"]


def _remove_server(settings: dict) -> None:
    servers = settings.get("mcpServers")
    if isinstance(servers, dict):
        servers.pop(SERVER_NAME, None)
        for name in [k for k, v in servers.items() if _ours_server(v)]:
            del servers[name]  # under a project's own name (Cursor)
        if not servers:
            del settings["mcpServers"]


def _remove_toml(text: str, agent: AgentSetup) -> str:
    """The file without its [mcp_servers.relay] table (and any [mcp_servers.relay.*] under it)."""
    lines = text.splitlines(keepends=True)
    head = f"[mcp_servers.{SERVER_NAME}]"
    kept, skipping = [], False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            skipping = stripped == head or stripped.startswith(f"[mcp_servers.{SERVER_NAME}.")
        if not skipping:
            kept.append(line)
    result = "".join(kept).rstrip("\n") + ("\n" if kept else "")
    try:
        still = SERVER_NAME in tomllib.loads(result).get("mcp_servers", {})
    except tomllib.TOMLDecodeError:
        still = True
    if still:
        raise CantConnect(f"Relay couldn't take its server out of {agent.file}, so it wasn't changed. Remove the "
                          f"\"{SERVER_NAME}\" server from it by hand.")
    return result


def _same_settings(a: str, b: str, name: str) -> bool:
    if name.endswith(".toml"):
        return a == b
    try:
        return json.loads(a) == json.loads(b)
    except ValueError:
        return False


def _nothing_left(text: str, name: str) -> bool:
    """A settings file with nothing in it but empty lists, empty tables and a version number."""
    if name.endswith(".toml"):
        return not text.strip()

    def bare(value) -> bool:
        if isinstance(value, dict):
            return all(bare(v) for k, v in value.items() if k != "version")
        return isinstance(value, list) and not value

    try:
        return bare(json.loads(text))
    except ValueError:
        return False


def _mcp_toml(text: str | None, agent: AgentSetup) -> str:
    text = text or ""
    try:
        servers = tomllib.loads(text).get("mcp_servers", {})
    except tomllib.TOMLDecodeError:
        raise CantConnect(f"{agent.file} has a mistake in it, so it wasn't changed. Fix it, then connect again.") \
            from None
    wanted = entry(agent)
    if SERVER_NAME in servers:
        found = servers[SERVER_NAME]
        if not _ours_server(found) or found.get("command") == wanted["command"]:
            return text  # someone else's, or already right; Python has no TOML writer, so we don't rewrite it
        text = _remove_toml(text, agent)  # ours, starting another relay: written again below
    args = ", ".join(json.dumps(a) for a in wanted["args"])  # TOML strings are written like JSON's
    # Codex gives MCP servers only a few environment variables; RELAY_HOME (one computer acting as
    # several people, for testing) has to be passed on by name. Unset, it changes nothing.
    block = f'[mcp_servers.{SERVER_NAME}]\ncommand = {json.dumps(wanted["command"])}\nargs = [{args}]\n'
    if agent.key == "codex":
        block += 'env_vars = ["RELAY_HOME"]\n'
    return text + ("\n" if text and not text.endswith("\n\n") else "") + block
