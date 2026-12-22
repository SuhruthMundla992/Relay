"""Claims: "my agent is working on this file". See planning/plan/relay_server/claims.md.

A claim is a courtesy, not a lock on the files: an agent that ignores it can
still edit, and the merge engine in sync.py still protects against overwrites.

Every claim is for a task on the blackboard: the agent gives its plan with the claim,
which posts the task, or names a task that already has one. The claim's plan is the task's text, read live, so
when the agent updates the task's plan the board shows the new one. Claiming links
the task to the files (the knowledge graph's task -> file edges); finishing or
dropping the task releases its claims (notes.py).

When a claim counts ("active"), worked out when it's read, never stored:
- it hasn't been released, and its session hasn't ended,
- its session is online (a heartbeat within sessions.OFFLINE_AFTER), and
- it was used within IDLE_AFTER: claimed again, or the claimer's laptop synced
  a change to that file.

The race: two agents claim the same free file at the same instant. Each checks
"is it free?", both see yes, both insert. So every claim in a project first
takes the project's claims lock (a Postgres advisory lock, held until the
transaction ends): the second one waits, then sees the first one's claim.
A claim may also take its task, so it then takes the notes lock too: always claims
first, then notes (notes.py never takes the claims lock), so the two can't deadlock.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from relay_core.schemas import (PLAN_MAX, PLAN_MIN, STRUCTURE, ClaimReply, ClaimRequest, HeldClaim, Holder,
                                RecentChange, Released, ReleaseRequest, RespondToNote)
from relay_server import sessions
from relay_server.auth import Member, project_member
from relay_server.db import Database
from relay_server.sync import valid_path

IDLE_AFTER = timedelta(minutes=20)  # a claim nobody has used for this long stops counting
JUST_CHANGED = timedelta(minutes=15)  # an agent may have read the file before a change this new
CHANGED_MAX = 10  # changed files named in one answer (a claimed folder can hold many)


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
    async with db.transaction() as tx:
        # One claim at a time per project. Released when the transaction ends, even if it fails.
        await tx.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"relay-claims:{member.project_id}")
        # The task may be taken, so the notes lock too (always after the claims lock: see above).
        await tx.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"relay-notes:{member.project_id}")

        # The session must be the caller's and still running. Claiming also counts as a heartbeat.
        agent = await sessions.touch(tx, member, session_id)
        number, posted = await _plan(tx, member, session_id, agent, body, targets)
        task = await _task(tx, member, number)

        taken = await tx.fetch(
            f"""SELECT c.target, m.name, s.agent, c.intent, s.doing, c.claimed_at, t.number, t.title, t.body
                FROM claims c JOIN sessions s ON s.id = c.session_id JOIN members m ON m.id = s.member_id
                LEFT JOIN notes t ON t.id = c.task_id
                WHERE c.project_id = $1 AND c.target = ANY($2::text[]) AND c.session_id <> $3
                  AND {active('$4', '$5')}
                ORDER BY c.target, c.claimed_at""",
            member.project_id, targets, session_id, sessions.OFFLINE_AFTER, IDLE_AFTER)
        if taken:
            return ClaimReply(granted=False, targets=[], task=number, posted=posted, taken=[
                Holder(target=r["target"], name=r["name"], agent=r["agent"], intent=_plan_of(r), doing=r["doing"],
                       since=r["claimed_at"], task=r["number"]) for r in taken])

        took = task["status"] == "open"  # your own open task: claiming for it means you're doing it
        if took:
            await tx.execute("UPDATE notes SET status = 'taken', taken_by = $2, updated_at = now() WHERE id = $1",
                             task["id"], member.id)
        # Ours already: renew it (the idle time starts over), now for this task. The rest: new claims.
        renewed = await tx.fetch(
            """UPDATE claims SET renewed_at = now(), task_id = $3
               WHERE session_id = $1 AND target = ANY($2::text[]) AND released_at IS NULL RETURNING target""",
            session_id, targets, task["id"])
        held = {r["target"] for r in renewed}
        new = [t for t in targets if t not in held]
        if new:
            await tx.execute(
                """INSERT INTO claims (project_id, session_id, target, task_id)
                   SELECT $1, $2, target, $4 FROM unnest($3::text[]) AS target""",
                member.project_id, session_id, new, task["id"])
        # The task is about these files now (a link in the knowledge graph).
        await tx.execute(
            """INSERT INTO note_links (project_id, note_id, kind, to_file)
               SELECT $1, $2, 'about', f FROM unnest($3::text[]) AS f ON CONFLICT DO NOTHING""",
            member.project_id, task["id"], targets)
        # Everything the team knows about these files, so moving on to new files never misses it.
        from relay_server import briefing  # here: briefing.py imports this file
        context = await briefing.for_files(tx, member, session_id, [t for t in targets], nearby=True)
        changed = await _just_changed(tx, member, targets)
    return ClaimReply(granted=True, targets=targets, task=task["number"], took_task=took, context=context,
                      changed=changed, posted=posted)


async def _plan(tx, member: Member, session_id: UUID, agent: str, body: ClaimRequest,
                targets: list[str]) -> tuple[int, bool]:
    """The number of the task this claim is for, and whether it was posted just now. A plan alone
    posts it, so posting and claiming is one call, not two (each call makes the model read its
    whole conversation again). Refused or not, the task stays: teammates see the plan."""
    from relay_server import notes  # here: notes.py imports this file

    plan = notes._text(body.plan, 2000, "plan")
    if body.task is not None:
        if plan:  # claiming for a task with a new plan
            await notes._update(tx, member, session_id, agent, await notes._note(tx, member.project_id, body.task),
                                plan, RespondToNote(action="update"))
        return body.task, False
    if len(" ".join(plan.split())) < PLAN_MIN:
        raise HTTPException(422, f"Say what you're claiming these for: give your plan (at least {PLAN_MIN} characters: "
                                 "what you'll change in these files and why), or the number of a task that has one.")
    title = notes._line(body.title or notes._title_from(plan)[0], 3, notes.TITLE_MAX, "title")
    # Asked again with the same plan (say, after being refused): still the same task.
    same = await tx.fetchval(
        """SELECT number FROM notes WHERE project_id = $1 AND kind = 'task' AND session_id = $2 AND author = $3
             AND title = $4 AND body = $5 AND hidden_at IS NULL
             AND (status = 'open' OR (status = 'taken' AND taken_by = $3))
           ORDER BY number DESC LIMIT 1""", member.project_id, session_id, member.id, title, plan)
    if same is not None:
        return same, False
    number, note_id = await notes._insert(tx, member, session_id, agent, "task", "open", title, plan, None)
    await notes._link_files(tx, member.project_id, note_id, [t for t in targets if t != STRUCTURE][:20])
    return number, True


async def _just_changed(tx, member: Member, targets: list[str]) -> list[RecentChange]:
    """Claimed files (or files in a claimed folder) whose newest version is a teammate's, from the
    last few minutes. The agent may have read them before that: in the Dec 21 test Grok claimed a
    file one second after Claude's edit, holding a copy from before it."""
    rows = await tx.fetch(
        """SELECT * FROM (
               SELECT DISTINCT ON (ch.path) ch.path, ch.version, ch.kind, ch.author, ch.created_at, m.name
               FROM changes ch JOIN members m ON m.id = ch.author
               WHERE ch.project_id = $1
                 AND EXISTS (SELECT 1 FROM unnest($2::text[]) t WHERE ch.path = t OR starts_with(ch.path, t || '/'))
               ORDER BY ch.path, ch.version DESC) newest
           WHERE author <> $3 AND created_at > now() - $4::interval
           ORDER BY version DESC LIMIT $5""",
        member.project_id, targets, member.id, JUST_CHANGED, CHANGED_MAX)
    return [RecentChange(path=r["path"], name=r["name"], version=r["version"], at=r["created_at"],
                         deleted=r["kind"] == "delete") for r in rows]


async def _task(tx, member: Member, number: int):
    """The task a claim is for: yours (taken by you, or open and posted by you), with a plan."""
    task = await tx.fetchrow("SELECT * FROM notes WHERE project_id = $1 AND number = $2",
                             member.project_id, number)
    post_one = "Claim with your plan instead (claim's plan), which posts a task for you."
    if task is None:
        raise HTTPException(404, f"There's no note #{number} in this project. {post_one}")
    if task["kind"] != "task":
        raise HTTPException(422, f"#{number} is a {task['kind']}, not a task. {post_one}")
    if task["hidden_at"] is not None:
        raise HTTPException(409, f"#{number} was hidden as wrong. {post_one}")
    if task["status"] in ("done", "dropped"):
        raise HTTPException(409, f"#{number} is {task['status']}. For new work, post a new task.")
    if task["status"] == "taken" and task["taken_by"] != member.id:
        holder = await tx.fetchval("SELECT name FROM members WHERE id = $1", task["taken_by"])
        raise HTTPException(409, f"#{number} is taken by {holder}'s agent. {post_one}")
    if task["status"] == "open" and task["author"] != member.id:
        author = await tx.fetchval("SELECT name FROM members WHERE id = $1", task["author"])
        raise HTTPException(409, f"#{number} was posted by {author}'s agent: take it first (respond with "
                                 "'take'; ask your person before taking teammates' work), then claim.")
    if len(" ".join(task["body"].split())) < PLAN_MIN:
        raise HTTPException(422, f"#{number} has no plan yet. Add one (respond to #{number} with 'update' and "
                                 f"the plan as text, at least {PLAN_MIN} characters: what you'll change in these "
                                 "files and why), then claim. Other agents read it to work around you.")
    return task


def _plan_of(row) -> str:
    """A claim's plan as others see it: its task's title and text, on one line. Old claims: their own."""
    if row["number"] is None:
        return row["intent"] or ""
    plan = " ".join(f"#{row['number']} {row['title']}: {row['body']}".split())
    return plan if len(plan) <= PLAN_MAX else plan[:PLAN_MAX - 3].rstrip() + "..."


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


async def release_for_task(conn, task_id: UUID) -> list[str]:
    """The task is finished or dropped: the files claimed for it are free (notes.py calls this)."""
    rows = await conn.fetch("UPDATE claims SET released_at = now() WHERE task_id = $1 AND released_at IS NULL "
                            "RETURNING target", task_id)
    return sorted({r["target"] for r in rows})


async def claimed_for_task(conn, task_id: UUID) -> list[str]:
    """The files claimed for a task that still count, for opening the task in full."""
    rows = await conn.fetch(
        f"""SELECT DISTINCT c.target FROM claims c JOIN sessions s ON s.id = c.session_id
            WHERE c.task_id = $1 AND {active('$2', '$3')} ORDER BY c.target""",
        task_id, sessions.OFFLINE_AFTER, IDLE_AFTER)
    return [r["target"] for r in rows]


async def held_by_session(conn, project_id: UUID) -> dict[UUID, list[HeldClaim]]:
    """Every active claim in the project, by session, for the board."""
    rows = await conn.fetch(
        f"""SELECT c.session_id, c.target, c.intent, t.number, t.title, t.body
            FROM claims c JOIN sessions s ON s.id = c.session_id LEFT JOIN notes t ON t.id = c.task_id
            WHERE c.project_id = $1 AND {active('$2', '$3')}
            ORDER BY c.target""",
        project_id, sessions.OFFLINE_AFTER, IDLE_AFTER)
    held: dict[UUID, list[HeldClaim]] = defaultdict(list)
    for r in rows:
        held[r["session_id"]].append(HeldClaim(target=r["target"], intent=_plan_of(r), task=r["number"]))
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
