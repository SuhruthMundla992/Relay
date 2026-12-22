"""Live updates: tells every connected laptop in a project what just happened. See planning/plan/relay_server/hub.md.

Each laptop keeps one WebSocket open to /ws/projects/{id}. When sync.py or
conflicts.py commits something, they call broadcast(), and the hub sends it to
everyone in that project.

The hub never has to be perfect. Every event carries a version number, and a
laptop that misses some (offline, too slow, a server restart) catches up with
changes_since and by asking about held conflicts. So the hub can simply drop
a connection that falls behind.
"""

from __future__ import annotations

import asyncio
import logging
from uuid import UUID

import asyncpg
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from relay_core.schemas import ServerEvent
from relay_server.auth import Member, member_for_token

log = logging.getLogger(__name__)

QUEUE_LIMIT = 500  # events waiting for one laptop; more than this and it's dropped
SEND_TIMEOUT = 10.0  # one send taking longer than this: the laptop is stuck, drop it

# Close codes the laptop acts on. 4000-4999 are free for apps to use.
UNKNOWN_TOKEN = 4401  # join again
NOT_A_MEMBER = 4403  # stop: wrong project
TRY_AGAIN = 1013  # the standard "try again later": the database was down, or it fell behind


class Listener:
    """One open connection, with its own queue so a slow laptop never holds up the others."""

    def __init__(self, websocket: WebSocket, member: Member):
        self.websocket = websocket
        self.member = member
        self.queue: asyncio.Queue[str] = asyncio.Queue(QUEUE_LIMIT)
        self.writer: asyncio.Task | None = None
        self.fell_behind = False
        self.shut_out: int | None = None  # a close code: removed, revoked or deleted, so don't reconnect


class Hub:
    def __init__(self):
        self._rooms: dict[UUID, set[Listener]] = {}

    def connected(self, project_id: UUID) -> int:
        """How many laptops are connected to a project. For tests and status."""
        return len(self._rooms.get(project_id, ()))

    def shut_out(self, project_id: UUID, member_id: UUID | None = None) -> int:
        """Close the live connections of one member (removed, left, or a laptop revoked), or of everyone
        in the project (deleted). They're told the key is no longer known; a laptop still allowed in
        reconnects at once. Returns how many were closed."""
        closed = 0
        for listener in list(self._rooms.get(project_id, ())):
            if member_id is None or listener.member.id == member_id:
                listener.shut_out = UNKNOWN_TOKEN
                if listener.writer:
                    listener.writer.cancel()
                closed += 1
        return closed

    def connected_total(self) -> int:
        """How many laptops are connected right now, in every project. For the operator's dev page."""
        return sum(len(room) for room in self._rooms.values())

    async def broadcast(self, project_id: UUID, event: ServerEvent) -> None:
        """Called after a change is committed. Never waits on any laptop."""
        text = event.model_dump_json()
        for listener in list(self._rooms.get(project_id, ())):
            try:
                listener.queue.put_nowait(text)
            except asyncio.QueueFull:
                self._drop(listener)

    async def serve(self, websocket: WebSocket, project_id: UUID, db) -> None:
        """One laptop's connection, from opening to closing."""
        found = await self._check(websocket, project_id, db)
        if isinstance(found, int):
            await websocket.accept()  # accept only to say why, with a close code
            await websocket.close(found)
            return
        # Start collecting events BEFORE the laptop learns it's connected. It catches up as
        # soon as it's connected, so anything committed after that must already reach it here.
        listener = Listener(websocket, found)
        self._rooms.setdefault(project_id, set()).add(listener)
        try:
            await websocket.accept()
            listener.writer = asyncio.create_task(self._write(listener))
            reader = asyncio.create_task(self._read(websocket))
            await asyncio.wait({listener.writer, reader}, return_when=asyncio.FIRST_COMPLETED)
            for task in (listener.writer, reader):
                task.cancel()
            await asyncio.gather(listener.writer, reader, return_exceptions=True)
        finally:
            self._leave(project_id, listener)
        if listener.shut_out is not None:
            await _close_quietly(websocket, listener.shut_out, "This laptop's key no longer works here.")
        elif listener.fell_behind:
            await _close_quietly(websocket, TRY_AGAIN, "Fell behind. Reconnect and catch up.")

    async def close_all(self) -> None:
        """When the server stops."""
        for listener in [listener for room in self._rooms.values() for listener in room]:
            if listener.writer:
                listener.writer.cancel()

    async def _check(self, websocket: WebSocket, project_id: UUID, db) -> Member | int:
        """The member, or the close code to refuse with. Same rules as auth.current_member."""
        scheme, _, token = websocket.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return UNKNOWN_TOKEN
        try:
            member = await member_for_token(db, token.strip())
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
            log.exception("Couldn't check a token for a live connection")
            return TRY_AGAIN  # a database problem must never look like a bad token
        if member is None:
            return UNKNOWN_TOKEN
        if member.project_id != project_id:
            return NOT_A_MEMBER
        await _seen(db, member, websocket.headers.get("x-relay-laptop", ""))
        return member

    async def _write(self, listener: Listener) -> None:
        while True:
            text = await listener.queue.get()
            try:
                await asyncio.wait_for(listener.websocket.send_text(text), SEND_TIMEOUT)
            except TimeoutError:
                listener.fell_behind = True
                return

    async def _read(self, websocket: WebSocket) -> None:
        """Laptops send nothing; this only notices when the connection closes."""
        try:
            while True:
                await websocket.receive_text()
        except (WebSocketDisconnect, RuntimeError):
            return

    def _drop(self, listener: Listener) -> None:
        listener.fell_behind = True
        if listener.writer:
            listener.writer.cancel()

    def _leave(self, project_id: UUID, listener: Listener) -> None:
        room = self._rooms.get(project_id)
        if room is not None:
            room.discard(listener)
            if not room:
                del self._rooms[project_id]


async def _seen(db, member: Member, laptop: str) -> None:
    """Remember when this laptop last connected, and its computer's name, so people can tell laptops apart."""
    name = " ".join(laptop.split())[:60] or None
    try:
        async with db.connection() as conn:
            await conn.execute("UPDATE devices SET last_seen = now(), name = coalesce($2, name) WHERE id = $1",
                               member.device_id, name)
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
        log.warning("Couldn't note when a laptop connected")  # never a reason to refuse it


async def _close_quietly(websocket: WebSocket, code: int, reason: str) -> None:
    try:
        await websocket.close(code, reason)
    except Exception:
        pass  # it's already gone


# --- The route ---

router = APIRouter()


@router.websocket("/ws/projects/{project_id}")
async def live(websocket: WebSocket, project_id: UUID) -> None:
    state = websocket.app.state
    await state.hub.serve(websocket, project_id, state.db)
