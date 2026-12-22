"""Google sign-in (through Supabase), owned projects, and asking to join. See planning/plan/relay_server/accounts.md.

Signing in: the laptop does the Google sign-in with Supabase and sends us
Supabase's access token. We ask Supabase who it belongs to (so a token we
didn't check never counts), keep an `accounts` row, and give the computer an
account token. Only its hash is stored, like device tokens.

Joining: a join code only asks. The project's owner accepts or declines, and
only then does the asker's laptop get a device token for the project.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from relay_core.schemas import (
    Account,
    AccountProject,
    Asking,
    DecideRequest,
    JoinAnswer,
    JoinRequest,
    Me,
    ProjectCreate,
    ProjectJoined,
    RequestDecided,
    SignedIn,
    SignIn,
    SignInSetup,
)
from relay_server import limits, projects
from relay_server.auth import SignedInAccount, bearer_token, current_account, hash_token, new_device_token
from relay_server.config import Settings
from relay_server.db import Database
from relay_server.projects import CODE_LENGTH, CODE_LETTERS, CodeGuard, add_device, add_member, clean

log = logging.getLogger(__name__)

SUPABASE_TIMEOUT = 10.0
NAME_LIMIT = 100


@dataclass(frozen=True)
class Identity:
    """Who Supabase says signed in."""

    auth_id: str
    email: str
    name: str


# --- Asking Supabase who signed in ---

async def supabase_user(settings: Settings, access_token: str) -> Identity | None:
    """Supabase's answer for this access token, or None if it isn't a Google sign-in it made.

    Asking Supabase (rather than reading the token ourselves) works whichever way the
    project signs its tokens, and catches tokens Supabase has since revoked.
    """
    try:
        async with httpx.AsyncClient(timeout=SUPABASE_TIMEOUT, follow_redirects=False) as client:
            reply = await client.get(f"{settings.supabase_url}/auth/v1/user", headers={
                "apikey": settings.supabase_anon_key, "Authorization": f"Bearer {access_token}"})
    except httpx.HTTPError:
        log.exception("Couldn't reach Supabase to check a sign-in")
        raise HTTPException(503, "Google sign-in can't be checked right now. Try again soon.") from None
    if 400 <= reply.status_code < 500:
        return None  # expired, made up, or for another Supabase project
    if reply.status_code != 200:
        raise HTTPException(503, "Google sign-in can't be checked right now. Try again soon.")
    return identity_from(reply.json())


def identity_from(user: dict) -> Identity | None:
    """Supabase's user record -> Identity. Only Google accounts with an email count."""
    app_meta = user.get("app_metadata") or {}
    providers = app_meta.get("providers") or [app_meta.get("provider")]
    email = (user.get("email") or "").strip()
    if "google" not in providers or not email or not user.get("id"):
        return None
    meta = user.get("user_metadata") or {}
    name = (meta.get("full_name") or meta.get("name") or email.split("@")[0]).strip()
    return Identity(auth_id=str(user["id"]), email=email, name=name[:NAME_LIMIT] or email[:NAME_LIMIT])


# --- Signing in and out ---

async def sign_in(db: Database, who: Identity) -> SignedIn:
    token, token_hash = new_device_token()
    async with db.transaction() as tx:
        account_id = await tx.fetchval(
            """INSERT INTO accounts (auth_id, email, name) VALUES ($1, $2, $3)
               ON CONFLICT (auth_id) DO UPDATE SET email = EXCLUDED.email, name = EXCLUDED.name
               RETURNING id""",
            who.auth_id, who.email, who.name)
        await tx.execute("INSERT INTO account_tokens (account_id, token_hash) VALUES ($1, $2)", account_id, token_hash)
    return SignedIn(account_token=token, account=Account(email=who.email, name=who.name))


async def sign_out(db: Database, token: str) -> None:
    async with db.connection() as conn:
        await conn.execute("DELETE FROM account_tokens WHERE token_hash = $1", hash_token(token))


async def me(db: Database, account: SignedInAccount) -> Me:
    async with db.connection() as conn:
        mine = await conn.fetch(
            """SELECT p.id, p.name, p.code, p.owner IS NOT DISTINCT FROM $1 AS owner
               FROM members m JOIN projects p ON p.id = m.project_id
               WHERE m.account_id = $1 AND m.removed_at IS NULL ORDER BY p.created_at""",
            account.id)
        asking = await conn.fetch(
            """SELECT r.id, r.project_id, p.name AS project_name, r.name, a.email
               FROM join_requests r JOIN projects p ON p.id = r.project_id JOIN accounts a ON a.id = r.account_id
               WHERE p.owner = $1 AND r.status = 'waiting' ORDER BY r.created_at""",
            account.id)
    return Me(
        account=Account(email=account.email, name=account.name),
        projects=[AccountProject(id=r["id"], name=r["name"], code=r["code"], owner=r["owner"]) for r in mine],
        asking=[Asking(request_id=r["id"], project_id=r["project_id"], project_name=r["project_name"],
                       name=r["name"], email=r["email"]) for r in asking])


# --- Asking to join, and the owner's answer ---

class Guards:
    """One wrong-code count per account, so one person guessing never locks out everyone else."""

    def __init__(self) -> None:
        self._guards: dict[UUID, CodeGuard] = {}

    def __call__(self, account_id: UUID) -> CodeGuard:
        return self._guards.setdefault(account_id, CodeGuard())


async def ask_to_join(db: Database, account: SignedInAccount, request: JoinRequest, guard: CodeGuard) -> JoinAnswer:
    code, your_name = request.code.strip().upper(), clean(request.your_name)
    guard.start()
    try:
        answer = await _ask(db, account, code, your_name)
    except BaseException as e:
        if not (isinstance(e, HTTPException) and e.status_code == 404):
            guard.not_wrong()  # only a wrong code counts
        raise
    guard.not_wrong()
    return answer


async def _ask(db: Database, account: SignedInAccount, code: str, your_name: str) -> JoinAnswer:
    async with db.transaction() as tx:
        project = None
        if len(code) == CODE_LENGTH and all(letter in CODE_LETTERS for letter in code):
            project = await tx.fetchrow(
                "SELECT id, code, owner, current_version FROM projects WHERE code = $1 FOR UPDATE", code)
        if project is None:
            raise HTTPException(404, "No project has that code.")
        member_id = await tx.fetchval(  # a removed member has to ask again, like anyone new
            "SELECT id FROM members WHERE project_id = $1 AND account_id = $2 AND removed_at IS NULL",
            project["id"], account.id)
        if member_id is not None:
            # Already in it (say, from another laptop): the same person, with another laptop.
            token = await add_device(tx, member_id)
            return JoinAnswer(status="joined", joined=ProjectJoined(
                project_id=project["id"], code=project["code"], device_token=token, version=project["current_version"]))
        if project["owner"] is None:
            raise HTTPException(409, "This project was made without sign-in, so nobody can accept you. "
                                     "Ask its maker to create it again while signed in.")
        request_id = await tx.fetchval(
            """INSERT INTO join_requests (project_id, account_id, name) VALUES ($1, $2, $3)
               ON CONFLICT (project_id, account_id) WHERE status = 'waiting' DO NOTHING RETURNING id""",
            project["id"], account.id, your_name)
        if request_id is None:  # already waiting: the same request
            request_id = await tx.fetchval(
                "SELECT id FROM join_requests WHERE project_id = $1 AND account_id = $2 AND status = 'waiting'",
                project["id"], account.id)
    return JoinAnswer(status="waiting", request_id=request_id)


async def join_status(db: Database, account: SignedInAccount, request_id: UUID) -> JoinAnswer:
    """The asker checks on their request. Once it's accepted, each check gives this laptop a token."""
    async with db.transaction() as tx:
        row = await tx.fetchrow(
            """SELECT r.status, r.member_id, p.id AS project_id, p.code, p.current_version,
                      m.removed_at IS NOT NULL AS removed
               FROM join_requests r JOIN projects p ON p.id = r.project_id
               LEFT JOIN members m ON m.id = r.member_id
               WHERE r.id = $1 AND r.account_id = $2""",
            request_id, account.id)
        if row is None:
            raise HTTPException(404, "There's no such request to join.")
        if row["status"] == "approved" and row["removed"]:
            # Let in once, removed since: an old yes never brings anyone back. They ask again.
            return JoinAnswer(status="declined", request_id=request_id)
        if row["status"] != "approved":
            return JoinAnswer(status=row["status"], request_id=request_id)
        token = await add_device(tx, row["member_id"])
    return JoinAnswer(status="joined", request_id=request_id, joined=ProjectJoined(
        project_id=row["project_id"], code=row["code"], device_token=token, version=row["current_version"]))


async def decide(db: Database, account: SignedInAccount, request_id: UUID, decision: DecideRequest) -> RequestDecided:
    async with db.transaction() as tx:
        project_id = await tx.fetchval("SELECT project_id FROM join_requests WHERE id = $1", request_id)
        if project_id is None:
            raise HTTPException(404, "There's no such request to join.")
        # The project's lock, so two decisions (or a decision and a join) take turns.
        owner = await tx.fetchval("SELECT owner FROM projects WHERE id = $1 FOR UPDATE", project_id)
        if owner != account.id:
            raise HTTPException(403, "Only the project's owner can accept or decline people.")
        request = await tx.fetchrow("SELECT account_id, name, status FROM join_requests WHERE id = $1", request_id)
        if request["status"] != "waiting":
            return RequestDecided(status=request["status"])  # someone was first: that answer stands
        if not decision.approve:
            await tx.execute("UPDATE join_requests SET status = 'declined', decided_at = now() WHERE id = $1",
                             request_id)
            return RequestDecided(status="declined")
        member_id = await tx.fetchval(
            "SELECT id FROM members WHERE project_id = $1 AND account_id = $2", project_id, request["account_id"])
        if member_id is None:
            member_id = await add_member(tx, project_id, request["name"], request["account_id"])
        else:  # someone removed earlier, let back in: the same member, so their past work stays theirs
            await tx.execute("UPDATE members SET removed_at = NULL WHERE id = $1", member_id)
        await tx.execute(
            "UPDATE join_requests SET status = 'approved', member_id = $2, decided_at = now() WHERE id = $1",
            request_id, member_id)
    return RequestDecided(status="approved")


# --- HTTP routes ---

router = APIRouter()


def _google(request: Request) -> Settings:
    settings = request.app.state.settings
    if not settings.google_sign_in:
        raise HTTPException(404, "Google sign-in isn't set up on this server.")
    return settings


def code_guards(request: Request) -> Guards:
    """One set per server (main.py makes it), so each test's server starts with clean counts."""
    return request.app.state.code_guards


@router.get("/sign-in")
async def sign_in_setup_route(request: Request) -> SignInSetup:
    settings = request.app.state.settings
    if not settings.google_sign_in:
        return SignInSetup(google=False)
    return SignInSetup(google=True, supabase_url=settings.supabase_url, anon_key=settings.supabase_anon_key)


def _not_too_often(request: Request) -> None:
    """Each sign-in makes the server ask Supabase, so one address can't make it ask without end."""
    request.app.state.sign_in_limit.check(limits.address(request))


@router.post("/sign-in", dependencies=[Depends(_not_too_often)])
async def sign_in_route(body: SignIn, request: Request, settings: Settings = Depends(_google)) -> SignedIn:
    who = await request.app.state.check_sign_in(body.access_token)
    if who is None:
        raise HTTPException(401, "That Google sign-in didn't work. Try signing in again.")
    return await sign_in(request.app.state.db, who)


@router.post("/sign-out")
async def sign_out_route(request: Request, account: SignedInAccount = Depends(current_account)) -> dict:
    await sign_out(request.app.state.db, bearer_token(request))
    return {"ok": True}


@router.get("/me")
async def me_route(request: Request, account: SignedInAccount = Depends(current_account)) -> Me:
    return await me(request.app.state.db, account)


@router.post("/account/projects")
async def create_route(body: ProjectCreate, request: Request,
                       account: SignedInAccount = Depends(current_account)) -> ProjectJoined:
    return await projects.create(request.app.state.db, body, owner=account.id)


@router.post("/account/join")
async def ask_route(body: JoinRequest, request: Request, account: SignedInAccount = Depends(current_account),
                    guards: Guards = Depends(code_guards)) -> JoinAnswer:
    return await ask_to_join(request.app.state.db, account, body, guards(account.id))


@router.get("/account/join/{request_id}")
async def join_status_route(request_id: UUID, request: Request,
                            account: SignedInAccount = Depends(current_account)) -> JoinAnswer:
    return await join_status(request.app.state.db, account, request_id)


@router.post("/account/requests/{request_id}")
async def decide_route(request_id: UUID, body: DecideRequest, request: Request,
                       account: SignedInAccount = Depends(current_account)) -> RequestDecided:
    # Not under /projects/{project_id}: those routes are for members' laptops (project_member).
    return await decide(request.app.state.db, account, request_id, body)

