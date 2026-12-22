"""File history, snapshots and restores. See history.md and planning/plan/shared_context.md
("File history, snapshots and restores").

Relay already keeps everything: `changes` lists every change ever synced, and `blobs`
holds every version's content. Neither is ever changed or deleted. So:

- **Looking back is only reading:** a file's history, or a file or the whole project as of
  a moment (a snapshot). Nothing changes and nobody approves.
- **Restoring puts old content back on everyone's copy,** so it starts as a request. The
  preview says what goes back and whose later work it would undo; the people whose OK is
  needed (the project's `restore_approval`) answer; then the old content is published as
  NEW versions. History is never rewritten, so a restore can itself be undone.

The protections, from the plan's risks table:
- whose later work is undone: named in the preview, and the rule's people approve first;
- unsaved edits on laptops: a restore is a normal change, so syncing merges it or pauses the file;
- files Relay doesn't keep (.env, node_modules): never in history, so never touched;
- files made since the moment: kept, unless the person asks to delete them;
- files another person's agent holds, or with an open conflict: left alone;
- a file that changes while the request waits: the request is cancelled, so nobody approves
  undoing work they never saw.

A restore that only undoes the asker's own work needs nobody else's OK.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import ValidationError

from relay_core.schemas import (
    FileHistory,
    FileVersion,
    Moment,
    RestoreAnswer,
    RestoreFile,
    RestoreList,
    RestoreRequest,
    RestoreState,
    RestoreVote,
    Snapshot,
    SnapshotFile,
)
from relay_server import claims, sessions, storage, sync
from relay_server.auth import Member, project_member
from relay_server.db import Database

HISTORY_LIMIT = 200  # versions of one file shown at most
LIST_LIMIT = 30  # restores listed at most (waiting ones first)
SUMMARY_MAX = 200


# --- Moments: "version 120", a date and time, before prompt #52, before task #14 ---

async def resolve(conn, project_id: UUID, moment: Moment) -> tuple[int, str]:
    """The project version a moment means, and the moment in words."""
    current = await conn.fetchval("SELECT current_version FROM projects WHERE id = $1", project_id)
    if current is None:
        raise HTTPException(404, "This project doesn't exist any more.")
    if moment.version is not None:
        if moment.version > current:
            raise HTTPException(422, f"This project is only at version {current}.")
        return moment.version, f"version {moment.version}"
    if moment.time is not None:
        version = await conn.fetchval(
            "SELECT coalesce(max(version), 0) FROM changes WHERE project_id = $1 AND created_at <= $2",
            project_id, moment.time)
        return version, f"{moment.time.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC"
    if moment.before_prompt is not None:
        at = await conn.fetchval("SELECT created_at FROM prompts WHERE project_id = $1 AND number = $2",
                                 project_id, moment.before_prompt)
        if at is None:
            raise HTTPException(404, f"There's no prompt #{moment.before_prompt} in this project.")
        return await _before(conn, project_id, at), f"before prompt #{moment.before_prompt}"
    task = await _task(conn, project_id, moment.before_task)
    return await _before(conn, project_id, task["created_at"]), f"before task #{moment.before_task}"


async def _before(conn, project_id: UUID, at: datetime) -> int:
    """The project's version just before this time (the server's clock, like every change)."""
    return await conn.fetchval(
        "SELECT coalesce(max(version), 0) FROM changes WHERE project_id = $1 AND created_at < $2", project_id, at)


async def _task(conn, project_id: UUID, number: int):
    row = await conn.fetchrow("SELECT id, kind, created_at FROM notes WHERE project_id = $1 AND number = $2",
                              project_id, number)
    if row is None:
        raise HTTPException(404, f"There's no note #{number} in this project.")
    if row["kind"] != "task":
        raise HTTPException(422, f"#{number} is a {row['kind']}, not a task.")
    return row


def moment_from(version: int | None, time: datetime | None, before_prompt: int | None,
                before_task: int | None) -> Moment:
    """A moment from query parameters, or a plain 422."""
    try:
        return Moment(version=version, time=time, before_prompt=before_prompt, before_task=before_task)
    except ValidationError as e:
        raise HTTPException(422, f"Say which moment: {e.errors()[0]['msg']}") from None


# --- Looking back: only reading ---

def _shown(summary: str) -> str:
    """A change's summary, as history shows it. "No one else had changed it" answers the person who
    just saved; beside every version in a list it read as "nobody changed this file" (Dec 20 test)."""
    return "saved without a conflict" if summary == sync.NO_ONE_ELSE else summary


async def file_history(db: Database, member: Member, path: str, limit: int = HISTORY_LIMIT) -> FileHistory:
    path = _path(path)
    async with db.connection() as conn:
        rows = await conn.fetch(
            """SELECT c.version, c.kind, c.hash, b.size, m.name, c.summary, c.created_at,
                      (SELECT min(p.number) FROM prompt_links l JOIN prompts p ON p.id = l.prompt_id
                       WHERE l.project_id = c.project_id AND l.to_version = c.version) AS prompt
               FROM changes c JOIN members m ON m.id = c.author
               LEFT JOIN blobs b ON b.project_id = c.project_id AND b.hash = c.hash
               WHERE c.project_id = $1 AND c.path = $2 ORDER BY c.version DESC LIMIT $3""",
            member.project_id, path, limit + 1)
    if not rows:
        raise HTTPException(404, f"{path} has no history: it was never synced.")
    return FileHistory(path=path, more=len(rows) > limit, versions=[
        FileVersion(version=r["version"], kind=r["kind"], hash=r["hash"], size=r["size"], author=r["name"],
                    summary=_shown(r["summary"]), at=r["created_at"], prompt=r["prompt"])
        for r in rows[:limit]])


async def snapshot(db: Database, member: Member, moment: Moment, path: str | None = None) -> Snapshot:
    """Every file as it was at the moment (or just `path`). Each one's content: GET /blobs/{hash}."""
    path = _path(path) if path is not None else None
    async with db.connection() as conn:
        at, label = await resolve(conn, member.project_id, moment)
        rows = await conn.fetch(
            """SELECT DISTINCT ON (c.path) c.path, c.version, c.kind, c.hash, b.size, m.name, c.created_at
               FROM changes c JOIN members m ON m.id = c.author
               LEFT JOIN blobs b ON b.project_id = c.project_id AND b.hash = c.hash
               WHERE c.project_id = $1 AND c.version <= $2 AND ($3::text IS NULL OR c.path = $3)
               ORDER BY c.path, c.version DESC""",
            member.project_id, at, path)
    return Snapshot(moment=label, at_version=at, files=[
        SnapshotFile(path=r["path"], hash=r["hash"], size=r["size"], version=r["version"], author=r["name"],
                     at=r["created_at"])
        for r in rows if r["kind"] == "write"])


# --- Restoring: working out what it would do ---

@dataclass
class _File:
    path: str
    action: str
    to_hash: str | None = None
    to_version: int | None = None
    live_version: int | None = None
    undoes: list[UUID] = field(default_factory=list)
    note: str = ""


@dataclass
class _Plan:
    scope: str
    moment: str
    at_version: int
    files: list[_File]


async def _plan(conn, member: Member, body: RestoreRequest) -> _Plan:
    """What the restore would do to each file. Reads only."""
    scope, project_id = body.scope, member.project_id
    if scope.prompt is not None or scope.task is not None:
        if body.moment is not None:
            raise HTTPException(422, "Undoing a prompt or a task puts each file back to just before it: "
                                     "leave out the moment.")
    elif body.moment is None:
        raise HTTPException(422, "Say which moment to restore to: a version, a time, or before a prompt or task.")

    if scope.files or scope.project:
        at, label = await resolve(conn, project_id, body.moment)
        if scope.files:
            paths = list(dict.fromkeys(_path(p) for p in scope.files))
        else:
            paths = [r["path"] for r in await conn.fetch(
                "SELECT DISTINCT path FROM changes WHERE project_id = $1", project_id)]
        targets = {p: at for p in paths}
        kind = "files" if scope.files else "project"
    elif scope.prompt is not None:
        prompt = await conn.fetchrow("SELECT id, created_at FROM prompts WHERE project_id = $1 AND number = $2",
                                     project_id, scope.prompt)
        if prompt is None:
            raise HTTPException(404, f"There's no prompt #{scope.prompt} in this project.")
        rows = await conn.fetch(
            """SELECT c.path, min(c.version) AS first FROM prompt_links l
               JOIN changes c ON c.project_id = l.project_id AND c.version = l.to_version
               WHERE l.prompt_id = $1 AND l.kind = 'changed' GROUP BY c.path""", prompt["id"])
        if not rows:
            raise HTTPException(422, f"Prompt #{scope.prompt} didn't change any synced files, so there's "
                                     "nothing to undo.")
        targets = {r["path"]: r["first"] - 1 for r in rows}  # each file just before the prompt's first change to it
        at, label, kind = await _before(conn, project_id, prompt["created_at"]), f"before prompt #{scope.prompt}", "prompt"
    else:
        task = await _task(conn, project_id, scope.task)
        rows = await conn.fetch(
            """SELECT path, min(version) AS first FROM (
                   -- changes its claimer synced to the files claimed for it, while they were claimed
                   SELECT ch.path, ch.version FROM claims cl JOIN sessions s ON s.id = cl.session_id
                   JOIN changes ch ON ch.project_id = cl.project_id AND ch.path = cl.target
                        AND ch.author = s.member_id AND ch.created_at >= cl.claimed_at
                        AND (cl.released_at IS NULL OR ch.created_at <= cl.released_at)
                   WHERE cl.task_id = $1
                   UNION
                   -- changes from prompts that worked on it
                   SELECT ch.path, ch.version FROM prompt_links t
                   JOIN prompt_links l ON l.prompt_id = t.prompt_id AND l.kind = 'changed'
                   JOIN changes ch ON ch.project_id = l.project_id AND ch.version = l.to_version
                   WHERE t.kind = 'task' AND t.to_note = $1) AS done
               GROUP BY path""", task["id"])
        if not rows:
            raise HTTPException(422, f"Task #{scope.task} didn't change any synced files, so there's "
                                     "nothing to undo.")
        targets = {r["path"]: r["first"] - 1 for r in rows}
        at, label, kind = await _before(conn, project_id, task["created_at"]), f"before task #{scope.task}", "task"

    held = await _held_by_others(conn, member)
    conflicted = {r["path"] for r in await conn.fetch(
        "SELECT path FROM conflicts WHERE project_id = $1 AND status = 'open'", project_id)}
    files = []
    for path, target in sorted(targets.items()):
        then = await conn.fetchrow(
            """SELECT version, hash FROM changes WHERE project_id = $1 AND path = $2 AND version <= $3
               ORDER BY version DESC LIMIT 1""", project_id, path, target)
        live = await conn.fetchrow(
            "SELECT version, hash FROM changes WHERE project_id = $1 AND path = $2 ORDER BY version DESC LIMIT 1",
            project_id, path)
        then_hash = then["hash"] if then else None
        live_hash = live["hash"] if live else None
        if then_hash == live_hash:
            continue  # already as it was then
        undoes = [r["author"] for r in await conn.fetch(
            """SELECT DISTINCT author FROM changes WHERE project_id = $1 AND path = $2 AND version > $3
                 AND author <> $4""", project_id, path, target, member.id)]
        f = _File(path=path, action="restore", to_hash=then_hash, to_version=then["version"] if then_hash else None,
                  live_version=live["version"] if live else None, undoes=undoes)
        if then_hash is None and not body.delete_new:
            f.action, f.undoes, f.note = "keep_new", [], "made since then: kept"
        elif path in held:
            f.action, f.note = "skip_claimed", f"held by {held[path]}"
        elif path in conflicted:
            f.action, f.note = "skip_conflict", "has an open conflict: decide that first"
        files.append(f)
    return _Plan(scope=kind, moment=label, at_version=at, files=files)


async def _held_by_others(conn, member: Member) -> dict[str, str]:
    """Files other people's agents hold right now: "Sam's Claude Code for #14"."""
    rows = await conn.fetch(
        f"""SELECT c.target, m.name, s.agent, t.number FROM claims c
            JOIN sessions s ON s.id = c.session_id JOIN members m ON m.id = s.member_id
            LEFT JOIN notes t ON t.id = c.task_id
            WHERE c.project_id = $1 AND s.member_id <> $2 AND {claims.active('$3', '$4')}""",
        member.project_id, member.id, sessions.OFFLINE_AFTER, claims.IDLE_AFTER)
    return {r["target"]: f"{r['name']}'s {r['agent']}" + (f" for #{r['number']}" if r["number"] else "")
            for r in rows}


async def _voters(conn, member: Member, undone: set[UUID]) -> tuple[str, list[UUID]]:
    """Whose OK a restore needs: (the rule used, their member ids). Only your own work: nobody's."""
    if not undone:
        return "none", []
    project = await conn.fetchrow("SELECT owner, restore_approval FROM projects WHERE id = $1", member.project_id)
    rule = project["restore_approval"]
    if rule == "owner":
        owner = await conn.fetchval("SELECT id FROM members WHERE project_id = $1 AND account_id = $2",
                                    member.project_id, project["owner"]) if project["owner"] else None
        if owner == member.id:
            return "none", []  # the owner is the one who approves
        if owner is not None:
            return "owner", [owner]
        rule = "everyone"  # no owner (a project made with a plain code): everyone instead
    if rule == "affected":
        # Only people still in the project: someone removed can't answer, so they never hold one up.
        still_here = {r["id"] for r in await conn.fetch(
            "SELECT id FROM members WHERE id = ANY($1::uuid[]) AND removed_at IS NULL", list(undone))}
        if not still_here - {member.id}:
            return "none", []
        return "affected", sorted(still_here)
    others = await conn.fetch(
        "SELECT id FROM members WHERE project_id = $1 AND id <> $2 AND removed_at IS NULL ORDER BY joined_at",
        member.project_id, member.id)
    return "everyone", [r["id"] for r in others]


# --- Restoring: the request, the answers, and applying it ---

async def ask(db: Database, member: Member, body: RestoreRequest, broadcast) -> RestoreState:
    """Ask for a restore (or, with preview_only, just see what it would do)."""
    reason = " ".join(body.reason.split())
    events = []
    async with db.transaction() as tx:
        await _lock(tx, member.project_id)
        if body.session_id is not None:
            await sessions.touch(tx, member, body.session_id)  # the asking agent's own session
        plan = await _plan(tx, member, body)
        changing = [f for f in plan.files if f.action == "restore"]
        rule, voters = await _voters(tx, member, {m for f in changing for m in f.undoes})
        if body.preview_only or not changing:
            names = await _names(tx, [m for f in plan.files for m in f.undoes] + voters)
            message = ("A preview: nothing was stored or changed." if changing else
                       "Nothing would change: every file is already as it was then, or is left alone (see each one).")
            return _preview(plan, member, body, reason, rule, voters, names, message)
        number = await tx.fetchval("SELECT coalesce(max(number), 0) + 1 FROM restores WHERE project_id = $1",
                                   member.project_id)
        restore_id = await tx.fetchval(
            """INSERT INTO restores (project_id, number, requested_by, session_id, scope, moment, at_version, reason,
                                     delete_new, approval)
               VALUES ($1, $2, $3, $4, $5, $6, $7, nullif($8, ''), $9, $10) RETURNING id""",
            member.project_id, number, member.id, body.session_id, plan.scope, plan.moment, plan.at_version,
            reason, body.delete_new, rule)
        await tx.executemany(
            """INSERT INTO restore_files (restore_id, path, action, to_hash, to_version, live_version, undoes, note)
               VALUES ($1, $2, $3, $4, $5, $6, $7, nullif($8, ''))""",
            [(restore_id, f.path, f.action, f.to_hash, f.to_version, f.live_version, f.undoes, f.note)
             for f in plan.files])
        await tx.executemany("INSERT INTO restore_votes (restore_id, member_id) VALUES ($1, $2)",
                             [(restore_id, v) for v in voters])
        if rule == "none":
            events = await _apply(tx, member.project_id, restore_id)
        state = await _state(tx, member.project_id, restore_id, member)
    await _tell(broadcast, member.project_id, events)
    if state.status == "applied":
        message = f"Restore #{number} is done: it only undid your own work, so nobody else's OK was needed."
    elif state.status == "cancelled":
        message = f"Restore #{number} was cancelled: {state.status_reason}"
    else:
        message = (f"Asked for restore #{number}. Nothing changes until {_and([v.name for v in state.votes])} "
                   "approve. They're told now.")
    return state.model_copy(update={"message": message})


async def answer(db: Database, member: Member, number: int, body: RestoreAnswer, broadcast) -> RestoreState:
    """A person's decision. Any one decline ends it; once everyone needed approves, it's applied."""
    events = []
    reason = " ".join(body.reason.split())
    async with db.transaction() as tx:
        await _lock(tx, member.project_id)
        restore = await _restore(tx, member.project_id, number)
        if restore["status"] != "waiting":
            raise HTTPException(409, f"Restore #{number} is {restore['status']}, so it can't be answered.")
        if restore["requested_by"] == member.id:
            raise HTTPException(409, "You asked for this restore. To call it off, cancel it.")
        if body.for_others and not (body.approve and restore["approval"] == "everyone"
                                    and await _is_owner(tx, member)):
            raise HTTPException(403, "Only the project's owner can approve for others, and only when "
                                     "everyone's OK is needed.")
        mine = await tx.fetchval("SELECT 1 FROM restore_votes WHERE restore_id = $1 AND member_id = $2",
                                 restore["id"], member.id)
        if not mine and not body.for_others:
            raise HTTPException(403, f"Your OK isn't needed for restore #{number}.")
        if not body.approve:
            if not reason:
                raise HTTPException(422, "Say why you're declining, so they know what to do instead.")
            await tx.execute("UPDATE restore_votes SET approve = false, answered_at = now() "
                             "WHERE restore_id = $1 AND member_id = $2", restore["id"], member.id)
            await _close(tx, restore["id"], "declined", f"{member.name}: {reason}")
        else:
            await tx.execute("UPDATE restore_votes SET approve = true, answered_at = now() "
                             "WHERE restore_id = $1 AND member_id = $2", restore["id"], member.id)
            if body.for_others:
                await tx.execute("UPDATE restore_votes SET approve = true, for_others = true, answered_at = now() "
                                 "WHERE restore_id = $1 AND approve IS NULL", restore["id"])
            waiting = await tx.fetchval(
                "SELECT count(*) FROM restore_votes WHERE restore_id = $1 AND approve IS NOT true", restore["id"])
            if waiting == 0:
                events = await _apply(tx, member.project_id, restore["id"])
        state = await _state(tx, member.project_id, restore["id"], member)
    await _tell(broadcast, member.project_id, events)
    if state.status == "applied":
        message = f"Restore #{number} is done: the files are back as they were {state.moment}."
    elif state.status == "declined":
        message = f"You declined restore #{number}. Nothing was changed."
    elif state.status == "cancelled":
        message = f"Restore #{number} was cancelled: {state.status_reason}"
    else:
        message = (f"Thanks: restore #{number} still waits for "
                   f"{_and([v.name for v in state.votes if v.approve is None])}.")
    return state.model_copy(update={"message": message})


async def cancel(db: Database, member: Member, number: int) -> RestoreState:
    async with db.transaction() as tx:
        await _lock(tx, member.project_id)
        restore = await _restore(tx, member.project_id, number)
        if restore["status"] != "waiting":
            raise HTTPException(409, f"Restore #{number} is {restore['status']}, so it can't be cancelled.")
        if restore["requested_by"] != member.id and not await _is_owner(tx, member):
            raise HTTPException(403, "Only the person who asked for it (or the project's owner) can cancel it.")
        await _close(tx, restore["id"], "cancelled", f"Cancelled by {member.name}.")
        state = await _state(tx, member.project_id, restore["id"], member)
    return state.model_copy(update={"message": f"Restore #{number} is cancelled. Nothing was changed."})


async def _apply(tx, project_id: UUID, restore_id: UUID) -> list:
    """Publish the old content as new versions, under the project's row lock (the one syncing takes).
    If any file changed since the request, or is now held or in conflict, cancel instead: the people
    who approved never saw that newer work. Returns the events to broadcast after commit."""
    restore = await tx.fetchrow("SELECT * FROM restores WHERE id = $1", restore_id)
    current = await tx.fetchval("SELECT current_version FROM projects WHERE id = $1 FOR UPDATE", project_id)
    files = await tx.fetch("SELECT * FROM restore_files WHERE restore_id = $1 AND action = 'restore' ORDER BY path",
                           restore_id)
    asker = await tx.fetchrow("SELECT id, name FROM members WHERE id = $1", restore["requested_by"])
    requester = Member(asker["id"], asker["name"], project_id)
    held = await _held_by_others(tx, requester)
    for f in files:
        live = await tx.fetchval("SELECT max(version) FROM changes WHERE project_id = $1 AND path = $2",
                                 project_id, f["path"])
        if live != f["live_version"]:
            problem = f"{f['path']} changed since it was asked for: ask again, so everyone sees the newer work."
        elif f["path"] in held:
            problem = f"{f['path']} is now held by {held[f['path']]}."
        elif await tx.fetchval("SELECT 1 FROM conflicts WHERE project_id = $1 AND path = $2 AND status = 'open'",
                               project_id, f["path"]):
            problem = f"{f['path']} now has an open conflict."
        else:
            continue
        await _close(tx, restore_id, "cancelled", problem)
        return []
    voters = await tx.fetch("SELECT m.name FROM restore_votes v JOIN members m ON m.id = v.member_id "
                            "WHERE v.restore_id = $1 ORDER BY m.name", restore_id)
    by = f", approved by {_and([r['name'] for r in voters])}" if voters else ""
    summary = f"Restored to {restore['moment']} (restore #{restore['number']}{by})."[:SUMMARY_MAX]
    events, first = [], current + 1
    for f in files:
        content = await storage.get(tx, project_id, f["to_hash"]) if f["to_hash"] else None
        reply, event = await sync.accept(tx, project_id, requester, f["path"], content, current,
                                         merged=False, summary=summary)
        current = reply.version
        events.append(event)
    await tx.execute(
        """UPDATE restores SET status = 'applied', decided_at = now(), first_version = $2, last_version = $3
           WHERE id = $1""", restore_id, first, current)
    return events


async def _close(tx, restore_id: UUID, status: str, reason: str) -> None:
    await tx.execute("UPDATE restores SET status = $2, status_reason = $3, decided_at = now() WHERE id = $1",
                     restore_id, status, reason[:500])


async def _tell(broadcast, project_id: UUID, events: list) -> None:
    """After commit, like syncing: a laptop that misses one catches up with changes_since."""
    for event in events:
        try:
            await broadcast(project_id, event)
        except Exception:  # noqa: BLE001 - the restore is committed either way
            pass


# --- Reading restores ---

async def list_restores(db: Database, member: Member, waiting_only: bool = False) -> RestoreList:
    async with db.connection() as conn:
        rows = await conn.fetch(
            """SELECT id FROM restores WHERE project_id = $1 AND (NOT $2 OR status = 'waiting')
               ORDER BY status = 'waiting' DESC, number DESC LIMIT $3""", member.project_id, waiting_only, LIST_LIMIT)
        return RestoreList(restores=[await _state(conn, member.project_id, r["id"], member) for r in rows])


async def get(db: Database, member: Member, number: int) -> RestoreState:
    async with db.connection() as conn:
        restore = await _restore(conn, member.project_id, number)
        return await _state(conn, member.project_id, restore["id"], member)


async def _state(conn, project_id: UUID, restore_id: UUID, viewer: Member | None = None) -> RestoreState:
    """A restore as `viewer` sees it: for_you says it's waiting for their answer."""
    r = await conn.fetchrow(
        """SELECT r.*, m.name AS asker FROM restores r JOIN members m ON m.id = r.requested_by
           WHERE r.id = $1 AND r.project_id = $2""", restore_id, project_id)
    files = await conn.fetch("SELECT * FROM restore_files WHERE restore_id = $1 ORDER BY path", restore_id)
    votes = await conn.fetch(
        """SELECT m.name, v.approve, v.for_others FROM restore_votes v JOIN members m ON m.id = v.member_id
           WHERE v.restore_id = $1 ORDER BY m.name""", restore_id)
    names = await _names(conn, [m for f in files for m in f["undoes"]])
    return RestoreState(
        number=r["number"], status=r["status"], status_reason=r["status_reason"] or "", requested_by=r["asker"],
        scope=r["scope"], moment=r["moment"], at_version=r["at_version"], reason=r["reason"] or "",
        delete_new=r["delete_new"], approval=r["approval"],
        files=[_file_out(f["path"], f["action"], f["to_hash"], f["to_version"], f["undoes"], f["note"] or "", names)
               for f in files],
        votes=[RestoreVote(name=v["name"], approve=v["approve"], for_others=v["for_others"]) for v in votes],
        first_version=r["first_version"], last_version=r["last_version"], created_at=r["created_at"],
        for_you=viewer is not None and r["status"] == "waiting" and bool(await conn.fetchval(
            "SELECT 1 FROM restore_votes WHERE restore_id = $1 AND member_id = $2 AND approve IS NULL",
            restore_id, viewer.id)))


def _preview(plan: _Plan, member: Member, body: RestoreRequest, reason: str, rule: str, voters: list[UUID],
             names: dict[UUID, str], message: str) -> RestoreState:
    return RestoreState(
        number=None, status="preview", requested_by=member.name, scope=plan.scope, moment=plan.moment,
        at_version=plan.at_version, reason=reason, delete_new=body.delete_new, approval=rule,
        files=[_file_out(f.path, f.action, f.to_hash, f.to_version, f.undoes, f.note, names) for f in plan.files],
        votes=[RestoreVote(name=names.get(v, "?"), approve=None) for v in voters], message=message)


def _file_out(path, action, to_hash, to_version, undoes, note, names) -> RestoreFile:
    return RestoreFile(path=path, action=action, to_version=to_version, note=note,
                       back_to=("content" if to_hash else "no file") if action == "restore" else None,
                       undoes=sorted({names.get(m, "?") for m in undoes}))


async def _names(conn, ids: list[UUID]) -> dict[UUID, str]:
    if not ids:
        return {}
    rows = await conn.fetch("SELECT id, name FROM members WHERE id = ANY($1::uuid[])", list(set(ids)))
    return {r["id"]: r["name"] for r in rows}


async def _restore(conn, project_id: UUID, number: int):
    row = await conn.fetchrow("SELECT * FROM restores WHERE project_id = $1 AND number = $2", project_id, number)
    if row is None:
        raise HTTPException(404, f"There's no restore #{number} in this project.")
    return row


async def _is_owner(conn, member: Member) -> bool:
    return bool(await conn.fetchval(
        """SELECT 1 FROM projects p JOIN members m ON m.project_id = p.id
           WHERE p.id = $1 AND m.id = $2 AND p.owner IS NOT NULL AND p.owner = m.account_id""",
        member.project_id, member.id))


async def _lock(tx, project_id: UUID) -> None:
    """One restore change at a time per project (numbers, answers). Taken before the project's row lock."""
    await tx.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"relay-restores:{project_id}")


def _path(path: str) -> str:
    path = path.strip()
    if not sync.valid_path(path):
        raise HTTPException(422, f"{path!r} isn't a file's path from the project folder, like src/app.py.")
    return path


def _and(names: list[str]) -> str:
    if not names:
        return "nobody"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


# --- HTTP routes ---

router = APIRouter()


@router.get("/projects/{project_id}/history")
async def history_route(project_id: UUID, request: Request, path: str = Query(..., max_length=1024),
                        limit: int = Query(HISTORY_LIMIT, ge=1, le=HISTORY_LIMIT),
                        member: Member = Depends(project_member)) -> FileHistory:
    return await file_history(request.app.state.db, member, path, limit)


@router.get("/projects/{project_id}/snapshot")
async def snapshot_route(project_id: UUID, request: Request, version: int | None = Query(None, ge=0),
                         time: datetime | None = None, before_prompt: int | None = Query(None, ge=1),
                         before_task: int | None = Query(None, ge=1), path: str | None = Query(None, max_length=1024),
                         member: Member = Depends(project_member)) -> Snapshot:
    return await snapshot(request.app.state.db, member, moment_from(version, time, before_prompt, before_task), path)


@router.post("/projects/{project_id}/restores")
async def ask_route(project_id: UUID, body: RestoreRequest, request: Request,
                    member: Member = Depends(project_member)) -> RestoreState:
    state = request.app.state
    return await ask(state.db, member, body, state.hub.broadcast)


@router.get("/projects/{project_id}/restores")
async def list_route(project_id: UUID, request: Request, waiting: bool = False,
                     member: Member = Depends(project_member)) -> RestoreList:
    return await list_restores(request.app.state.db, member, waiting)


@router.get("/projects/{project_id}/restores/{number}")
async def get_route(project_id: UUID, number: int, request: Request,
                    member: Member = Depends(project_member)) -> RestoreState:
    return await get(request.app.state.db, member, number)


@router.post("/projects/{project_id}/restores/{number}/answer")
async def answer_route(project_id: UUID, number: int, body: RestoreAnswer, request: Request,
                       member: Member = Depends(project_member)) -> RestoreState:
    state = request.app.state
    return await answer(state.db, member, number, body, state.hub.broadcast)


@router.post("/projects/{project_id}/restores/{number}/cancel")
async def cancel_route(project_id: UUID, number: int, request: Request,
                       member: Member = Depends(project_member)) -> RestoreState:
    return await cancel(request.app.state.db, member, number)
