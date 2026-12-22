"""Create a project, join one, and list its files. See planning/plan/relay_server/projects.md.

Creating and joining with a plain code is only for our own testing (dev_mode).
Google sign-in and the owner's approval replace it before anyone else uses Relay.
"""

from __future__ import annotations

import secrets
import time
from collections import deque
from typing import Callable
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Request

from relay_core.schemas import FileEntry, FileList, JoinRequest, Person, ProjectCreate, ProjectInfo, ProjectJoined
from relay_server.auth import Member, new_device_token, project_member
from relay_server.db import Database

CODE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I, so it's easy to read out
CODE_LENGTH = 6
NAME_LIMIT = 50
WRONG_CODES = 8  # this many wrong codes...
WRONG_WINDOW = 60.0  # ...within this many seconds, and joining pauses


class WrongCode(Exception):
    """No project has this code."""


class CodeGuard:
    """Pauses joining after too many wrong codes.

    Counts everyone together: without accounts the server can't tell people apart.
    Sign-in will make it one count per account.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._wrong: deque[float] = deque()

    def start(self) -> None:
        """Count a try before looking up its code, so many at the same moment can't slip past."""
        now = self._clock()
        while self._wrong and now - self._wrong[0] >= WRONG_WINDOW:
            self._wrong.popleft()
        if len(self._wrong) >= WRONG_CODES:
            wait = int(WRONG_WINDOW - (now - self._wrong[0])) + 1
            raise HTTPException(429, f"Too many wrong codes. Try again in {wait} seconds.",
                                headers={"Retry-After": str(wait)})
        self._wrong.append(now)

    def not_wrong(self) -> None:
        """That try wasn't a wrong code after all: don't count it."""
        if self._wrong:
            self._wrong.pop()


# --- Create and join ---

async def create(db: Database, request: ProjectCreate, owner: UUID | None = None) -> ProjectJoined:
    """A new project. `owner`: the signed-in account that makes it (None for plain codes in dev_mode)."""
    name, your_name = clean(request.name), clean(request.your_name)
    for _ in range(5):
        code = "".join(secrets.choice(CODE_LETTERS) for _ in range(CODE_LENGTH))
        try:
            async with db.transaction() as tx:
                if owner is None:  # the same SQL as before accounts, so dev_mode works without 002
                    project_id = await tx.fetchval(
                        "INSERT INTO projects (name, code) VALUES ($1, $2) RETURNING id", name, code)
                else:
                    project_id = await tx.fetchval(
                        "INSERT INTO projects (name, code, owner) VALUES ($1, $2, $3) RETURNING id", name, code, owner)
                member_id = await add_member(tx, project_id, your_name, owner)
                token = await add_device(tx, member_id)
        except asyncpg.UniqueViolationError:
            continue  # that code is taken: try another
        return ProjectJoined(project_id=project_id, code=code, device_token=token, version=0)
    raise HTTPException(503, "Couldn't make a join code. Try again.")


async def join(db: Database, request: JoinRequest, guard: CodeGuard) -> ProjectJoined:
    code, your_name = request.code.strip().upper(), clean(request.your_name)
    guard.start()
    try:
        joined = await _join(db, code, your_name)
    except WrongCode:
        raise HTTPException(404, "No project has that code.") from None
    except BaseException:
        guard.not_wrong()  # a server problem, not a wrong guess
        raise
    guard.not_wrong()
    return joined


async def _join(db: Database, code: str, your_name: str) -> ProjectJoined:
    async with db.transaction() as tx:
        # Lock the project, so two people joining at once can't both become "Alex".
        project = None
        if len(code) == CODE_LENGTH and all(letter in CODE_LETTERS for letter in code):
            project = await tx.fetchrow("SELECT id, current_version FROM projects WHERE code = $1 FOR UPDATE", code)
        if project is None:
            raise WrongCode
        token = await add_device(tx, await add_member(tx, project["id"], your_name))
    return ProjectJoined(project_id=project["id"], code=code, device_token=token, version=project["current_version"])


async def add_member(tx, project_id: UUID, your_name: str, account_id: UUID | None = None) -> UUID:
    """Add the person, with a free name. `account_id`: who they are, if they signed in."""
    taken = {r["name"].casefold() for r in
             await tx.fetch("SELECT name FROM members WHERE project_id = $1", project_id)}
    name = _free_name(your_name, taken)
    if account_id is None:
        return await tx.fetchval("INSERT INTO members (project_id, name) VALUES ($1, $2) RETURNING id",
                                 project_id, name)
    return await tx.fetchval("INSERT INTO members (project_id, name, account_id) VALUES ($1, $2, $3) RETURNING id",
                             project_id, name, account_id)


async def add_device(tx, member_id: UUID) -> str:
    """Add a laptop for the member. Returns its token, which is never stored."""
    token, token_hash = new_device_token()
    await tx.execute("INSERT INTO devices (member_id, token_hash) VALUES ($1, $2)", member_id, token_hash)
    return token


def _free_name(name: str, taken: set[str]) -> str:
    """The name, or "Alex(2)", "Alex(3)"... if it's taken. Capitals don't make it different."""
    found, number = name, 1
    while found.casefold() in taken:
        number += 1
        ending = f"({number})"
        found = name[: NAME_LIMIT - len(ending)] + ending
    return found


def clean(name: str) -> str:
    name = name.strip()
    if not name or not name.isprintable():  # nothing invisible, like a null byte or a newline
        raise HTTPException(422, "That name can't be used.")
    return name


# --- Looking at a project ---

async def info(db: Database, project_id: UUID) -> ProjectInfo:
    async with db.connection() as conn:
        project = await conn.fetchrow("SELECT * FROM projects WHERE id = $1", project_id)
        if project is None:
            raise HTTPException(404, "This project doesn't exist any more.")
        members = await conn.fetch(
            "SELECT name FROM members WHERE project_id = $1 AND removed_at IS NULL ORDER BY joined_at, name",
            project_id)
    return ProjectInfo(id=project_id, name=project["name"], code=project["code"],
                       version=project["current_version"], members=[Person(name=m["name"]) for m in members])


async def files(db: Database, project_id: UUID) -> FileList:
    """Every file at one version, so a new laptop knows what to download."""
    async with db.connection() as conn:
        version = await conn.fetchval("SELECT current_version FROM projects WHERE id = $1", project_id)
        if version is None:
            raise HTTPException(404, "This project doesn't exist any more.")
        # Only changes up to that version, in case someone publishes between the two queries.
        rows = await conn.fetch(
            """SELECT newest.path, newest.hash, b.size
               FROM (SELECT DISTINCT ON (path) path, hash FROM changes
                     WHERE project_id = $1 AND version <= $2 ORDER BY path, version DESC) newest
               JOIN blobs b ON b.project_id = $1 AND b.hash = newest.hash  -- a deleted file has no hash
               ORDER BY newest.path""",
            project_id, version)
    return FileList(version=version, files=[FileEntry(path=r["path"], hash=r["hash"], size=r["size"]) for r in rows])


# --- HTTP routes ---

router = APIRouter()
_guard = CodeGuard()


def _dev_mode(request: Request) -> None:
    if not request.app.state.settings.dev_mode:
        raise HTTPException(403, "Creating and joining with a code is turned off.")


def code_guard() -> CodeGuard:
    return _guard


@router.post("/projects", dependencies=[Depends(_dev_mode)])
async def create_route(body: ProjectCreate, request: Request) -> ProjectJoined:
    return await create(request.app.state.db, body)


@router.post("/join", dependencies=[Depends(_dev_mode)])
async def join_route(body: JoinRequest, request: Request, guard: CodeGuard = Depends(code_guard)) -> ProjectJoined:
    return await join(request.app.state.db, body, guard)


@router.get("/projects/{project_id}")
async def info_route(project_id: UUID, request: Request, member: Member = Depends(project_member)) -> ProjectInfo:
    return await info(request.app.state.db, project_id)


@router.get("/projects/{project_id}/files")
async def files_route(project_id: UUID, request: Request, member: Member = Depends(project_member)) -> FileList:
    return await files(request.app.state.db, project_id)
