"""The relay terminal commands. See plan/relay_cli/main.md.

Short on purpose: each command reads what it needs, calls one part of Relay,
and prints the result in plain words.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from uuid import UUID

import typer

from relay_cli import config, popup
from relay_cli.api_client import ApiClient, NotAllowed, NotLoggedIn, Refused, TooManyTries
from relay_cli.daemon import NotLinked, link_folder, read_link, run_folder
from relay_cli.sync_engine import HELD_FILE, UNSENT_FILE, Offline
from relay_core.schemas import ProjectSettings, ResolveConflict

DEFAULT_SERVER = "http://127.0.0.1:8000"

app = typer.Typer(help="Relay: keep a project folder in sync with your team.", no_args_is_help=True,
                  add_completion=False)

FOLDER = typer.Option(Path("."), "--folder", "-f", help="The project folder (default: here).")
SERVER = typer.Option(DEFAULT_SERVER, "--server", "-s", envvar="RELAY_SERVER", help="The Relay server's address.")
NAME = typer.Option(..., "--name", "-n", help="Your name, as teammates will see it.")


@app.command()
def create(project: str = typer.Argument(..., help="The project's name."), name: str = NAME,
           folder: Path = FOLDER, server: str = SERVER) -> None:
    """Make a new project and link this folder to it."""
    joined = _call(_create(server, project, name))
    link_folder(folder, joined.project_id, server, joined.device_token)
    typer.echo(f"Made '{project}'. Teammates join with:  relay join {joined.code} --name THEIR_NAME")
    typer.echo("Start syncing with:  relay up")


@app.command()
def join(code: str = typer.Argument(..., help="The join code a teammate gave you."), name: str = NAME,
         folder: Path = FOLDER, server: str = SERVER) -> None:
    """Join a project with its code and link this folder to it."""
    joined = _call(_join(server, code, name))
    link_folder(folder, joined.project_id, server, joined.device_token)
    typer.echo("Joined. Start syncing with:  relay up")


@app.command()
def up(folder: Path = FOLDER) -> None:
    """Sync this folder until you press Ctrl+C."""
    _linked(folder)
    if config.running_daemon(folder):
        _fail("Relay is already running for this folder.")
    typer.echo("Syncing. Press Ctrl+C to stop.")
    try:
        asyncio.run(run_folder(folder, notify=_note, alert=lambda title, text: popup.show(title, text)))
    except KeyboardInterrupt:
        typer.echo("Stopped.")
    except (NotLoggedIn, NotAllowed) as e:
        _fail(str(e))


@app.command()
def status(folder: Path = FOLDER) -> None:
    """Show the project, whether Relay is running, and files waiting to sync."""
    link = _linked(folder)
    typer.echo(f"Project:  {link.project_id}")
    typer.echo(f"Server:   {link.server_url}")
    typer.echo(f"Relay:    {'running' if config.running_daemon(folder) else 'not running (start it with: relay up)'}")
    held = config.load(folder, HELD_FILE, {})
    unsent = config.load(folder, UNSENT_FILE, {})
    for path in sorted(held):
        typer.echo(f"Paused:   {path}  (decide with: relay resolve {path} mine|theirs)")
    for path in sorted(unsent):
        typer.echo(f"Unsent:   {path}  (it will be sent when the server can be reached)")
    if not held and not unsent:
        typer.echo("Nothing waiting.")


@app.command()
def resolve(path: str = typer.Argument(..., help="The paused file, as `relay status` shows it."),
            choice: str = typer.Argument(..., help="mine (your version) or theirs (the version teammates have)."),
            folder: Path = FOLDER) -> None:
    """Decide a conflict in one of your paused files."""
    if choice not in ("mine", "theirs"):
        _fail("Choose `mine` or `theirs`.")
    link = _linked(folder)
    held = config.load(folder, HELD_FILE, {}).get(path)
    if held is None:
        _fail(f"{path} isn't paused. `relay status` lists paused files.")
    if held.get("conflict_id") is None:
        _fail(f"{path} is waiting on someone else's conflict, so there's nothing for you to decide.")
    decided = _call(_resolve(link, UUID(held["conflict_id"]), choice))
    typer.echo(f"Decided: {decided.choice} for {path}. "
               f"{'Your running Relay applies it now.' if config.running_daemon(folder) else 'Run `relay up` to apply it.'}")


@app.command()
def settings(decisions: str = typer.Option(None, "--decisions",
                                           help="Who settles decisions: free (agents), mixed (a person OKs big ones) "
                                                "or strict (a person OKs all)."),
             history_days: int = typer.Option(None, "--history-days", min=1, max=3650,
                                              help="How many days of history agents see by default."),
             folder: Path = FOLDER) -> None:
    """Show or change how this project's agents share notes."""
    if decisions is not None and decisions not in ("free", "mixed", "strict"):
        _fail("Choose --decisions free, mixed or strict.")
    link = _linked(folder)
    now = _call(_settings(link, decisions, history_days))
    explained = {"free": "agents settle every decision",
                 "mixed": "agents settle small decisions; a person OKs big ones",
                 "strict": "a person OKs every decision"}
    typer.echo(f"Decisions:  {now.decision_mode} ({explained[now.decision_mode]})")
    typer.echo(f"History:    agents see the last {now.history_days} days by default")


@app.command()
def connect(agents: list[str] = typer.Argument(..., help="claude-code, codex, cursor, antigravity, gemini or copilot."),
            folder: Path = FOLDER,
            yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask; just make the changes.")) -> None:
    """Connect a coding agent: add Relay's MCP server and its hooks to the agent's settings here."""
    import difflib

    from relay_cli import connect as connecting

    _linked(folder)
    changes = []
    for key in agents:
        try:
            changes += [(key, c) for c in connecting.plan(folder, key)]
        except connecting.CantConnect as e:
            _fail(str(e))
    if not changes:
        typer.echo("Already connected. Nothing to change.")
    else:
        for key, change in changes:
            typer.echo(f"\n{change.file} ({'new' if change.before is None else 'changed'}):")
            lines = difflib.unified_diff((change.before or "").splitlines(), change.after.splitlines(), lineterm="",
                                         n=2)
            for line in list(lines)[2:]:  # skip the ---/+++ header
                typer.echo("  " + line)
        typer.echo("\nThese files are in the project folder, so they sync to your teammates too.")
        if not yes and not typer.confirm("Make these changes?"):
            _fail("Nothing was changed.")
        for key in dict.fromkeys(agents):
            try:
                connecting.connect(folder, key)
            except connecting.CantConnect as e:
                _fail(str(e))
    for key in dict.fromkeys(agents):
        agent = connecting.AGENTS[key]
        typer.echo(f"{agent.name}: connected. {agent.note}".rstrip())


@app.command()
def prompts(turn: str = typer.Argument(None, help="on or off. Leave it out to see which it is."),
            folder: Path = FOLDER) -> None:
    """Share your prompts' text with your team in this project, or not."""
    if turn not in (None, "on", "off"):
        _fail("Choose `relay prompts on` or `relay prompts off`.")
    link = _linked(folder)
    now = _call(_prompt_sharing(link, None if turn is None else turn == "on"))
    if now.share:
        typer.echo("Prompts: shared. Teammates' agents see what you ask your agent in this project.")
    else:
        typer.echo("Prompts: not shared. Teammates' agents see your task and the files you change, not what you ask.")


@app.command()
def mcp(folder: Path = FOLDER,
        agent: str = typer.Option("Claude Code", "--agent", help="Which agent this is, as teammates see it.")) -> None:
    """Relay's tools for a coding agent (MCP over stdin/stdout). The agent starts this, not you."""
    from relay_cli import hooks, mcp_server  # here, not at the top: only this command needs the MCP library

    _linked(folder)  # a plain message on stderr if the folder isn't a Relay project
    # Agents share settings files (VS Code reads Claude Code's .mcp.json), so --agent may name
    # another agent: the program that really started us wins when we can tell.
    agent = hooks.agent_name(agent)
    try:
        mcp_server.run(folder, agent)
    except KeyboardInterrupt:
        pass
    except BaseException as e:  # the MCP library wraps errors in groups: find ours
        reason = _cant_start(e, mcp_server.CantStart)
        if reason is None:
            raise
        _fail(reason)


@app.command(context_settings={"ignore_unknown_options": True, "allow_extra_args": True})
def hook(event: str = typer.Argument("", help="prompt, edit or stop."),
         agent: str = typer.Option("claude-code", "--agent",
                                   help="Which agent runs this hook: claude-code, codex, gemini, antigravity, "
                                        "copilot or cursor.")) -> None:
    """Records each prompt, file edit and turn end for the team. The agent runs this, not you."""
    from relay_cli import hooks  # here, not at the top: the agent waits for this, so load little

    printed = hooks.main(event, agent)  # never raises: a hook must never fail the agent
    if printed:
        typer.echo(printed)


@app.command("app")
def open_app(no_browser: bool = typer.Option(False, "--no-browser", help="Print the link instead of opening it.")) -> None:
    """Open Relay in your browser: make, join and sync projects without the terminal."""
    from relay_cli import local_app  # here, not at the top: local_app imports this file

    local_app.run(open_browser=not no_browser)


# --- Helpers ---

async def _create(server, project, name):
    async with ApiClient(server) as api:
        return await api.create_project(project, name)


async def _join(server, code, name):
    async with ApiClient(server) as api:
        return await api.join(code, name)


async def _resolve(link, conflict_id, choice):
    async with ApiClient(link.server_url, link.token, link.project_id) as api:
        return await api.resolve(conflict_id, ResolveConflict(choice=choice))


async def _settings(link, decisions, history_days):
    async with ApiClient(link.server_url, link.token, link.project_id) as api:
        if decisions is None and history_days is None:
            return await api.settings()
        return await api.change_settings(ProjectSettings(decision_mode=decisions, history_days=history_days))


async def _prompt_sharing(link, share):
    async with ApiClient(link.server_url, link.token, link.project_id) as api:
        return await api.prompt_sharing() if share is None else await api.change_prompt_sharing(share)


def _call(work):
    """Run one request and turn failures into plain sentences."""
    try:
        return asyncio.run(work)
    except Offline:
        _fail("Can't reach the Relay server. Check that it's running and the address is right.")
    except TooManyTries as e:
        _fail(f"{e} (wait {e.wait} seconds)")
    except Refused as e:
        _fail(str(e))
    except (config.InsecureServer, config.DifferentServer) as e:
        _fail(str(e))


def _linked(folder: Path):
    try:
        return read_link(folder)
    except NotLinked as e:
        _fail(str(e))
    except config.InsecureServer as e:
        _fail(str(e))


def _cant_start(error: BaseException, kind: type) -> str | None:
    """The message of a `kind` error, even inside exception groups, or None."""
    if isinstance(error, kind):
        return str(error)
    for inner in getattr(error, "exceptions", ()):
        found = _cant_start(inner, kind)
        if found is not None:
            return found
    return None


def _note(text: str) -> None:
    typer.echo(f"[{time.strftime('%H:%M:%S')}] {text}")


def _fail(text: str):
    typer.echo(text, err=True)
    raise typer.Exit(1)


if __name__ == "__main__":
    app()
