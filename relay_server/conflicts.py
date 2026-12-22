"""Deciding a conflict, and asking what was decided. See planning/plan/relay_server/conflicts.md.

sync.py opens conflicts. While one is open, nobody can publish that file, so the
live version can't change before someone decides. The first decision wins.
"""

from __future__ import annotations

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from relay_core.hashing import hash_bytes
from relay_core.ignore import HARD_MAX
from relay_core.schemas import ConflictResolved, ConflictState, Person, ResolveConflict
from relay_server import storage
from relay_server.auth import Member, project_member
from relay_server.db import Database
from relay_server.sync import Broadcast, accept

log = logging.getLogger(__name__)


async def resolve(
    db: Database, project_id: UUID, member: Member, conflict_id: UUID, decision: ResolveConflict, broadcast: Broadcast
) -> ConflictResolved:
    if decision.content is not None:
        if len(decision.content) > HARD_MAX:
            raise HTTPException(413, "That file is over the size limit.")
        if hash_bytes(decision.content) != decision.content_hash:
            raise HTTPException(422, "The file was damaged on the way. Try again.")

    change = None
    async with db.transaction() as tx:
        # The same lock as publishing, taken first, so decisions and publishes take turns.
        current = await tx.fetchval("SELECT current_version FROM projects WHERE id = $1 FOR UPDATE", project_id)
        row = await tx.fetchrow("SELECT * FROM conflicts WHERE project_id = $1 AND id = $2", project_id, conflict_id)
        if row is None:
            raise HTTPException(404, "No such conflict in this project.")
        if member.id not in (row["held_by"], row["live_author"]):
            raise HTTPException(403, "Only the two people in this conflict can decide it.")
        if row["status"] == "resolved":
            return (await _state(tx, project_id, conflict_id)).resolved  # someone was first: their choice stands

        version = row["live_version"]
        if decision.choice != "theirs":  # "theirs" is live already, so it needs no new version
            content = decision.content
            if decision.choice == "mine":  # "mine" is always the waiting file, whoever decides
                content = await storage.get(tx, project_id, row["held_hash"]) if row["held_hash"] else None
            _, change = await accept(tx, project_id, member, row["path"], content, current, merged=False,
                                     summary=f"{member.name} decided the conflict in {row['path']}.")
            version = change.version
        await tx.execute(
            """UPDATE conflicts SET status = 'resolved', choice = $3, resolved_by = $4, resolved_version = $5,
                                    resolved_at = now()
               WHERE project_id = $1 AND id = $2""",
            project_id, conflict_id, decision.choice, member.id, version)
        resolved = (await _state(tx, project_id, conflict_id)).resolved

    # After commit. Anyone who misses these asks later (see `state`).
    for event in (change, resolved):
        if event is not None:
            try:
                await broadcast(project_id, event)
            except Exception:
                log.exception("Broadcast failed for conflict %s", conflict_id)
    return resolved


async def state(db: Database, project_id: UUID, conflict_id: UUID) -> ConflictState | None:
    """Still open, or what was decided? None if this project has no such conflict."""
    async with db.connection() as conn:
        return await _state(conn, project_id, conflict_id)


async def _state(conn, project_id: UUID, conflict_id: UUID) -> ConflictState | None:
    row = await conn.fetchrow(
        """SELECT f.path, f.status, f.choice, f.resolved_version, c.hash, m.name
           FROM conflicts f
           LEFT JOIN changes c ON c.project_id = f.project_id AND c.version = f.resolved_version
           LEFT JOIN members m ON m.id = f.resolved_by
           WHERE f.project_id = $1 AND f.id = $2""",
        project_id, conflict_id)
    if row is None:
        return None
    if row["status"] == "open":
        return ConflictState(resolved=None)
    return ConflictState(resolved=ConflictResolved(
        conflict_id=conflict_id, path=row["path"], choice=row["choice"], resolved_by=Person(name=row["name"]),
        version=row["resolved_version"], content_hash=row["hash"]))


# --- HTTP routes ---

router = APIRouter()


@router.get("/projects/{project_id}/conflicts/{conflict_id}")
async def state_route(
    project_id: UUID, conflict_id: UUID, request: Request, member: Member = Depends(project_member)
) -> ConflictState:
    found = await state(request.app.state.db, project_id, conflict_id)
    if found is None:
        raise HTTPException(404, "No such conflict in this project.")
    return found


@router.post("/projects/{project_id}/conflicts/{conflict_id}/resolve")
async def resolve_route(
    project_id: UUID, conflict_id: UUID, decision: ResolveConflict, request: Request,
    member: Member = Depends(project_member),
) -> ConflictResolved:
    app = request.app.state
    return await resolve(app.db, project_id, member, conflict_id, decision, app.hub.broadcast)
