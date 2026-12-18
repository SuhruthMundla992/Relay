"""Connect a coding agent to a Relay project: write its MCP settings file in the project folder.

Each agent reads project MCP servers from its own file. We add one server, "relay", that
runs `relay mcp --agent <name>`, and keep every other server already in the file.

These files are inside the project folder, so Relay syncs them: one person connecting
Claude Code connects it for every teammate who uses Claude Code. That's why the folder is
never written as a full path (each teammate's folder is somewhere else): agents that start
servers in the project folder get ".", and Cursor gets its own ${workspaceFolder}.

Hooks (`relay hooks install`, plan/shared_context.md "Prompts") will be added here too,
so "connect" sets up everything an agent needs in one step.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path

SERVER_NAME = "relay"
COMMAND = "relay"


class CantConnect(Exception):
    """The settings file exists but can't be read, so we won't overwrite it. The message says what to add."""


@dataclass(frozen=True)
class AgentSetup:
    key: str  # what the page sends: "claude-code"
    name: str  # what teammates see on the board: "Claude Code"
    file: str  # the settings file, from the project folder, with "/"
    folder: str  # how the server finds the project folder
    note: str = ""  # anything the person must do once, shown after connecting


AGENTS = {a.key: a for a in [
    AgentSetup("claude-code", "Claude Code", ".mcp.json", ".",
               "Claude Code asks you once to allow the project's \"relay\" server."),
    AgentSetup("cursor", "Cursor", ".cursor/mcp.json", "${workspaceFolder}",
               "Turn on \"relay\" in Cursor's MCP settings if it's off."),
    AgentSetup("codex", "Codex", ".codex/config.toml", ".",
               "Codex only reads a project's settings once you trust the project in Codex."),
    AgentSetup("antigravity", "Antigravity", ".agents/mcp_config.json", "."),
]}


def entry(agent: AgentSetup) -> dict:
    """The server entry, the same in every JSON file."""
    return {"command": COMMAND, "args": ["mcp", "--folder", agent.folder, "--agent", agent.name]}


def connect(folder: Path, key: str) -> AgentSetup:
    """Add the relay server to that agent's settings file in `folder`. Safe to run again."""
    agent = AGENTS.get(key)
    if agent is None:
        raise CantConnect(f"Relay can't connect \"{key}\" yet.")
    path = folder / agent.file
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".toml":
        _connect_toml(path, agent)
    else:
        _connect_json(path, agent)
    return agent


def connected(folder: Path) -> dict[str, bool]:
    """Which agents already have the relay server in their settings file here."""
    found = {}
    for key, agent in AGENTS.items():
        path = folder / agent.file
        try:
            if path.suffix == ".toml":
                found[key] = SERVER_NAME in tomllib.loads(path.read_text("utf-8")).get("mcp_servers", {})
            else:
                found[key] = SERVER_NAME in json.loads(path.read_text("utf-8")).get("mcpServers", {})
        except (OSError, ValueError, AttributeError):
            found[key] = False
    return found


def _connect_json(path: Path, agent: AgentSetup) -> None:
    settings = {}
    if path.exists():
        try:
            settings = json.loads(path.read_text("utf-8") or "{}")
        except ValueError:
            settings = None
        if not isinstance(settings, dict) or not isinstance(settings.get("mcpServers", {}), dict):
            raise CantConnect(f"{agent.file} isn't plain JSON Relay can read, so it wasn't changed. Add this to "
                              f"its \"mcpServers\": \"{SERVER_NAME}\": {json.dumps(entry(agent))}")
    settings.setdefault("mcpServers", {})[SERVER_NAME] = entry(agent)
    path.write_text(json.dumps(settings, indent=2) + "\n", "utf-8")


def _connect_toml(path: Path, agent: AgentSetup) -> None:
    text = path.read_text("utf-8") if path.exists() else ""
    try:
        servers = tomllib.loads(text).get("mcp_servers", {})
    except tomllib.TOMLDecodeError:
        raise CantConnect(f"{agent.file} has a mistake in it, so it wasn't changed. Fix it, then connect again.") \
            from None
    if SERVER_NAME in servers:
        return  # already there; Python has no TOML writer, so we don't rewrite someone's file
    args = ", ".join(json.dumps(a) for a in entry(agent)["args"])  # TOML strings are written like JSON's
    block = f'[mcp_servers.{SERVER_NAME}]\ncommand = "{COMMAND}"\nargs = [{args}]\n'
    path.write_text(text + ("\n" if text and not text.endswith("\n\n") else "") + block, "utf-8")
