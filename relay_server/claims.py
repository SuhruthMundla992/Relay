"""Claims: "my agent is working on this file". See plan/relay_server/claims.md.

A claim is a courtesy, not a lock on the files: an agent that ignores it can
still edit, and the merge engine in sync.py still protects against overwrites.

When a claim counts ("active"), worked out when it's read, never stored:
- it hasn't been released, and its session hasn't ended,
- its session is online (a heartbeat within sessions.OFFLINE_AFTER), and
- it was used within IDLE_AFTER: claimed again, or the claimer's laptop synced
  a change to that file.

The race: two agents claim the same free file at the same instant. Each checks
"is it free?", both see yes, both insert. So every claim in a project first
takes the project's claims lock (a Postgres advisory lock, held until the
transaction ends): the second one waits, then sees the first one's claim.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from relay_core.schemas import (PLAN_MAX, PLAN_MIN, STRUCTURE, ClaimReply, ClaimRequest, HeldClaim, Holder,
                                Released, ReleaseRequest)
from relay_server import sessions
from relay_server.auth import Member, project_member
from relay_server.db import Database
from relay_server.sync import valid_path

IDLE_AFTER = timedelta(minutes=20)  # a claim nobody has used for this long stops counting


def active(offline: str, idle: str) -> str:
    """SQL: is claim `c` (of session `s`) active? `offline` and `idle` are the query's interval parameters."""
    return f"""c.released_at IS NULL AND s.ended_at IS NULL AND s.last_seen > now() - {offline}::interval
        AND greatest(c.renewed_at,
                     (SELECT max(ch.created_at) FROM changes ch  -- the claimer synced a change to it
                      WHERE ch.project_id = c.project_id AND ch.path = c.target AND ch.author = s.member_id))
            > now() - {idle}::interval"""


async def claim(db: Database, member: Member, session_id: UUID, body: ClaimRequest) -> ClaimReply:
    """All the targets, or none: if anyone else has one, say who and what they plan."""
    targets = _targets(body.targets)
    intent = _plan(body.intent)
    async with db.transaction() as tx:
        # One claim at a time per project. Released when the transaction ends, even if it fails.
        await tx.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"relay-claims:{member.project_id}")

        # The session must be the caller's and still running. Claiming also counts as a heartbeat.
        alive = await tx.fetchval(
            """UPDATE sessions SET last_seen = now()
               WHERE id = $1 AND project_id = $2 AND member_id = $3 AND ended_at IS NULL RETURNING id""",
            session_id, member.project_id, member.id)
        if alive is None:
            await sessions._explain_missing(tx, member, session_id)

        taken = await tx.fetch(
            f"""SELECT c.target, m.name, s.agent, c.intent, s.doing, c.claimed_at
                FROM claims c JOIN sessions s ON s.id = c.session_id JOIN members m ON m.id = s.member_id
                WHERE c.project_id = $1 AND c.target = ANY($2::text[]) AND c.session_id <> $3
                  AND {active('$4', '$5')}
                ORDER BY c.target, c.claimed_at""",
            member.project_id, targets, session_id, sessions.OFFLINE_AFTER, IDLE_AFTER)
        if taken:
            return ClaimReply(granted=False, targets=[], taken=[
                Holder(target=r["target"], name=r["name"], agent=r["agent"], intent=r["intent"],
                       doing=r["doing"], since=r["claimed_at"]) for r in taken])

        # Ours already: renew it (the idle time starts over) with the new plan. The rest: new claims.
        renewed = await tx.fetch(
            """UPDATE claims SET renewed_at = now(), intent = $3
               WHERE session_id = $1 AND target = ANY($2::text[]) AND released_at IS NULL RETURNING target""",
            session_id, targets, intent)
        held = {r["target"] for r in renewed}
        new = [t for t in targets if t not in held]
        if new:
            await tx.execute(
                """INSERT INTO claims (project_id, session_id, target, intent)
                   SELECT $1, $2, target, $4 FROM unnest($3::text[]) AS target""",
                member.project_id, session_id, new, intent)
    return ClaimReply(granted=True, targets=targets)


async def release(db: Database, member: Member, session_id: UUID, body: ReleaseRequest) -> Released:
    """Give claims back: the targets named, or everything this session holds."""
    targets = None if body.targets is None else _targets(body.targets, refuse_empty=False)
    async with db.connection() as conn:
        mine = await conn.fetchval(
            "SELECT true FROM sessions WHERE id = $1 AND project_id = $2 AND member_id = $3",
            session_id, member.project_id, member.id)
        if mine is None:
            raise sessions._not_found()
        rows = await conn.fetch(
            """UPDATE claims SET released_at = now()
               WHERE session_id = $1 AND released_at IS NULL AND ($2::text[] IS NULL OR target = ANY($2::text[]))
               RETURNING target""",
            session_id, targets)
    return Released(targets=sorted({r["target"] for r in rows}))


async def release_all(conn, session_id: UUID) -> None:
    """The session ended: everything it held is free (sessions.end calls this)."""
    await conn.execute("UPDATE claims SET released_at = now() WHERE session_id = $1 AND released_at IS NULL",
                       session_id)


async def held_by_session(conn, project_id: UUID) -> dict[UUID, list[HeldClaim]]:
    """Every active claim in the project, by session, for the board."""
    rows = await conn.fetch(
        f"""SELECT c.session_id, c.target, c.intent FROM claims c JOIN sessions s ON s.id = c.session_id
            WHERE c.project_id = $1 AND {active('$2', '$3')}
            ORDER BY c.target""",
        project_id, sessions.OFFLINE_AFTER, IDLE_AFTER)
    held: dict[UUID, list[HeldClaim]] = defaultdict(list)
    for r in rows:
        held[r["session_id"]].append(HeldClaim(target=r["target"], intent=r["intent"]))
    return held


def _targets(targets: list[str], refuse_empty: bool = True) -> list[str]:
    """Each target checked, duplicates dropped, order kept."""
    found: list[str] = []
    for target in targets:
        target = target.strip()
        if target != STRUCTURE and not valid_path(target):
            raise HTTPException(422, f"Can't claim {target!r}: give a file's path from the project folder, "
                                     f"like src/app.py, or {STRUCTURE}.")
        if target not in found:
            found.append(target)
    if refuse_empty and not found:
        raise HTTPException(422, "Name at least one file to claim.")
    return found


def _plan(text: str) -> str:
    """The claim's plan, on one line. Required: other agents decide what to do from it."""
    plan = " ".join(text.split())  # no newlines or tabs on the board
    if len(plan) < PLAN_MIN:
        raise HTTPException(422, f"A claim needs a plan of a sentence or more (at least {PLAN_MIN} characters): "
                                 "what you'll change in these files and why, so other agents can work around you.")
    if len(plan) > PLAN_MAX:
        raise HTTPException(422, f"Keep the plan to a few sentences (at most {PLAN_MAX} characters).")
    return plan


# --- HTTP routes ---

router = APIRouter()


@router.post("/projects/{project_id}/sessions/{session_id}/claims")
async def claim_route(project_id: UUID, session_id: UUID, body: ClaimRequest, request: Request,
                      member: Member = Depends(project_member)) -> ClaimReply:
    return await claim(request.app.state.db, member, session_id, body)


@router.post("/projects/{project_id}/sessions/{session_id}/claims/release")
async def release_route(project_id: UUID, session_id: UUID, body: ReleaseRequest, request: Request,
                        member: Member = Depends(project_member)) -> Released:
    return await release(request.app.state.db, member, session_id, body)
