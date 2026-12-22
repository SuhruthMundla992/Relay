"""The relay terminal commands. See planning/plan/relay_cli/main.md.

Short on purpose: each command reads what it needs, calls one part of Relay,
and prints the result in plain words.
"""

from __future__ import annotations

import asyncio
import subprocess
import time
from pathlib import Path
from uuid import UUID

import typer

from relay_cli import account, config, history, popup
from relay_cli.api_client import ApiClient, NotAllowed, NotLoggedIn, Refused, TooManyTries
from relay_cli.daemon import NotLinked, link_folder, read_link, relay_home, run_folder
from relay_cli.sync_engine import HELD_FILE, UNSENT_FILE, Offline
from relay_core.schemas import ProjectSettings, ResolveConflict, RestoreAnswer, RestoreRequest, RestoreScope

DEFAULT_SERVER = config.LOCAL_SERVER  # used when nothing chose another server
JOIN_CHECK_EVERY = 4.0  # seconds between asking whether the owner has let you in


class Problem(Exception):
    """Something the person can fix. The message says what, in plain words."""

app = typer.Typer(help="Relay: keep a project folder in sync with your team.", no_args_is_help=True,
                  add_completion=False)

FOLDER = typer.Option(Path("."), "--folder", "-f", help="The project folder (default: here).")
SERVER = typer.Option(None, "--server", "-s", envvar="RELAY_SERVER", show_default=False,
                      callback=lambda url: url or config.default_server(relay_home()),
                      help="The Relay server's address (default: the one `relay use-server` chose).")
NAME = typer.Option(..., "--name", "-n", help="Your name, as teammates will see it.")

# A moment in the project's history: give one.
VERSION = typer.Option(None, "--version", min=0, help="As of this project version.")
TIME = typer.Option(None, "--time", help='As of this date and time, like "2026-12-17 15:00" (your time zone).')
BEFORE_PROMPT = typer.Option(None, "--before-prompt", min=1, help="Just before this prompt (its number).")
BEFORE_TASK = typer.Option(None, "--before-task", min=1, help="Just before this task was posted (its number).")
DELETE_NEW = typer.Option(False, "--delete-new", help="Also delete files made since then (they're kept otherwise).")
REASON = typer.Option("", "--reason", "-r", help="Why, for the people who approve.")
YES = typer.Option(False, "--yes", "-y", help="Don't ask; send the request after showing the preview.")

restore_app = typer.Typer(help="Put old content back for everyone, after the team approves. Starts with a preview.",
                          no_args_is_help=True)
app.add_typer(restore_app, name="restore")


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
    """Ask to join a project with its code. Once the owner lets you in, this folder is linked to it."""
    try:
        joined = _call(_join(server, code, name))
    except KeyboardInterrupt:
        _fail("Stopped waiting. Your request stays open: run the same command again to keep waiting.")
    link_folder(folder, joined.project_id, server, joined.device_token)
    typer.echo("Joined. Start syncing with:  relay up")


@app.command()
def login(server: str = SERVER) -> None:
    """Sign in with Google. Projects you make belong to your account, and joining asks their owner."""
    who = _call(account.sign_in(server, say=typer.echo))
    typer.echo(f"Signed in as {who.name} ({who.email}).")


@app.command()
def logout(server: str = SERVER) -> None:
    """Sign out on this computer. Linked folders keep syncing: each has its own key."""
    if account.signed_in(server) is None:
        typer.echo("You're not signed in.")
        return
    try:
        _call(_as_account(server, lambda api: api.sign_out()))
    except typer.Exit:
        pass  # signed out here either way
    account.forget_account()
    typer.echo("Signed out.")


@app.command()
def requests(server: str = SERVER) -> None:
    """People waiting to join projects you own."""
    me = _call(_as_account(server, lambda api: api.me()))
    if not me.asking:
        typer.echo("Nobody is waiting to join your projects.")
        return
    for asking in me.asking:
        typer.echo(f"{_short(asking.request_id)}  {asking.name} ({asking.email}) wants to join {asking.project_name}")
    typer.echo("Let someone in:  relay accept ID      Say no:  relay decline ID")


REQUEST_ID = typer.Argument(..., help="The ID relay requests shows (its first few letters are enough).")


@app.command()
def accept(request: str = REQUEST_ID, server: str = SERVER) -> None:
    """Let someone into your project."""
    asking, decided = _call(_decide(server, request, approve=True))
    typer.echo(f"{asking.name} is in {asking.project_name}." if decided.status == "approved"
               else f"{asking.name} was already turned down.")


@app.command()
def decline(request: str = REQUEST_ID, server: str = SERVER) -> None:
    """Say no to someone asking to join your project."""
    asking, decided = _call(_decide(server, request, approve=False))
    typer.echo(f"Said no to {asking.name}." if decided.status == "declined"
               else f"{asking.name} was already let in.")


SURE = typer.Option(False, "--yes", "-y", help="Don't ask first.")


@app.command()
def people(folder: Path = FOLDER) -> None:
    """Who is in this project, and your laptops (the owner sees everyone's)."""
    found = _call(_on_project(_linked(folder), lambda api: api.people()))
    for person in found.people:
        tags = [tag for tag, on in (("owner", person.owner), ("you", person.you)) if on]
        typer.echo(person.name + (f" <{person.email}>" if person.email else "")
                   + (f"  ({', '.join(tags)})" if tags else ""))
        for laptop in person.laptops:
            seen = f"last connected {_ago(laptop.last_seen)}" if laptop.last_seen else "hasn't connected yet"
            typer.echo(f"    {_short(laptop.id)}  {laptop.name or 'a laptop'}  added {laptop.added:%b %d}, {seen}"
                       + ("  (this laptop)" if laptop.this_one else ""))
    if found.you_own_it:
        typer.echo("Remove someone:  relay remove NAME      Revoke a laptop:  relay revoke ID")
    else:
        typer.echo("Revoke one of your laptops:  relay revoke ID      Leave the project:  relay leave")


@app.command()
def remove(name: str = typer.Argument(..., help="Their name, as relay people shows it."),
           folder: Path = FOLDER, yes: bool = SURE) -> None:
    """Owner only: take someone out of the project. Their laptops stop syncing at once."""
    link = _linked(folder)
    found = _call(_on_project(link, lambda api: api.people()))
    matches = [p for p in found.people if p.name.lower() == name.strip().lower()]
    if not matches:
        _fail(f"Nobody called {name} is in this project. See who is:  relay people")
    person = matches[0]
    if not yes and not typer.confirm(f"Remove {person.name}? Their laptops stop syncing at once; "
                                     "their past work keeps their name."):
        typer.echo("Nothing changed.")
        return
    typer.echo(_call(_on_project(link, lambda api: api.remove_member(person.member_id))).message)


@app.command()
def revoke(laptop: str = typer.Argument(..., help="The laptop's ID, as relay people shows it."),
           folder: Path = FOLDER, yes: bool = SURE) -> None:
    """Stop one laptop syncing this project: an old or lost one. Yours, or anyone's if you're the owner."""
    link = _linked(folder)
    found = _call(_on_project(link, lambda api: api.people()))
    wanted = laptop.strip().lower()
    matches = [(p, l) for p in found.people for l in p.laptops if wanted and str(l.id).startswith(wanted)]
    if len(matches) != 1:
        _fail("No laptop has that ID. See them:  relay people" if not matches
              else "More than one laptop starts with that. Type more of the ID.")
    person, chosen = matches[0]
    what = "this laptop" if chosen.this_one else f"{person.name}'s {chosen.name or 'laptop'}"
    if not yes and not typer.confirm(f"Stop {what} syncing this project?"):
        typer.echo("Nothing changed.")
        return
    typer.echo(_call(_on_project(link, lambda api: api.revoke_laptop(chosen.id))).message)


@app.command()
def leave(folder: Path = FOLDER, yes: bool = SURE) -> None:
    """Leave this project. Your files stay here; they just stop syncing."""
    link = _linked(folder)
    if not yes and not typer.confirm("Leave this project? To come back, you'd ask the owner again."):
        typer.echo("Nothing changed.")
        return
    typer.echo(_call(_on_project(link, lambda api: api.leave())).message)


@app.command("delete-project")
def delete_project(folder: Path = FOLDER) -> None:
    """Owner only: delete the project and all its history, for everyone. Asks you to type its code."""
    link = _linked(folder)
    info = _call(_on_project(link, lambda api: api.info()))
    typed = typer.prompt(f"This deletes {info.name} and all its history for everyone. It can't be undone.\n"
                         f"Type its code ({info.code}) to delete it", default="", show_default=False)
    if not typed.strip():
        typer.echo("Nothing changed.")
        return
    typer.echo(_call(_on_project(link, lambda api: api.delete_project(typed))).message)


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
             restores: str = typer.Option(None, "--restores",
                                          help="Who approves a restore that undoes someone else's work: everyone "
                                               "(every other member), affected (the people whose work it undoes) "
                                               "or owner."),
             folder: Path = FOLDER) -> None:
    """Show or change how this project's agents share notes, and who approves restores."""
    if decisions is not None and decisions not in ("free", "mixed", "strict"):
        _fail("Choose --decisions free, mixed or strict.")
    if restores is not None and restores not in ("everyone", "affected", "owner"):
        _fail("Choose --restores everyone, affected or owner.")
    link = _linked(folder)
    now = _call(_settings(link, decisions, history_days, restores))
    explained = {"free": "agents settle every decision",
                 "mixed": "agents settle small decisions; a person OKs big ones",
                 "strict": "a person OKs every decision"}
    approves = {"everyone": "every other member approves",
                "affected": "the people whose work it would undo approve",
                "owner": "the project's owner approves (everyone, if it has no owner)"}
    typer.echo(f"Decisions:  {now.decision_mode} ({explained[now.decision_mode]})")
    typer.echo(f"History:    agents see the last {now.history_days} days by default")
    typer.echo(f"Restores:   {now.restore_approval} ({approves[now.restore_approval]}; undoing only your own "
               "work needs nobody's OK)")


@app.command()
def connect(agents: list[str] = typer.Argument(..., help="claude-code, codex, antigravity, grok or cursor "
                                                        "(grok connects cursor too)."),
            folder: Path = FOLDER,
            yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask; just make the changes.")) -> None:
    """Connect a coding agent: add Relay's MCP server and its hooks to the agent's settings here."""
    import difflib

    from relay_cli import connect as connecting

    _linked(folder)
    agents = connecting.with_partners(agents)  # Grok Build brings Cursor: its app window uses Cursor's files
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
        typer.echo("\nOnly your agent is connected: Relay doesn't sync these files to teammates.")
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
def disconnect(agents: list[str] = typer.Argument(..., help="claude-code, codex, antigravity, grok or "
                                                           "cursor."),
               folder: Path = FOLDER,
               yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask; just make the changes.")) -> None:
    """Disconnect a coding agent: take Relay's MCP server and its hooks out of the agent's settings here."""
    import difflib

    from relay_cli import connect as connecting

    _linked(folder)
    changes = []
    for key in agents:
        try:
            changes += connecting.plan_disconnect(folder, key)
        except connecting.CantConnect as e:
            _fail(str(e))
    if not changes:
        typer.echo("Not connected. Nothing to change.")
        return
    for change in changes:
        if change.after is None:
            typer.echo(f"\n{change.file}: deleted (only Relay's settings were in it)")
            continue
        typer.echo(f"\n{change.file} (changed):")
        lines = difflib.unified_diff((change.before or "").splitlines(), change.after.splitlines(), lineterm="", n=2)
        for line in list(lines)[2:]:
            typer.echo("  " + line)
    typer.echo("\nOnly your agent is disconnected: Relay doesn't sync these files to teammates.")
    if not yes and not typer.confirm("Make these changes?"):
        _fail("Nothing was changed.")
    for key in dict.fromkeys(agents):
        try:
            agent = connecting.disconnect(folder, key)
        except connecting.CantConnect as e:
            _fail(str(e))
        typer.echo(f"{agent.name}: disconnected. Restart it to drop Relay's tools.")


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


@app.command("history")
def file_history(path: str = typer.Argument(..., help="The file, from the project folder (like src/app.py)."),
                 limit: int = typer.Option(30, "--limit", min=1, max=200, help="How many versions to show."),
                 folder: Path = FOLDER) -> None:
    """Show every version of a file: who changed it, when, and from which prompt. Changes nothing."""
    link = _linked(folder)
    found = _call(_with_api(link, lambda api: api.file_history(_project_path(folder, path), limit)))
    typer.echo(history.describe_history(found))
    typer.echo("See the project as it was with `relay copy --version N`.")


@app.command("copy")
def open_copy(version: int = VERSION, time: str = TIME, before_prompt: int = BEFORE_PROMPT,
              before_task: int = BEFORE_TASK,
              file: str = typer.Option(None, "--file", help="Copy only this file (default: the whole project)."),
              to: Path = typer.Option(None, "--to", help="The folder to write it to (default: next to the project)."),
              folder: Path = FOLDER) -> None:
    """Open the project as it was at a moment, as a copy in a separate folder. Nothing in it syncs."""
    link = _linked(folder)
    when = _moment(version, time, before_prompt, before_task)
    path = _project_path(folder, file) if file else None
    try:
        snap, written = _call(_with_api(link, lambda api: history.open_copy(api, folder, when, to, path)))
    except history.CantCopy as e:
        _fail(str(e))
    count = len(snap.files)
    typer.echo(f"Copied {count} file{'' if count == 1 else 's'} as of {snap.moment} (version {snap.at_version}) "
               f"into:\n  {written}")
    typer.echo("It's a separate folder: run or compare it freely, nothing there syncs. "
               "To put old content back for everyone, use `relay restore`.")


@restore_app.command("files")
def restore_files(paths: list[str] = typer.Argument(..., help="The files, from the project folder."),
                  version: int = VERSION, time: str = TIME, before_prompt: int = BEFORE_PROMPT,
                  before_task: int = BEFORE_TASK, delete_new: bool = DELETE_NEW, reason: str = REASON,
                  yes: bool = YES, folder: Path = FOLDER) -> None:
    """Put some files back as they were at a moment."""
    scope = RestoreScope(files=[_project_path(folder, p) for p in paths])
    _ask_restore(folder, scope, _moment(version, time, before_prompt, before_task), delete_new, reason, yes)


@restore_app.command("project")
def restore_project(version: int = VERSION, time: str = TIME, before_prompt: int = BEFORE_PROMPT,
                    before_task: int = BEFORE_TASK, delete_new: bool = DELETE_NEW, reason: str = REASON,
                    yes: bool = YES, folder: Path = FOLDER) -> None:
    """Put the whole project back as it was at a moment."""
    scope = RestoreScope(project=True)
    _ask_restore(folder, scope, _moment(version, time, before_prompt, before_task), delete_new, reason, yes)


@restore_app.command("prompt")
def restore_prompt(number: int = typer.Argument(..., min=1, help="The prompt's number."),
                   delete_new: bool = DELETE_NEW, reason: str = REASON, yes: bool = YES,
                   folder: Path = FOLDER) -> None:
    """Undo everything one prompt changed (each file back to just before it)."""
    _ask_restore(folder, RestoreScope(prompt=number), None, delete_new, reason, yes)


@restore_app.command("task")
def restore_task(number: int = typer.Argument(..., min=1, help="The task's number."),
                 delete_new: bool = DELETE_NEW, reason: str = REASON, yes: bool = YES,
                 folder: Path = FOLDER) -> None:
    """Undo everything one task changed (each file back to just before it)."""
    _ask_restore(folder, RestoreScope(task=number), None, delete_new, reason, yes)


@restore_app.command("list")
def restore_list(waiting: bool = typer.Option(False, "--waiting", help="Only the ones waiting for answers."),
                 folder: Path = FOLDER) -> None:
    """List this project's restores, waiting ones first."""
    link = _linked(folder)
    typer.echo(history.describe_restores(_call(_with_api(link, lambda api: api.restores(waiting)))))


@restore_app.command("show")
def restore_show(number: int = typer.Argument(..., min=1), folder: Path = FOLDER) -> None:
    """Show one restore: what goes back, whose work it undoes, and who has answered."""
    link = _linked(folder)
    typer.echo(history.describe_restore(_call(_with_api(link, lambda api: api.restore(number)))))


@restore_app.command("approve")
def restore_approve(number: int = typer.Argument(..., min=1),
                    for_others: bool = typer.Option(False, "--for-others",
                                                    help="The owner only: approve for everyone who hasn't "
                                                         "answered (when someone's away)."),
                    folder: Path = FOLDER) -> None:
    """Approve a teammate's restore."""
    link = _linked(folder)
    answer = RestoreAnswer(approve=True, for_others=for_others)
    typer.echo(history.describe_restore(_call(_with_api(link, lambda api: api.answer_restore(number, answer)))))


@restore_app.command("decline")
def restore_decline(number: int = typer.Argument(..., min=1),
                    reason: str = typer.Option(..., "--reason", "-r", help="Why, so they know what to do instead."),
                    folder: Path = FOLDER) -> None:
    """Decline a teammate's restore. One decline ends it."""
    link = _linked(folder)
    answer = RestoreAnswer(approve=False, reason=reason)
    typer.echo(history.describe_restore(_call(_with_api(link, lambda api: api.answer_restore(number, answer)))))


@restore_app.command("cancel")
def restore_cancel(number: int = typer.Argument(..., min=1), folder: Path = FOLDER) -> None:
    """Call off a restore you asked for (or, as the owner, anyone's) while it waits."""
    link = _linked(folder)
    typer.echo(history.describe_restore(_call(_with_api(link, lambda api: api.cancel_restore(number)))))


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
                                        "copilot, cursor or grok.")) -> None:
    """Records each prompt, file edit and turn end for the team. The agent runs this, not you."""
    from relay_cli import hooks  # here, not at the top: the agent waits for this, so load little

    printed = hooks.main(event, agent)  # never raises: a hook must never fail the agent
    if printed:
        typer.echo(printed)


@app.command("use-server")
def use_server(url: str = typer.Argument(..., help="The server's address, like https://relay-team.fly.dev.")) -> None:
    """Use this Relay server from now on. The installer runs it for you."""
    try:
        url = config.choose_server(url, relay_home())
    except (config.InsecureServer, config.DifferentServer) as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from None
    typer.echo(f"Relay will use {url}.")


@app.command("app")
def open_app(no_browser: bool = typer.Option(False, "--no-browser", help="Print the link instead of opening it."),
             background: bool = typer.Option(False, "--background",
                                             help="Run quietly, with no window to keep open (what the installer does)."),
             stop: bool = typer.Option(False, "--stop", help="Stop the Relay running on this computer."),
             hidden: bool = typer.Option(False, "--hidden", hidden=True),  # set by --background
             open_page: bool = typer.Option(False, "--open", help="With --background: then open Relay's page."),
             link: str = typer.Argument(None, hidden=True)) -> None:  # a relay:// link (see shortcuts.py)
    """Open Relay in your browser: make, join and sync projects without the terminal."""
    from relay_cli import background as quiet

    page = "/start"
    if link is not None:
        # Started from a relay:// link: the website's Sign in button. It can only start Relay
        # and open Relay's own page; see shortcuts.page_for.
        from relay_cli import shortcuts

        page = shortcuts.page_for(link)
        if page is None:
            typer.echo("Unexpected argument. Run:  relay app", err=True)
            raise typer.Exit(2)
        background, open_page = True, page != ""

    if stop and background:
        typer.echo("Choose one:  relay app --stop  or  relay app --background", err=True)
        raise typer.Exit(2)
    if stop:
        result = quiet.stop()
        messages = {"stopped": "Relay stopped.", "not running": "Relay isn't running.",
                    "failed": "Relay didn't stop. Close the terminal it runs in, or restart the computer."}
        typer.echo(messages[result])
        raise typer.Exit(1 if result == "failed" else 0)
    if background:
        result = quiet.start()
        if result == "failed":
            typer.echo(f"Relay didn't start. See {quiet.state_dir() / quiet.LOG_FILE}, or run:  relay app", err=True)
            if open_page:  # it may be running unseen (Dec 22, a Mac: its port was taken, yet the check missed it)
                import webbrowser

                webbrowser.open(quiet.LOCAL + page)
            raise typer.Exit(1)
        typer.echo("Relay is running." if result == "running"
                   else "Relay is running in the background. Stop it with:  relay app --stop")
        if open_page:
            import webbrowser

            webbrowser.open(quiet.LOCAL + page)
        return
    from relay_cli import local_app  # here, not at the top: local_app imports this file

    local_app.run(open_browser=not no_browser, hidden=hidden)


@app.command("shortcut")
def shortcut(choice: str = typer.Argument(..., help="on, off, or status")) -> None:
    """A Relay shortcut (Start menu and desktop, Applications, or app menu) and relay:// links (the website's Sign in)."""
    from relay_cli import shortcuts

    choice = choice.lower()
    if choice not in ("on", "off", "status"):
        typer.echo("Use:  relay shortcut on   (or off, or status)", err=True)
        raise typer.Exit(2)
    if choice != "status":
        try:
            shortcuts.shortcuts(choice == "on")
        except (OSError, subprocess.SubprocessError) as e:
            typer.echo(f"Couldn't change it: {e}", err=True)
            raise typer.Exit(1) from None
    on = shortcuts.shortcuts_present()
    typer.echo("Open Relay from its shortcut, or with Sign in on the website." if on
               else "No Relay shortcut. Start Relay with:  relay app")


@app.command("autostart")
def autostart(choice: str = typer.Argument(..., help="on, off, or status")) -> None:
    """Start Relay quietly whenever you log in to this computer (the installer turns this on)."""
    from relay_cli import background as quiet

    choice = choice.lower()
    if choice not in ("on", "off", "status"):
        typer.echo("Use:  relay autostart on   (or off, or status)", err=True)
        raise typer.Exit(2)
    if choice != "status":
        try:
            quiet.autostart(choice == "on")
        except OSError as e:
            typer.echo(f"Couldn't change it: {e}", err=True)
            raise typer.Exit(1) from None
    on = quiet.autostart_is_on()
    typer.echo("Relay starts when you log in." if on else "Relay doesn't start by itself. Start it with:  relay app")


# --- Helpers ---

async def _uses_google(server) -> bool:
    """Does this server sign people in with Google? If not (testing), plain codes are used."""
    async with ApiClient(server) as api:
        try:
            return (await api.sign_in_setup()).google
        except Refused:  # an older server, from before sign-in
            return False


async def _as_account(server, work):
    """Run work(api) with this computer's account token. A token the server forgot signs this computer out."""
    me = account.signed_in(server)
    if me is None:
        raise Problem("Sign in first:  relay login")
    async with ApiClient(server, me["account_token"]) as api:
        try:
            return await work(api)
        except NotLoggedIn:
            account.forget_account()
            raise Problem("You've been signed out. Sign in again:  relay login") from None


async def _create(server, project, name):
    config.check_same_server(server, relay_home())  # before the server makes anything
    if await _uses_google(server):
        return await _as_account(server, lambda api: api.create_owned_project(project, name))
    async with ApiClient(server) as api:
        return await api.create_project(project, name)


async def _join(server, code, name):
    config.check_same_server(server, relay_home())  # before the server adds the person
    if not await _uses_google(server):
        async with ApiClient(server) as api:
            return await api.join(code, name)
    answer = await _as_account(server, lambda api: api.ask_to_join(code, name))
    if answer.status == "waiting":
        typer.echo("Asked the project's owner to let you in. Waiting for their answer (Ctrl+C to stop)...")
    while answer.status == "waiting":
        await _pause()
        request_id = answer.request_id
        answer = await _as_account(server, lambda api: api.join_status(request_id))
    if answer.status == "declined":
        raise Problem("The project's owner said no.")
    return answer.joined


async def _pause() -> None:
    """Between checks on a join request. Tests swap it out."""
    await asyncio.sleep(JOIN_CHECK_EVERY)


def _short(request_id) -> str:
    return str(request_id)[:8]


async def _decide(server, request, approve):
    async def work(api):
        wanted = request.strip().lower()
        matches = [a for a in (await api.me()).asking if wanted and str(a.request_id).startswith(wanted)]
        if not matches:
            raise Problem("Nobody is waiting with that ID. See who is:  relay requests")
        if len(matches) > 1:
            raise Problem("More than one request starts with that. Type more of the ID.")
        return matches[0], await api.decide_request(matches[0].request_id, approve)

    return await _as_account(server, work)


async def _resolve(link, conflict_id, choice):
    async with ApiClient(link.server_url, link.token, link.project_id) as api:
        return await api.resolve(conflict_id, ResolveConflict(choice=choice))


async def _on_project(link, work):
    """Run work(api) with this folder's project and laptop key."""
    async with ApiClient(link.server_url, link.token, link.project_id) as api:
        return await work(api)


def _ago(when) -> str:
    from datetime import datetime, timezone

    seconds = max(0, (datetime.now(timezone.utc) - when).total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    return f"{int(seconds // 86400)} days ago"


async def _settings(link, decisions, history_days, restores=None):
    async with ApiClient(link.server_url, link.token, link.project_id) as api:
        if decisions is None and history_days is None and restores is None:
            return await api.settings()
        return await api.change_settings(ProjectSettings(decision_mode=decisions, history_days=history_days,
                                                         restore_approval=restores))


async def _with_api(link, use):
    """Run use(api) with this folder's project client."""
    async with ApiClient(link.server_url, link.token, link.project_id) as api:
        return await use(api)


def _moment(version, time, before_prompt, before_task, needed: bool = True):
    try:
        found = history.moment(version, time, before_prompt, before_task)
    except history.BadMoment as e:
        _fail(str(e))
    if found is None and needed:
        _fail("Say which moment: --version N, --time \"2026-12-17 15:00\", --before-prompt N or --before-task N.")
    return found


async def _prompt_sharing(link, share):
    async with ApiClient(link.server_url, link.token, link.project_id) as api:
        return await api.prompt_sharing() if share is None else await api.change_prompt_sharing(share)


def _ask_restore(folder, scope, moment, delete_new, reason, yes):
    """Show the preview; if anything would change, ask, then send the request."""
    link = _linked(folder)

    def request(preview):
        return RestoreRequest(scope=scope, moment=moment, delete_new=delete_new, reason=reason, preview_only=preview)

    preview = _call(_with_api(link, lambda api: api.ask_restore(request(True))))
    typer.echo(history.describe_restore(preview))
    if not any(f.action == "restore" for f in preview.files):
        return
    if not yes and not typer.confirm("\nAsk for this restore?"):
        _fail("Nothing was asked for or changed.")
    state = _call(_with_api(link, lambda api: api.ask_restore(request(False))))
    typer.echo("")
    typer.echo(history.describe_restore(state))


def _project_path(folder: Path, path: str) -> str:
    """A path as the project knows it: from the project folder, with "/"."""
    path = path.strip().replace("\\", "/")
    if Path(path).is_absolute():
        try:
            path = Path(path).resolve().relative_to(Path(folder).resolve()).as_posix()
        except ValueError:
            _fail(f"{path} isn't in the project folder.")
    while path.startswith("./"):
        path = path[2:]
    return path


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
    except (config.InsecureServer, config.DifferentServer, account.SignInFailed, Problem) as e:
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
