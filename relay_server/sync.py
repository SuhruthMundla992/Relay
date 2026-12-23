"""Publish and pull: ordered three-way merging into the main version. See planning/plan/relay_server/sync.md.

One writer per project: every publish runs in one transaction that starts with
`SELECT ... FOR UPDATE` on the project's row. A second publish to the same
project waits on that line until the first commits, even across several server
processes, so two changes can never both become version 18.

Order of work for a publish:
1. Cheap checks, outside the lock (membership, path, size, hash, a stored retry).
2. Inside the lock: judge, write the change and its bytes, store the reply.
3. After commit: broadcast. Never announce something that might still roll back.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Awaitable, Callable
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from relay_core.hashing import hash_bytes
from relay_core.ignore import HARD_MAX, in_kept_folder, is_text, off_limits
from relay_core.merge import merge
from relay_core.schemas import (
    Accepted,
    ChangePublished,
    ChangesSince,
    Conflict,
    ConflictOpened,
    ConflictRegion,
    Failed,
    FailReason,
    Person,
    PublishChange,
    PublishResult,
    ServerEvent,
    publish_result,
)
from relay_server import storage, vault
from relay_server.auth import Member, project_member
from relay_server.db import Database

NO_ONE_ELSE = "No one else had changed it."  # a change taken as it is, with nothing to merge

log = logging.getLogger(__name__)

CATCH_UP_LIMIT = 1000  # changes per catch-up reply; a daemon further behind just asks again
MAX_VERSION = 2**31 - 1  # the biggest number a Postgres integer holds

Broadcast = Callable[[UUID, ServerEvent], Awaitable[None]]


# --- The judge: pure, no database. tests/fake_server.py uses it too. ---

@dataclass(frozen=True)
class Accept:
    content: bytes | None  # None: the file is deleted
    merged: bool  # True if it differs from what the publisher sent


@dataclass(frozen=True)
class Clash:
    regions: list[ConflictRegion]


def judge(base: bytes | None, mine: bytes | None, theirs: bytes | None) -> Accept | Clash:
    """Combine your change with main. None means "no file" (never existed, or deleted).

    base: the file at the version you edited from. mine: what you sent.
    theirs: main now, which someone else has changed since your base.
    """
    if mine == theirs:
        return Accept(mine, merged=False)  # already the same (including both deleted)
    if base is None and theirs is None:
        return Accept(mine, merged=False)  # a new file, or re-created after a delete
    if base is None or mine is None or theirs is None:
        return Clash([_whole_file(base, mine, theirs)])  # delete vs edit, or two new files
    if not (_mergeable(base) and _mergeable(mine) and _mergeable(theirs)):
        return Clash([_whole_file(base, mine, theirs)])  # binary: Keep mine / Use theirs
    result = merge(base.decode("utf-8"), mine.decode("utf-8"), theirs.decode("utf-8"))
    if not result.clean:
        return Clash([
            ConflictRegion(start_line=c.line, base=c.base, mine=c.mine, theirs=c.theirs)
            for c in result.conflicts
        ])
    merged = result.text.encode("utf-8")
    return Accept(merged, merged=merged != mine)


def _mergeable(content: bytes) -> bool:
    # is_text only looks for null bytes near the start, and Postgres text can't hold any.
    return b"\x00" not in content and is_text(content)


def _whole_file(base, mine, theirs) -> ConflictRegion:
    return ConflictRegion(start_line=1, base=_show(base), mine=_show(mine), theirs=_show(theirs))


def _show(content: bytes | None) -> str:
    if content is None:
        return "(no file)"
    if not _mergeable(content):
        return f"(binary file, {len(content)} bytes)"
    return content.decode("utf-8")


def valid_path(path: str) -> bool:
    """A relative path inside the project, written with "/", and not in .relay/ or .git/ (however it's spelled)."""
    if not path or len(path) > 1024 or path.startswith("/") or "\\" in path or ":" in path:
        return False
    if not path.isprintable():  # no null bytes, newlines or other invisible characters
        return False
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    return not in_kept_folder(path)


# --- Publish ---

async def publish(
    db: Database, project_id: UUID, member: Member, change: PublishChange, broadcast: Broadcast
) -> PublishResult:
    # 1. Cheap checks, outside the lock, so bad requests never make good ones wait.
    if member.project_id != project_id:
        return _failed(FailReason.NOT_ALLOWED, "You're not a member of this project.")
    if not valid_path(change.path):
        return _failed(FailReason.BAD_PATH, f"{change.path!r} isn't a path inside the project.")
    if off_limits(change.path):  # agent settings and .env files are never shared
        return _failed(FailReason.BAD_PATH, f"{change.path} never syncs: it's personal to each computer.")
    if change.content is not None:
        if len(change.content) > HARD_MAX:
            return _failed(FailReason.TOO_BIG, f"{change.path} is over the size limit.")
        if hash_bytes(change.content) != change.content_hash:
            return _failed(FailReason.BAD_CONTENT, f"{change.path} was damaged on the way; it will be sent again.")
    async with db.connection() as conn:
        stored = await _stored_reply(conn, project_id, change.request_id)
    if stored is not None:
        return stored  # a retry: the same answer, never a second merge

    try:
        # 2. One transaction, holding the project's row lock.
        async with db.transaction() as tx:
            current = await tx.fetchval(
                "SELECT current_version FROM projects WHERE id = $1 FOR UPDATE", project_id)
            if current is None:
                return _failed(FailReason.NOT_ALLOWED, "This project doesn't exist any more.")
            stored = await _stored_reply(tx, project_id, change.request_id)
            if stored is not None:
                return stored  # two copies of the same retry raced; the first one won
            reply, event = await _decide(tx, project_id, member, change, current)
            await tx.execute(
                "INSERT INTO publish_replies (request_id, project_id, reply) VALUES ($1, $2, $3::jsonb)",
                change.request_id, project_id,
                vault.seal_reply(reply.model_dump_json(), project_id, change.request_id))
    except Exception:
        log.exception("Publish failed for %s", change.path)
        return Failed(reason=FailReason.SERVER_ERROR, retryable=True,
                      message="The server had a problem; your change will be sent again.")

    # 3. After commit: tell everyone. A failed broadcast never undoes a committed change;
    #    anyone who missed it catches up with changes_since.
    if event is not None:
        try:
            await broadcast(project_id, event)
        except Exception:
            log.exception("Broadcast failed for %s", change.path)
    return reply


async def _decide(tx, project_id: UUID, member: Member, change: PublishChange, current: int):
    """Inside the lock. Returns (reply, event to broadcast after commit or None)."""
    path = change.path
    if change.base_version is not None and change.base_version > current:
        return _failed(FailReason.UNKNOWN_BASE, f"The server doesn't know version {change.base_version}."), None
    if await tx.fetchval(
        "SELECT 1 FROM conflicts WHERE project_id = $1 AND path = $2 AND status = 'open'", project_id, path
    ):
        return _failed(FailReason.FILE_HELD, f"{path} has an open conflict; it will sync once that's decided."), None

    latest = await tx.fetchrow(
        """SELECT c.version, c.hash, c.author AS author_id, m.name AS author FROM changes c JOIN members m ON m.id = c.author
           WHERE c.project_id = $1 AND c.path = $2 ORDER BY c.version DESC LIMIT 1""",
        project_id, path)

    if latest is None or latest["version"] <= (change.base_version or 0):
        # Nobody else has touched this file since your base: take it as it is.
        return await accept(tx, project_id, member, path, change.content, current,
                             merged=False, summary=NO_ONE_ELSE)

    base = await _content_at(tx, project_id, path, change.base_version)
    theirs = await storage.get(tx, project_id, latest["hash"]) if latest["hash"] else None
    verdict = judge(base, change.content, theirs)

    if isinstance(verdict, Accept):
        others = await tx.fetch(
            """SELECT DISTINCT m.name FROM changes c JOIN members m ON m.id = c.author
               WHERE c.project_id = $1 AND c.path = $2 AND c.version > $3 AND c.author <> $4""",
            project_id, path, change.base_version or 0, member.id)
        names = " and ".join(sorted(r["name"] for r in others)) or "someone"
        summary = f"Merged with {names}'s change." if verdict.merged else "No conflict with the newer version."
        return await accept(tx, project_id, member, path, verdict.content, current,
                             merged=verdict.merged, summary=summary)

    # Keep the whole waiting file, so "keep mine" can use it later.
    held_hash = await storage.put(tx, project_id, change.content) if change.content is not None else None
    conflict_id = await tx.fetchval(
        """INSERT INTO conflicts (project_id, path, live_version, live_author, held_by, base_version,
                                  held_hash, regions)
           VALUES ($1, $2, $3, $4, $5, $6, $7, '[]'::jsonb) RETURNING id""",  # not the lines: they're file contents
        project_id, path, latest["version"], latest["author_id"], member.id, change.base_version, held_hash)
    other = Person(name=latest["author"])
    reply = Conflict(conflict_id=conflict_id, live_version=latest["version"], other=other,
                     regions=verdict.regions, summary=f"You and {other.name} both changed {path}.")
    event = ConflictOpened(conflict_id=conflict_id, path=path, regions=verdict.regions,
                           between=[other, Person(name=member.name)])
    return reply, event


async def accept(tx, project_id, member, path, content, current, merged, summary):
    version = current + 1
    await tx.execute("UPDATE projects SET current_version = $2 WHERE id = $1", project_id, version)
    content_hash = None
    if content is not None:
        content_hash = await storage.put(tx, project_id, content)  # same transaction: no change without its bytes
    kind = "write" if content is not None else "delete"
    await tx.execute(
        """INSERT INTO changes (project_id, version, path, kind, hash, author, summary)
           VALUES ($1, $2, $3, $4, $5, $6, $7)""",
        project_id, version, path, kind, content_hash, member.id, summary)
    from relay_server import feed  # here: feed.py imports claims.py, which imports this file
    await feed.link_change(tx, project_id, version, path, member.id)  # which prompt led to it
    reply = Accepted(version=version, summary=summary, merged_content=content if merged else None)
    event = ChangePublished(version=version, path=path, kind=kind, content_hash=content_hash,
                            author=Person(name=member.name), summary=summary)
    return reply, event


async def _content_at(tx, project_id: UUID, path: str, version: int | None) -> bytes | None:
    """The file's content at a version: its newest change at or before it. None if no file then."""
    if version is None:
        return None
    content_hash = await tx.fetchval(
        """SELECT hash FROM changes WHERE project_id = $1 AND path = $2 AND version <= $3
           ORDER BY version DESC LIMIT 1""",
        project_id, path, version)
    return await storage.get(tx, project_id, content_hash) if content_hash else None


async def _stored_reply(conn, project_id: UUID, request_id: UUID) -> PublishResult | None:
    text = await conn.fetchval(
        "SELECT reply::text FROM publish_replies WHERE request_id = $1 AND project_id = $2",
        request_id, project_id)
    return publish_result.validate_json(vault.open_reply(text, project_id, request_id)) if text else None


def _failed(reason: FailReason, message: str) -> Failed:
    return Failed(reason=reason, retryable=False, message=message)


# --- Catching up and fetching ---

async def changes_since(db: Database, project_id: UUID, member: Member, since: int) -> ChangesSince:
    _require_member(member, project_id)
    async with db.connection() as conn:
        current = await conn.fetchval("SELECT current_version FROM projects WHERE id = $1", project_id)
        rows = await conn.fetch(
            """SELECT c.version, c.path, c.kind, c.hash, c.summary, m.name AS author
               FROM changes c JOIN members m ON m.id = c.author
               WHERE c.project_id = $1 AND c.version > $2 ORDER BY c.version LIMIT $3""",
            project_id, since, CATCH_UP_LIMIT)
    return ChangesSince(current_version=current, changes=[
        ChangePublished(version=r["version"], path=r["path"], kind=r["kind"], content_hash=r["hash"],
                        author=Person(name=r["author"]), summary=r["summary"])
        for r in rows
    ])


async def fetch_blob(db: Database, project_id: UUID, member: Member, content_hash: str) -> bytes | None:
    """The bytes for a hash in this project. Blobs are keyed per project, so this
    can never return another project's file, whatever hash is asked for."""
    _require_member(member, project_id)
    async with db.connection() as conn:
        return await storage.get(conn, project_id, content_hash)


def _require_member(member: Member, project_id: UUID) -> None:
    if member.project_id != project_id:
        raise HTTPException(status_code=403, detail="You're not a member of this project.")


# --- HTTP routes ---

router = APIRouter()


@router.post("/projects/{project_id}/publish")
async def publish_route(
    project_id: UUID, change: PublishChange, request: Request, member: Member = Depends(project_member)
) -> PublishResult:
    state = request.app.state
    return await publish(state.db, project_id, member, change, state.hub.broadcast)


@router.get("/projects/{project_id}/changes")
async def changes_route(
    project_id: UUID, request: Request, since: int = Query(0, ge=0, le=MAX_VERSION), member: Member = Depends(project_member)
) -> ChangesSince:
    return await changes_since(request.app.state.db, project_id, member, since)


@router.get("/projects/{project_id}/blobs/{content_hash}")
async def blob_route(
    project_id: UUID, content_hash: str, request: Request, member: Member = Depends(project_member)
) -> Response:
    data = await fetch_blob(request.app.state.db, project_id, member, content_hash)
    if data is None:
        raise HTTPException(status_code=404, detail="No such file in this project.")
    return Response(content=data, media_type="application/octet-stream")
