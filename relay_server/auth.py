"""Checks who is making each request. See planning/plan/relay_server/auth.md."""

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
    device_id: UUID | None = None  # the laptop the request came from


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
            """SELECT m.id, m.name, m.project_id, d.id AS device_id FROM devices d JOIN members m ON m.id = d.member_id
               WHERE d.token_hash = $1 AND m.removed_at IS NULL""",
            hash_token(token))
    return Member(row["id"], row["name"], row["project_id"], row["device_id"]) if row else None


async def current_member(request: Request) -> Member:
    """Who sent this request, or 401."""
    token = bearer_token(request)
    if token is None:
        raise _unknown()
    try:
        member = await member_for_token(request.app.state.db, token)
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
        # Not 401: a database problem must never look like a bad token.
        log.exception("Couldn't check a token")
        raise HTTPException(503, "The server can't check who you are right now. Try again soon.") from None
    if member is None:
        raise _unknown()
    return member


def bearer_token(request: Request) -> str | None:
    """The token in "Authorization: Bearer <token>", or None."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


# --- Accounts (Google sign-in): a second kind of token, for the account rather than one project ---

@dataclass(frozen=True)
class SignedInAccount:
    id: UUID
    email: str
    name: str


async def account_for_token(db: Database, token: str) -> SignedInAccount | None:
    async with db.connection() as conn:
        row = await conn.fetchrow(
            """SELECT a.id, a.email, a.name FROM account_tokens t JOIN accounts a ON a.id = t.account_id
               WHERE t.token_hash = $1""",
            hash_token(token))
    return SignedInAccount(row["id"], row["email"], row["name"]) if row else None


async def current_account(request: Request) -> SignedInAccount:
    """Who is signed in on the computer sending this, or 401."""
    token = bearer_token(request)
    if token is None:
        raise _signed_out()
    try:
        account = await account_for_token(request.app.state.db, token)
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
        log.exception("Couldn't check an account token")
        raise HTTPException(503, "The server can't check who you are right now. Try again soon.") from None
    if account is None:
        raise _signed_out()
    return account


def _signed_out() -> HTTPException:
    return HTTPException(401, "You're signed out. Sign in with Google again.", headers={"WWW-Authenticate": "Bearer"})


async def project_member(project_id: UUID, member: Member = Depends(current_member)) -> Member:
    """Like current_member, but they must also belong to the project in the URL, or 403."""
    if member.project_id != project_id:
        raise HTTPException(403, "You're not a member of this project.")
    return member


def _unknown() -> HTTPException:
    return HTTPException(401, "We don't know you. Join the project again.",
                         headers={"WWW-Authenticate": "Bearer"})
