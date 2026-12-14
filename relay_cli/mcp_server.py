"""`relay mcp`: Relay's tools for coding agents. See mcp_server.md.

Claude Code starts this in the project folder and talks MCP with it over
stdin/stdout. It talks to relay-server over HTTPS through api_client.py.

The session is ours, not the model's: it starts at launch, heartbeats in the
background, and ends when stdin closes (the agent quit). The model only gets
set_task and get_board.

stdout belongs to MCP: everything else goes to stderr (logging) or a pop-up.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable
from uuid import UUID

from mcp.server.mcpserver import Context, MCPServer

from relay_cli import popup
from relay_cli.api_client import ApiClient, NotAllowed, NotLoggedIn, Refused
from relay_cli.daemon import read_link
from relay_cli.sync_engine import Offline
from relay_core.schemas import Board

log = logging.getLogger(__name__)

AGENT = "Claude Code"
START_TRIES = 3
RETRY_WAITS = (2, 4)  # seconds between the start tries
END_TIMEOUT = 5  # seconds to say goodbye before giving up; the board shows it offline later anyway
DOING_LIMIT = 200  # the server's limit for `doing`

INSTRUCTIONS = """Relay connects you with teammates' agents working in this same project.
Use set_task to say what you're working on, and get_board to see what others are doing,
so two agents don't take on the same work."""

OFFLINE = "Relay is offline, so coordination is paused. Carry on with your work."

Alert = Callable[[str, str], None]


class CantStart(Exception):
    """relay mcp couldn't start a session. The message says why, for the person."""


class Relay:
    """The session and the two tools, with no MCP in sight (so tests can drive it directly)."""

    def __init__(self, api: ApiClient, agent: str = AGENT, alert: Alert = popup.show,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self.api = api
        self.agent = agent
        self.alert = alert
        self.sleep = sleep
        self.session_id: UUID | None = None
        self.heartbeat_every = 60
        self.doing = ""
        self.offline = False
        self.stopped: str | None = None  # why this laptop lost its access, if it did
        self._renewing = asyncio.Lock()

    # --- Starting, heartbeats, ending ---

    async def start(self) -> None:
        """Start the session: 3 tries. Raises CantStart if it can't."""
        for attempt in range(START_TRIES):
            try:
                started = await self.api.start_session(self.agent, self.doing)
            except (NotLoggedIn, NotAllowed) as e:
                raise CantStart(str(e)) from None  # trying again won't help
            except Refused as e:  # e.g. 404: a server too old to know about sessions
                raise CantStart(f"The Relay server refused to start a session ({e.status}): {e} "
                                "It may need restarting with the latest version.") from None
            except Offline:
                if attempt < START_TRIES - 1:
                    await self.sleep(RETRY_WAITS[attempt])
                continue
            self.session_id, self.heartbeat_every = started.session_id, started.heartbeat_every
            return
        raise CantStart("Can't reach the Relay server, so your agent isn't connected to Relay.")

    async def heartbeat_forever(self) -> None:
        while self.stopped is None:
            await self.sleep(self.heartbeat_every)
            try:
                await self.heartbeat(self.doing or None)  # resends the task, in case it was set while offline
            except Refused as e:  # unexpected; keep the loop alive and try again next time
                log.warning("A heartbeat was refused: %s", e)

    async def heartbeat(self, doing: str | None = None) -> None:
        """One heartbeat, optionally changing `doing`. Notes being offline instead of raising."""
        ended = self.session_id
        try:
            await self.api.heartbeat(self.session_id, doing)
        except Offline:
            self._went_offline()
            return
        except (NotLoggedIn, NotAllowed) as e:
            self.stopped = str(e)
            self.alert("Relay stopped", str(e))
            return
        except Refused as e:
            if e.status != 410:
                raise
            try:
                await self._new_session(ended)  # the server forgot it: start another, keeping `doing`
            except Offline:
                self._went_offline()
                return
        self._back_online()

    async def end(self) -> None:
        """The agent quit. One quick try; if it fails, the board shows the session offline soon anyway."""
        if self.session_id is None:
            return
        with suppress(Exception):
            await asyncio.wait_for(self.api.end_session(self.session_id), END_TIMEOUT)

    async def _new_session(self, ended: UUID | None) -> None:
        async with self._renewing:
            if self.session_id != ended:
                return  # another call already replaced it
            started = await self.api.start_session(self.agent, self.doing)
            self.session_id, self.heartbeat_every = started.session_id, started.heartbeat_every
            log.info("Started a new session: the old one had ended")

    def _went_offline(self) -> None:
        if not self.offline:
            self.offline = True
            self.alert("Relay lost its connection", "Your agent keeps working; Relay reconnects by itself.")

    def _back_online(self) -> None:
        if self.offline:
            self.offline = False
            self.alert("Relay reconnected", "Your agent can see the team again.")

    # --- The tools ---

    async def set_task(self, doing: str) -> str:
        doing = " ".join(doing.split())[:DOING_LIMIT]  # one line, within the limit
        if not doing:
            return "Give a short description of the task, like 'fixing the login redirect'."
        if self.stopped:
            return f"Relay stopped: {self.stopped}"
        self.doing = doing  # kept even when offline: a new session starts with it
        try:
            await self.heartbeat(doing)
        except Refused as e:
            return f"Relay refused that: {e}"
        if self.stopped:
            return f"Relay stopped: {self.stopped}"
        if self.offline:
            return OFFLINE + " Your task will show once Relay reconnects."
        return f"Your teammates can now see that you're working on: {doing}"

    async def get_board(self) -> str:
        if self.stopped:
            return f"Relay stopped: {self.stopped}"
        try:
            board = await self.api.board()
        except Offline:
            self._went_offline()
            return OFFLINE + " The board can't be read right now."
        except Refused as e:
            return f"Relay refused that: {e}"
        self._back_online()
        return describe(board, self.session_id)


def describe(board: Board, mine: UUID | None, now: datetime | None = None) -> str:
    """The board as short lines for a model to read."""
    now = now or datetime.now(timezone.utc)
    others = [s for s in board.sessions if s.session_id != mine]
    lines = []
    for s in board.sessions:
        who = f"{s.name} ({s.agent})" + (" (you)" if s.session_id == mine else "")
        task = s.doing or "no task set"
        if s.online:
            lines.append(f"- {who}: online, working on: {task}. Started {_ago(now, s.started_at)}.")
        else:
            lines.append(f"- {who}: offline for {_ago(now, s.last_seen, suffix=False)}, was working on: {task}.")
    if not others:
        lines.insert(0, "Nobody else is working in this project right now.")
    return "\n".join(lines)


def _ago(now: datetime, then: datetime, suffix: bool = True) -> str:
    minutes = max(0, int((now - then).total_seconds() // 60))  # the laptop's clock may be a little off
    text = "less than a minute" if minutes < 1 else f"{minutes} min" if minutes < 60 else f"{minutes // 60} h"
    if not suffix:
        return text
    return "just now" if minutes < 1 else f"{text} ago"


# --- The MCP server ---

def build_server(folder: Path, agent: str = AGENT, home: Path | None = None,
                 make_api: Callable[..., ApiClient] = ApiClient, alert: Alert = popup.show,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> MCPServer:
    """The MCP server for one project folder. Raises NotLinked if the folder isn't a Relay project."""
    link = read_link(Path(folder).absolute(), home)

    @asynccontextmanager
    async def lifespan(server: MCPServer):
        api = make_api(link.server_url, link.token, link.project_id)
        relay = Relay(api, agent, alert, sleep)
        try:
            try:
                await relay.start()
            except CantStart as e:
                alert("Relay couldn't connect your agent", str(e))
                raise
            beating = asyncio.create_task(relay.heartbeat_forever())
            try:
                yield relay  # tools run while we're here
            finally:
                beating.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await beating
                await relay.end()
        finally:
            await api.close()

    server = MCPServer("relay", instructions=INSTRUCTIONS, lifespan=lifespan)

    @server.tool()
    async def set_task(doing: str, ctx: Context) -> str:
        """Tell your teammates what you're working on, in a short phrase like 'fixing the login
        redirect'. Call it when you start a piece of work and whenever your task changes."""
        return await _relay(ctx).set_task(doing)

    @server.tool()
    async def get_board(ctx: Context) -> str:
        """See who else is working in this project and on what. Call it before starting a new
        piece of work, so you don't take on something a teammate's agent is already doing."""
        return await _relay(ctx).get_board()

    return server


def _relay(ctx: Context) -> Relay:
    return ctx.request_context.lifespan_context


def run(folder: Path, agent: str = AGENT) -> None:
    """`relay mcp`. Logs go to stderr: stdout carries MCP messages only."""
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    build_server(folder, agent).run("stdio")
