"""Checks who is making each request. See plan/relay_server/auth.md."""

import hashlib
import logging
import secrets
from dataclasses import dataclass
from uuid import UUID

import asyncpg
from fastapi import Depends, HTTPException, Request

from relay_server.db import Database

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Member:
    """One person in one project."""

    id: UUID
    name: str
    project_id: UUID


def hash_token(token: str) -> str:
    # Plain SHA-256 is enough because tokens are long and random, unlike passwords.
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_device_token() -> tuple[str, str]:
    """(token for the laptop, hash for the database). The token itself is never stored."""
    token = secrets.token_urlsafe(32)
    return token, hash_token(token)


async def member_for_token(db: Database, token: str) -> Member | None:
    """Who this token belongs to. For requests, and for the live connection."""
    async with db.connection() as conn:
        row = await conn.fetchrow(
            """SELECT m.id, m.name, m.project_id FROM devices d JOIN members m ON m.id = d.member_id
               WHERE d.token_hash = $1""",
            hash_token(token))
    return Member(row["id"], row["name"], row["project_id"]) if row else None


async def current_member(request: Request) -> Member:
    """Who sent this request, or 401."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _unknown()
    try:
        member = await member_for_token(request.app.state.db, token.strip())
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
        # Not 401: a database problem must never look like a bad token.
        log.exception("Couldn't check a token")
        raise HTTPException(503, "The server can't check who you are right now. Try again soon.") from None
    if member is None:
        raise _unknown()
    return member


async def project_member(project_id: UUID, member: Member = Depends(current_member)) -> Member:
    """Like current_member, but they must also belong to the project in the URL, or 403."""
    if member.project_id != project_id:
        raise HTTPException(403, "You're not a member of this project.")
    return member


def _unknown() -> HTTPException:
    return HTTPException(401, "We don't know you. Join the project again.",
                         headers={"WWW-Authenticate": "Bearer"})
