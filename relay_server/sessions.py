"""Agent sessions and the board. See planning/plan/relay_server/sessions.md.

A session is one agent launch. relay mcp starts it when the agent starts,
sends a heartbeat every HEARTBEAT_EVERY seconds, and ends it when the agent
quits. If the heartbeats stop (crash, lid closed, Wi-Fi gone), nothing is
marked: the board works out "offline" from last_seen when it's read.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from relay_core.schemas import Board, BoardEntry, SessionStart, SessionStarted, SessionUpdate
from relay_server.auth import Member, project_member
from relay_server.db import Database
from relay_server.projects import clean

HEARTBEAT_EVERY = 60  # seconds. No tokens: it's a timer in relay mcp, the model never sees it
OFFLINE_AFTER = timedelta(minutes=4)  # no heartbeat for this long: offline (four missed)
FORGET_AFTER = timedelta(hours=1)  # a crashed session leaves the board after this long


async def start(db: Database, member: Member, body: SessionStart) -> SessionStarted:
    async with db.connection() as conn:
        session_id = await conn.fetchval(
            "INSERT INTO sessions (project_id, member_id, agent, doing) VALUES ($1, $2, $3, $4) RETURNING id",
            member.project_id, member.id, clean(body.agent), _doing(body.doing))
    return SessionStarted(session_id=session_id, heartbeat_every=HEARTBEAT_EVERY)


async def heartbeat(db: Database, member: Member, session_id: UUID, body: SessionUpdate) -> None:
    """Still here. Brings a session that looked offline back online."""
    doing = None if body.doing is None else _doing(body.doing)
    async with db.connection() as conn:
        found = await conn.fetchval(
            """UPDATE sessions SET last_seen = now(), doing = coalesce($4, doing)
               WHERE id = $1 AND project_id = $2 AND member_id = $3 AND ended_at IS NULL
               RETURNING id""",
            session_id, member.project_id, member.id, doing)
        if found is None:
            await _explain_missing(conn, member, session_id)


async def end(db: Database, member: Member, session_id: UUID) -> None:
    """The agent quit, and everything it claimed is free. Ending twice is fine, so relay mcp can retry."""
    from relay_server import claims  # here: claims.py imports this file

    async with db.transaction() as tx:
        found = await tx.fetchval(
            """UPDATE sessions SET ended_at = coalesce(ended_at, now()), last_seen = greatest(last_seen, now())
               WHERE id = $1 AND project_id = $2 AND member_id = $3
               RETURNING id""",
            session_id, member.project_id, member.id)
        if found is None:
            raise _not_found()
        await claims.release_all(tx, session_id)


async def board(db: Database, project_id: UUID) -> Board:
    from relay_server import claims  # here: claims.py imports this file

    async with db.connection() as conn:
        rows = await conn.fetch(
            """SELECT s.id, m.name, s.agent, s.doing, s.started_at, s.last_seen,
                      s.last_seen > now() - $2::interval AS online
               FROM sessions s JOIN members m ON m.id = s.member_id
               WHERE s.project_id = $1 AND s.ended_at IS NULL AND s.last_seen > now() - $3::interval
               ORDER BY s.started_at DESC""",
            project_id, OFFLINE_AFTER, FORGET_AFTER)
        held = await claims.held_by_session(conn, project_id)
    return Board(sessions=[
        BoardEntry(session_id=r["id"], name=r["name"], agent=r["agent"], doing=r["doing"],
                   started_at=r["started_at"], last_seen=r["last_seen"], online=r["online"],
                   claims=held.get(r["id"], []))
        for r in rows])


async def touch(conn, member: Member, session_id: UUID) -> str:
    """The caller's running session, or 404/410. Counts as a heartbeat. Returns its agent's name."""
    agent = await conn.fetchval(
        """UPDATE sessions SET last_seen = now()
           WHERE id = $1 AND project_id = $2 AND member_id = $3 AND ended_at IS NULL RETURNING agent""",
        session_id, member.project_id, member.id)
    if agent is None:
        await _explain_missing(conn, member, session_id)
    return agent


async def _explain_missing(conn, member: Member, session_id: UUID) -> None:
    """A heartbeat found nothing: was the session ended (start a new one), or is it not theirs?"""
    ended = await conn.fetchval(
        "SELECT ended_at IS NOT NULL FROM sessions WHERE id = $1 AND project_id = $2 AND member_id = $3",
        session_id, member.project_id, member.id)
    if ended:
        raise HTTPException(410, "This session has ended. Start a new one.")
    raise _not_found()


def _not_found() -> HTTPException:
    # The same answer for "no such session" and "someone else's", so ids can't be probed.
    return HTTPException(404, "No such session in this project.")


def _doing(text: str) -> str:
    text = text.strip()
    if text and not text.isprintable():  # no newlines or invisible characters on the board
        raise HTTPException(422, "That description can't be used.")
    return text


# --- HTTP routes ---

router = APIRouter()


@router.post("/projects/{project_id}/sessions", status_code=201)
async def start_route(project_id: UUID, body: SessionStart, request: Request,
                      member: Member = Depends(project_member)) -> SessionStarted:
    return await start(request.app.state.db, member, body)


@router.patch("/projects/{project_id}/sessions/{session_id}", status_code=204)
async def heartbeat_route(project_id: UUID, session_id: UUID, body: SessionUpdate, request: Request,
                          member: Member = Depends(project_member)) -> Response:
    await heartbeat(request.app.state.db, member, session_id, body)
    return Response(status_code=204)


@router.delete("/projects/{project_id}/sessions/{session_id}", status_code=204)
async def end_route(project_id: UUID, session_id: UUID, request: Request,
                    member: Member = Depends(project_member)) -> Response:
    await end(request.app.state.db, member, session_id)
    return Response(status_code=204)


@router.get("/projects/{project_id}/board")
async def board_route(project_id: UUID, request: Request, member: Member = Depends(project_member)) -> Board:
    return await board(request.app.state.db, project_id)
