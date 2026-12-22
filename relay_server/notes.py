"""Shared notes: the blackboard (open work) and the team's memory. See planning/plan/shared_context.md.

Agents post notes (tasks, questions, ideas, decisions, facts), respond to them
(take, finish, answer, agree...), flag wrong ones, and recall what's known
about the files they're about to touch.

Relay doesn't score or guess what's important. recall gives a short list:
decisions (always), open work, and recent history, with labels (age, pinned,
flags); the agent opens the notes it needs. Finished threads are tidied in the
list (a question shows its answer; a finished task shows as its result), but
nothing stored is ever changed by reading, so nothing is lost.

Every change takes the project's notes lock (a Postgres advisory lock held
until the transaction ends), so two agents taking one task at once can't both
get it, and note numbers never clash.
"""

from __future__ import annotations

import json
from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from relay_core.schemas import (
    PLAN_MIN,
    SOURCE_MIN,
    STRUCTURE,
    WHY_MIN,
    FlagInfo,
    FlagNote,
    NoteAnswer,
    NoteFull,
    NoteLine,
    NoteList,
    NotesFull,
    PostNote,
    ProjectSettings,
    ProjectSettingsNow,
    Recall,
    RespondToNote,
)
from relay_server import claims, sessions
from relay_server.auth import Member, project_member
from relay_server.db import Database

LIST_LIMIT = 60  # lines in the short list, at most
ANSWER_PREVIEW = 120  # characters of an answer shown in the list
RESULT_MIN = 15  # a result: at least a short sentence
TITLE_MAX = 150

# Statuses that stay off the list because something else speaks for them (tidying):
# a finished task shows as its result, an agreed idea as its decision, a dropped task not at all.
TIDIED = ("done", "dropped", "agreed")


# --- Posting ---

async def post(db: Database, member: Member, session_id: UUID, body: PostNote) -> NoteAnswer:
    title = _line(body.title, 3, TITLE_MAX, "title")
    text = _text(body.body, 2000, "text")
    files = _files(body.files)
    if body.to is not None and body.kind not in ("question", "task"):
        raise HTTPException(422, "Only a question or a task can be aimed at someone.")
    if body.replaces and body.kind not in ("decision", "fact"):
        raise HTTPException(422, "Only a decision or a fact can replace older notes.")
    if body.size is not None and body.kind not in ("idea", "decision"):
        raise HTTPException(422, "Only ideas and decisions have a size.")
    size = (body.size or "small") if body.kind in ("idea", "decision") else None
    source = " ".join((body.source or "").split()) or None
    if source is not None and len(source) > 500:
        raise HTTPException(422, "Keep the source short: at most 500 characters.")
    if body.kind == "fact" and len(source or "") < SOURCE_MIN:
        raise HTTPException(422, "A fact needs a source: how we know it, so teammates' agents can check it. "
                                 "A file and function ('mailer.py, send() stops at 100'), a test or command "
                                 "output, a person ('Sam said so'), or docs (a link or name).")
    if body.kind in ("idea", "decision") and len(" ".join(text.split())) < WHY_MIN:
        raise HTTPException(422, f"An {body.kind} needs a why: at least {WHY_MIN} characters in its text on the "
                                 "problem it solves or the trade-off made, so teammates' agents can judge it and "
                                 "apply it correctly later.")

    async with db.transaction() as tx:
        await _lock(tx, member.project_id)
        agent = await sessions.touch(tx, member, session_id)
        mode = await _mode(tx, member.project_id)
        to_member = await _member_named(tx, member.project_id, body.to) if body.to else None
        old = [await _replaceable(tx, member.project_id, n, body.kind) for n in dict.fromkeys(body.replaces)]
        status = _first_status(body.kind, mode, size)
        number, note_id = await _insert(tx, member, session_id, agent, body.kind, status, title, text, size,
                                        to_member=to_member, source=source)
        await _link_files(tx, member.project_id, note_id, files)
        for old_id in old:
            await _link(tx, member.project_id, note_id, "replaces", old_id)
        if status == "active":
            await _apply_replaces(tx, note_id)
        await _renew_claims(tx, session_id, files)
        # Handing work on files you hold: they'd be refused them until you let go (Dec 22 QA).
        held = [] if body.kind != "task" or to_member in (None, member.id) or not files else [r["target"] for r in await tx.fetch(
            """SELECT DISTINCT target FROM claims WHERE session_id = $1 AND released_at IS NULL
                 AND target = ANY($2::text[]) ORDER BY target""", session_id, files)]

    message = f"Posted #{number}."
    if held:
        message += (f" You still hold {', '.join(held)}, so {body.to.strip()}'s agent can't claim "
                    f"{'it' if len(held) == 1 else 'them'}: release {'it' if len(held) == 1 else 'them'} "
                    "(release) when you're done, so they can start.")
    if body.kind == "fact":
        message += " It shows as unconfirmed until a teammate's agent checks the source and confirms it."
    if status == "waiting":
        message += (f" It's a {size} decision and this project's decision mode is {mode}, so it waits for a "
                    "person's OK. Tell your person.")
    return NoteAnswer(number=number, status=status, message=message)


def _first_status(kind: str, mode: str, size: str | None) -> str:
    if kind == "fact":
        return "active"
    if kind == "decision":
        return _decision_status(mode, size)
    return "open"


def _decision_status(mode: str, size: str | None) -> str:
    """free: agents settle everything. mixed: big ones wait for a person. strict: all wait."""
    if mode == "free" or (mode == "mixed" and size != "big"):
        return "active"
    return "waiting"


# --- Responding: take, finish, answer, agree... ---

async def respond(db: Database, member: Member, session_id: UUID, number: int, body: RespondToNote) -> NoteAnswer:
    text = _text(body.text, 2000, "text")
    async with db.transaction() as tx:
        await _lock(tx, member.project_id)
        agent = await sessions.touch(tx, member, session_id)
        note = await _note(tx, member.project_id, number)
        if note["hidden_at"] is not None and body.action not in ("pin", "unpin"):
            raise HTTPException(409, f"#{number} was hidden as wrong, so it can't be changed.")
        act = _ACTIONS[body.action]
        return await act(tx, member, session_id, agent, note, text, body)


async def _take(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    _kind(note, "task", "take")
    if note["status"] == "taken":
        holder = await _name(tx, note["taken_by"])
        raise HTTPException(409, f"#{note['number']} is already taken by {holder}'s agent.")
    if note["status"] != "open":
        raise HTTPException(409, f"#{note['number']} is {note['status']}, not open.")
    if note["to_member"] is not None and note["to_member"] != member.id:
        raise HTTPException(409, f"#{note['number']} is for {await _name(tx, note['to_member'])}, so only their "
                                 "agent can take it. Ask them (post a question to them) if you think you should.")
    waiting = await claims.waiting_for_task(tx, note["id"], member.id)
    if waiting:  # its agent is in line for files to start it (Dec 22 test: taken from under a waiting agent)
        raise HTTPException(409, f"#{note['number']} is {waiting}'s: their agent is waiting for files to start "
                                 "it, and Relay will hand them over as soon as they're free. Leave it to them.")
    await tx.execute("UPDATE notes SET status = 'taken', taken_by = $2, updated_at = now() WHERE id = $1",
                     note["id"], member.id)
    return NoteAnswer(number=note["number"], status="taken",
                      message=f"You've taken #{note['number']}. Finish it with a result when it's done.")


async def _update(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    """A new plan for a task. The old one is kept (note_edits); the board shows the new one at once,
    because a claim's plan is read from its task."""
    _kind(note, "task", "update")
    yours = (note["status"] == "taken" and note["taken_by"] == member.id) or \
            (note["status"] == "open" and note["author"] == member.id)
    if not yours:
        raise HTTPException(409, f"You can only change the plan of a task you've taken, or an open one you "
                                 f"posted (#{note['number']} is {note['status']}). Post your own task instead.")
    if len(" ".join(text.split())) < PLAN_MIN:
        raise HTTPException(422, f"Give the new plan as text (at least {PLAN_MIN} characters): what you'll "
                                 "change, in which files, and why.")
    files = _files(body.files)
    if text != note["body"]:
        await tx.execute("INSERT INTO note_edits (project_id, note_id, old_body, edited_by, agent) "
                         "VALUES ($1, $2, $3, $4, $5)", member.project_id, note["id"], note["body"], member.id, agent)
        await tx.execute("UPDATE notes SET body = $2, updated_at = now() WHERE id = $1", note["id"], text)
    await _link_files(tx, member.project_id, note["id"], files)
    # Changing the plan counts as using the files claimed for it.
    await tx.execute("UPDATE claims SET renewed_at = now() WHERE task_id = $1 AND session_id = $2 "
                     "AND released_at IS NULL", note["id"], session_id)
    return NoteAnswer(number=note["number"], status=note["status"],
                      message=f"#{note['number']}'s plan is updated (the old one is kept). Teammates' agents see "
                              f"the new plan on the board. If it needs more files, claim them for #{note['number']}.")


async def _finish(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    _kind(note, "task", "finish")
    _taken_by_you(note, member)
    if len(" ".join(text.split())) < RESULT_MIN:
        raise HTTPException(422, "Finishing a task needs a result: one or two sentences on what was done "
                                 "and where.")
    files = _files(body.files)
    task_files = [r["to_file"] for r in await tx.fetch(
        "SELECT to_file FROM note_links WHERE note_id = $1 AND kind = 'about'", note["id"])]
    title, rest = _title_from(text)
    number, result_id = await _insert(tx, member, session_id, agent, "result", "active", title, rest, None)
    await _link_files(tx, member.project_id, result_id, list(dict.fromkeys(task_files + files)))
    await _link(tx, member.project_id, result_id, "result_of", note["id"])
    await tx.execute("UPDATE notes SET status = 'done', updated_at = now() WHERE id = $1", note["id"])
    freed = await claims.release_for_task(tx, note["id"])
    cleared = await _clear_doing(tx, session_id)
    return NoteAnswer(number=note["number"], status="done", created=number,
                      message=f"#{note['number']} is done. Its result is #{number}." + _freed(freed) + cleared)


async def _drop(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    _kind(note, "task", "drop")
    yours = (note["status"] == "taken" and note["taken_by"] == member.id) or \
            (note["status"] == "open" and note["author"] == member.id)
    if not yours:
        raise HTTPException(409, f"You can only drop a task you've taken, or an open one you posted.")
    await tx.execute("UPDATE notes SET status = 'dropped', closed_reason = nullif($2, ''), updated_at = now() "
                     "WHERE id = $1", note["id"], _short(text, 500))
    freed = await claims.release_for_task(tx, note["id"])
    cleared = await _clear_doing(tx, session_id)
    return NoteAnswer(number=note["number"], status="dropped",
                      message=f"Dropped #{note['number']}." + _freed(freed) + cleared)


async def _clear_doing(tx, session_id) -> str:
    """When a task ends and the session holds no other claims, clear what the board says it's
    doing, so teammates don't see finished work as current (seen in the Dec 18 test)."""
    if session_id is None:
        return ""
    cleared = await tx.fetchval(
        """UPDATE sessions SET doing = '' WHERE id = $1 AND doing <> ''
             AND NOT EXISTS (SELECT 1 FROM claims WHERE session_id = $1 AND released_at IS NULL)
           RETURNING 1""", session_id)
    return " Your line on the board is cleared: set_task when you start on something new." if cleared else ""


def _freed(files: list[str]) -> str:
    return f" Released the files claimed for it: {', '.join(files)}." if files else ""


async def _answer(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    _kind(note, "question", "answer")
    if note["status"] != "open":
        raise HTTPException(409, f"#{note['number']} is already answered.")
    if not text:
        raise HTTPException(422, "Give the answer as text.")
    await tx.execute("UPDATE notes SET status = 'answered', answer = $2, answered_by = $3, updated_at = now() "
                     "WHERE id = $1", note["id"], text, member.id)
    return NoteAnswer(number=note["number"], status="answered", message=f"Answered #{note['number']}.")


async def _agree(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    _kind(note, "idea", "agree to")
    if note["status"] != "open":
        raise HTTPException(409, f"#{note['number']} is {note['status']}, not open.")
    if note["author"] == member.id:
        raise HTTPException(409, "You can't agree to your own idea: a teammate's agent has to. "
                                 "Or, if it's yours to decide, post it as a decision.")
    mode = await _mode(tx, member.project_id)
    status = _decision_status(mode, note["size"])
    number, decision_id = await tx.fetchrow(
        """INSERT INTO notes (project_id, number, kind, status, title, body, size, author, agent, session_id)
           VALUES ($1, $2, 'decision', $3, $4, $5, $6, $7, $8, $9) RETURNING number, id""",
        member.project_id, await _next_number(tx, member.project_id), status, note["title"], note["body"],
        note["size"], note["author"], note["agent"], note["session_id"])
    await tx.execute(
        """INSERT INTO note_links (project_id, note_id, kind, to_file)
           SELECT project_id, $2, 'about', to_file FROM note_links WHERE note_id = $1 AND kind = 'about'""",
        note["id"], decision_id)
    await _link(tx, member.project_id, note["id"], "became", decision_id)
    await tx.execute("UPDATE notes SET status = 'agreed', updated_at = now() WHERE id = $1", note["id"])
    message = f"#{note['number']} is agreed and became decision #{number}."
    if status == "waiting":
        message += f" It's {note['size']} and the decision mode is {mode}, so it waits for a person's OK."
    return NoteAnswer(number=note["number"], status="agreed", created=number, message=message)


async def _reject(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    ok = (note["kind"] == "idea" and note["status"] == "open") or \
         (note["kind"] == "decision" and note["status"] == "waiting")
    if not ok:
        raise HTTPException(409, "Only an open idea, or a decision waiting for a person's OK, can be turned down.")
    await tx.execute("UPDATE notes SET status = 'rejected', closed_reason = nullif($2, ''), updated_at = now() "
                     "WHERE id = $1", note["id"], _short(text, 500))
    return NoteAnswer(number=note["number"], status="rejected", message=f"Turned down #{note['number']}.")


async def _bump(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    """"This is big": in mixed mode, a big decision needs a person's OK, even one already settled."""
    ok = (note["kind"] == "idea" and note["status"] == "open") or \
         (note["kind"] == "decision" and note["status"] in ("waiting", "active"))
    if not ok:
        raise HTTPException(409, "Only an open idea or a current decision can be marked big.")
    status = note["status"]
    if note["kind"] == "decision":
        status = "waiting" if _decision_status(await _mode(tx, member.project_id), "big") == "waiting" else status
    await tx.execute("UPDATE notes SET size = 'big', status = $2, updated_at = now() WHERE id = $1",
                     note["id"], status)
    message = f"#{note['number']} is marked big."
    if status == "waiting" and note["status"] == "active":
        message += " It now waits for a person's OK."
    return NoteAnswer(number=note["number"], status=status, message=message)


async def _approve(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    if note["kind"] != "decision" or note["status"] != "waiting":
        raise HTTPException(409, f"#{note['number']} isn't a decision waiting for an OK.")
    await tx.execute("UPDATE notes SET status = 'active', approved_by = $2, updated_at = now() WHERE id = $1",
                     note["id"], member.id)
    await _apply_replaces(tx, note["id"])
    return NoteAnswer(number=note["number"], status="active",
                      message=f"#{note['number']} is approved: it's now a decision the whole team follows.")


async def _confirm(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    """A different person's agent checked the fact's source, and it holds."""
    _kind(note, "fact", "confirm")
    if note["replaced_by"] is not None:
        newer = await tx.fetchval("SELECT number FROM notes WHERE id = $1", note["replaced_by"])
        raise HTTPException(409, f"#{note['number']} was replaced by #{newer}: check and confirm that one.")
    if note["author"] == member.id:
        raise HTTPException(409, "You can't confirm your own fact: a different person's agent has to check it.")
    if note["confirmed_by"] is not None:
        who = await _name(tx, note["confirmed_by"])
        raise HTTPException(409, f"#{note['number']} is already confirmed by {who}'s agent.")
    await tx.execute("UPDATE notes SET confirmed_by = $2, confirmed_at = now(), confirm_note = nullif($3, ''), "
                     "updated_at = now() WHERE id = $1", note["id"], member.id, _short(" ".join(text.split()), 500))
    return NoteAnswer(number=note["number"], status=note["status"],
                      message=f"#{note['number']} is confirmed: teammates' agents see it was checked.")


async def _pin(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    pinned = body.action == "pin"
    await tx.execute("UPDATE notes SET pinned_by = $2 WHERE id = $1", note["id"], member.id if pinned else None)
    return NoteAnswer(number=note["number"], status=note["status"],
                      message=f"#{note['number']} is {'pinned: it always shows' if pinned else 'unpinned'}.")


async def _agree_flag(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    _author(note, member)
    await _open_flags(tx, note)
    await _hide(tx, note["id"])
    return NoteAnswer(number=note["number"], status=note["status"],
                      message=f"#{note['number']} is hidden as wrong (kept in history). Consider posting the "
                              "correct version, replacing it.")


async def _disagree_flag(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    _author(note, member)
    await _open_flags(tx, note)
    if not text:
        raise HTTPException(422, "Say why the note is right: it's shown next to the warning.")
    await tx.execute("UPDATE note_flags SET response = $2 WHERE note_id = $1 AND status = 'open'",
                     note["id"], _short(text, 500))
    return NoteAnswer(number=note["number"], status=note["status"],
                      message=f"Your side is shown next to the warning on #{note['number']}. It stays until a "
                              "person settles it.")


async def _uphold_flag(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    await _open_flags(tx, note)
    await _hide(tx, note["id"])
    return NoteAnswer(number=note["number"], status=note["status"],
                      message=f"#{note['number']} is hidden as wrong (kept in history).")


async def _dismiss_flag(tx, member, session_id, agent, note, text, body) -> NoteAnswer:
    await _open_flags(tx, note)
    await tx.execute("UPDATE note_flags SET status = 'dismissed', settled_at = now() "
                     "WHERE note_id = $1 AND status = 'open'", note["id"])
    return NoteAnswer(number=note["number"], status=note["status"],
                      message=f"The flags on #{note['number']} are dismissed: the warning is gone.")


_ACTIONS = {
    "take": _take, "update": _update, "finish": _finish, "drop": _drop, "answer": _answer,
    "confirm": _confirm, "agree": _agree, "reject": _reject, "bump": _bump, "approve": _approve, "pin": _pin, "unpin": _pin,
    "agree_flag": _agree_flag, "disagree_flag": _disagree_flag,
    "uphold_flag": _uphold_flag, "dismiss_flag": _dismiss_flag,
}


# --- Flagging ---

async def flag(db: Database, member: Member, session_id: UUID, number: int, body: FlagNote) -> NoteAnswer:
    """"This note is wrong." A warning at once; hidden when the author agrees, a second person flags it,
    or a person decides. Flagging your own note hides it straight away."""
    reason = _line(body.reason, 10, 500, "reason")
    async with db.transaction() as tx:
        await _lock(tx, member.project_id)
        agent = await sessions.touch(tx, member, session_id)
        note = await _note(tx, member.project_id, number)
        if note["hidden_at"] is not None:
            raise HTTPException(409, f"#{number} is already hidden as wrong.")
        if note["author"] == member.id:
            await _hide(tx, note["id"])
            return NoteAnswer(number=number, status=note["status"],
                              message=f"#{number} was yours, so it's hidden now (kept in history).")
        flaggers = {r["flagged_by"] for r in await tx.fetch(
            "SELECT flagged_by FROM note_flags WHERE note_id = $1 AND status = 'open'", note["id"])}
        if member.id in flaggers:
            raise HTTPException(409, f"You've already flagged #{number}.")
        await tx.execute(
            """INSERT INTO note_flags (project_id, note_id, flagged_by, agent, reason)
               VALUES ($1, $2, $3, $4, $5)""", member.project_id, note["id"], member.id, agent, reason)
        if flaggers:  # someone else had flagged it too: two people agree it's wrong
            await _hide(tx, note["id"])
            return NoteAnswer(number=number, status=note["status"],
                              message=f"A second person flagged #{number}, so it's hidden now (kept in history).")
    return NoteAnswer(number=number, status=note["status"],
                      message=f"#{number} now shows a warning with your reason. Its author is told; it's hidden "
                              "if they agree, a second person flags it, or a person decides. If you know the "
                              "right version, post it, replacing this one.")


# --- Recall: the short list, or chosen notes in full ---

LIST_SQL = """
SELECT n.*, a.name AS author_name, t.name AS taken_name, tm.name AS to_name, cm.name AS confirmed_name,
       (SELECT array_agg(l.to_file ORDER BY l.to_file) FROM note_links l
         WHERE l.note_id = n.id AND l.kind = 'about') AS files,
       (SELECT r.number FROM note_links l JOIN notes r ON r.id = l.to_note
         WHERE l.note_id = n.id AND l.kind = 'result_of') AS result_of,
       (SELECT json_agg(json_build_object('by', fm.name, 'reason', f.reason, 'response', f.response)
                        ORDER BY f.created_at)
          FROM note_flags f JOIN members fm ON fm.id = f.flagged_by
         WHERE f.note_id = n.id AND f.status = 'open') AS flags
FROM notes n
JOIN members a ON a.id = n.author
LEFT JOIN members t ON t.id = n.taken_by
LEFT JOIN members tm ON tm.id = n.to_member
LEFT JOIN members cm ON cm.id = n.confirmed_by
WHERE n.project_id = $1
"""


async def recall(db: Database, member: Member, body: Recall) -> NoteList | NotesFull:
    files = _files(body.files)
    async with db.connection() as conn:
        if body.notes:
            return await _full(conn, member, list(dict.fromkeys(body.notes)))
        days = body.since_days or await conn.fetchval("SELECT history_days FROM projects WHERE id = $1",
                                                      member.project_id)
        search = _like(body.search) if body.search and body.search.strip() else None
        rows = await conn.fetch(
            LIST_SQL + f"""
              AND n.hidden_at IS NULL AND n.replaced_by IS NULL AND n.status NOT IN {TIDIED}
              AND CASE WHEN $3::text IS NULL THEN
                    (n.kind = 'decision' AND n.status IN ('active', 'waiting'))
                    OR n.status IN ('open', 'taken')
                    OR n.pinned_by IS NOT NULL
                    OR n.updated_at > now() - $2::interval
                  ELSE n.title ILIKE $3 OR n.body ILIKE $3 OR coalesce(n.answer, '') ILIKE $3
                  END
            ORDER BY n.updated_at DESC, n.number DESC""",
            member.project_id, timedelta(days=days), search)

    decisions, open_, history = [], [], []
    for r in rows:
        line = _line_of(r, member)
        if body.kinds and line.kind not in body.kinds:
            continue
        if line.kind == "decision" and line.status in ("active", "waiting"):
            decisions.append(line)  # decisions apply everywhere, whatever the files
        elif line.status in ("open", "taken"):
            if line.for_me or _related(line.files, files):
                open_.append(line)
        elif _related(line.files, files) or line.pinned:
            history.append(line)
    decisions.sort(key=lambda n: not n.pinned)  # stable: newest first within each
    open_.sort(key=lambda n: (not n.for_me, not n.pinned))
    history.sort(key=lambda n: not n.pinned)

    total = len(decisions) + len(open_) + len(history)
    room = LIST_LIMIT
    decisions, room = decisions[:room], room - len(decisions[:room])
    open_, room = open_[:room], room - len(open_[:room])
    history = history[:room]
    shown = len(decisions) + len(open_) + len(history)
    return NoteList(decisions=decisions, open=open_, history=history, more=total - shown, since_days=days)


async def _full(conn, member: Member, numbers: list[int]) -> NotesFull:
    rows = await conn.fetch(LIST_SQL + " AND n.number = ANY($2::int[]) ORDER BY n.number",
                            member.project_id, numbers)
    found = []
    for r in rows:
        links = await conn.fetch(
            """SELECT l.kind, o.number FROM note_links l JOIN notes o ON o.id = l.to_note
               WHERE l.note_id = $1 AND l.to_note IS NOT NULL""", r["id"])
        results = await conn.fetch(
            """SELECT n.number FROM note_links l JOIN notes n ON n.id = l.note_id
               WHERE l.to_note = $1 AND l.kind = 'result_of' ORDER BY n.number""", r["id"])
        replaced_by = await conn.fetchval("SELECT number FROM notes WHERE id = $1", r["replaced_by"]) \
            if r["replaced_by"] else None
        found.append(NoteFull(
            line=_line_of(r, member, preview=False), body=r["body"], answer=r["answer"],
            answered_by=await _name(conn, r["answered_by"]), approved_by=await _name(conn, r["approved_by"]),
            closed_reason=r["closed_reason"],
            replaces=[x["number"] for x in links if x["kind"] == "replaces"],
            replaced_by=replaced_by,
            became=next((x["number"] for x in links if x["kind"] == "became"), None),
            results=[x["number"] for x in results], hidden=r["hidden_at"] is not None,
            edits=await conn.fetchval("SELECT count(*) FROM note_edits WHERE note_id = $1", r["id"]),
            claimed=await claims.claimed_for_task(conn, r["id"]) if r["kind"] == "task" else [],
            source=r["source"], confirm_note=r["confirm_note"]))
    seen = {n.line.number for n in found}
    return NotesFull(notes=found, missing=[n for n in numbers if n not in seen])


def _line_of(r, member: Member, preview: bool = True) -> NoteLine:
    answer = r["answer"]
    if preview and answer:
        answer = _short(" ".join(answer.split()), ANSWER_PREVIEW)
    title = shown_title(r["title"], r["body"]) if preview else r["title"]  # in full, the text follows anyway
    return NoteLine(
        number=r["number"], kind=r["kind"], status=r["status"], title=title, author=r["author_name"],
        agent=r["agent"], created_at=r["created_at"], updated_at=r["updated_at"], size=r["size"],
        taken_by=r["taken_name"], to=r["to_name"], files=list(r["files"] or []),
        pinned=r["pinned_by"] is not None, mine=r["author"] == member.id, for_me=r["to_member"] == member.id,
        answer=answer, result_of=r["result_of"], confirmed_by=r["confirmed_name"],
        flags=[FlagInfo(**f) for f in json.loads(r["flags"])] if r["flags"] else [])


def _related(note_files: list[str], asked: list[str]) -> bool:
    """Is a note about any of the asked files? A note about no file, or about the project's structure,
    is about everything. A folder covers the files in it."""
    if not asked or not note_files or STRUCTURE in note_files:
        return True
    for a in asked:
        for f in note_files:
            if a == f or a.startswith(f.rstrip("/") + "/") or f.startswith(a.rstrip("/") + "/"):
                return True
    return False


# --- Project settings: the decision mode and the history window ---

async def settings(db: Database, project_id: UUID, member: Member | None = None) -> ProjectSettingsNow:
    """The settings, who owns the project, and whether `member` may change them."""
    async with db.connection() as conn:
        row = await conn.fetchrow(
            """SELECT p.decision_mode, p.history_days, p.restore_approval, p.owner,
                      (SELECT o.name FROM members o WHERE o.project_id = p.id AND o.account_id = p.owner
                       ORDER BY o.joined_at LIMIT 1) AS owner_name,
                      (SELECT m.account_id FROM members m WHERE m.id = $2) AS account
               FROM projects p WHERE p.id = $1""", project_id, member.id if member else None)
    if row is None:
        raise HTTPException(404, "This project doesn't exist any more.")
    return ProjectSettingsNow(decision_mode=row["decision_mode"], history_days=row["history_days"],
                              restore_approval=row["restore_approval"],
                              owner=row["owner_name"] if row["owner"] is not None else None,
                              you_can_change=row["owner"] is None or row["owner"] == row["account"])


async def change_settings(db: Database, member: Member, body: ProjectSettings) -> ProjectSettingsNow:
    """Projects with an owner: only the owner. Projects made with plain codes have none: any member."""
    async with db.transaction() as tx:
        row = await tx.fetchrow(
            """SELECT p.owner, m.account_id FROM projects p JOIN members m ON m.project_id = p.id
               WHERE p.id = $1 AND m.id = $2 FOR UPDATE OF p""", member.project_id, member.id)
        if row is None:
            raise HTTPException(404, "This project doesn't exist any more.")
        if row["owner"] is not None and row["owner"] != row["account_id"]:
            raise HTTPException(403, "Only the project's owner can change its settings.")
        await tx.execute(
            """UPDATE projects SET decision_mode = coalesce($2, decision_mode),
                                   history_days = coalesce($3, history_days),
                                   restore_approval = coalesce($4, restore_approval) WHERE id = $1""",
            member.project_id, body.decision_mode, body.history_days, body.restore_approval)
    return await settings(db, member.project_id, member)


# --- Helpers ---

async def _lock(tx, project_id: UUID) -> None:
    await tx.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"relay-notes:{project_id}")


async def _mode(conn, project_id: UUID) -> str:
    return await conn.fetchval("SELECT decision_mode FROM projects WHERE id = $1", project_id)


async def _next_number(tx, project_id: UUID) -> int:
    return await tx.fetchval("SELECT coalesce(max(number), 0) + 1 FROM notes WHERE project_id = $1", project_id)


async def _insert(tx, member: Member, session_id: UUID, agent: str, kind: str, status: str, title: str,
                  text: str, size: str | None, to_member: UUID | None = None,
                  source: str | None = None) -> tuple[int, UUID]:
    row = await tx.fetchrow(
        """INSERT INTO notes (project_id, number, kind, status, title, body, size, author, agent, session_id,
                              to_member, source)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12) RETURNING number, id""",
        member.project_id, await _next_number(tx, member.project_id), kind, status, title, text, size,
        member.id, agent, session_id, to_member, source)
    return row["number"], row["id"]


async def _note(tx, project_id: UUID, number: int):
    note = await tx.fetchrow("SELECT * FROM notes WHERE project_id = $1 AND number = $2", project_id, number)
    if note is None:
        raise HTTPException(404, f"There's no note #{number} in this project.")
    return note


async def _link(tx, project_id: UUID, note_id: UUID, kind: str, to_note: UUID) -> None:
    await tx.execute("INSERT INTO note_links (project_id, note_id, kind, to_note) VALUES ($1, $2, $3, $4) "
                     "ON CONFLICT DO NOTHING", project_id, note_id, kind, to_note)


async def _link_files(tx, project_id: UUID, note_id: UUID, files: list[str]) -> None:
    if files:
        await tx.execute(
            """INSERT INTO note_links (project_id, note_id, kind, to_file)
               SELECT $1, $2, 'about', f FROM unnest($3::text[]) AS f ON CONFLICT DO NOTHING""",
            project_id, note_id, files)


async def _replaceable(tx, project_id: UUID, number: int, kind: str) -> UUID:
    old = await _note(tx, project_id, number)
    if old["kind"] != kind:
        raise HTTPException(422, f"#{number} is a {old['kind']}: a {kind} can only replace a {kind}.")
    if old["hidden_at"] is not None or old["replaced_by"] is not None or old["status"] not in ("active", "waiting"):
        raise HTTPException(422, f"#{number} isn't current, so there's nothing to replace.")
    return old["id"]


async def _apply_replaces(tx, note_id: UUID) -> None:
    """The note is now current: the notes it replaces step aside (kept in history)."""
    await tx.execute(
        """UPDATE notes SET replaced_by = $1, updated_at = now()
           WHERE id IN (SELECT to_note FROM note_links WHERE note_id = $1 AND kind = 'replaces')
             AND replaced_by IS NULL""", note_id)


async def _hide(tx, note_id: UUID) -> None:
    """Shown wrong: kept in history, gone from the list. Its open flags are closed as upheld."""
    await tx.execute("UPDATE notes SET hidden_at = now(), updated_at = now() WHERE id = $1", note_id)
    await tx.execute("UPDATE note_flags SET status = 'upheld', settled_at = now() "
                     "WHERE note_id = $1 AND status = 'open'", note_id)


async def _open_flags(tx, note) -> None:
    if not await tx.fetchval("SELECT count(*) FROM note_flags WHERE note_id = $1 AND status = 'open'", note["id"]):
        raise HTTPException(409, f"#{note['number']} has no open flags.")


async def _renew_claims(tx, session_id: UUID, files: list[str]) -> None:
    """Writing about a file you've claimed counts as using it: the 20 idle minutes start over."""
    if files:
        await tx.execute("UPDATE claims SET renewed_at = now() "
                         "WHERE session_id = $1 AND target = ANY($2::text[]) AND released_at IS NULL",
                         session_id, files)


async def _member_named(tx, project_id: UUID, name: str) -> UUID:
    found = await tx.fetchval(
        "SELECT id FROM members WHERE project_id = $1 AND lower(name) = lower($2) AND removed_at IS NULL",
        project_id, name.strip())
    if found is None:
        names = [r["name"] for r in await tx.fetch(
            "SELECT name FROM members WHERE project_id = $1 AND removed_at IS NULL ORDER BY name", project_id)]
        raise HTTPException(422, f"Nobody called {name!r} is in this project. Members: {', '.join(names)}.")
    return found


async def _name(conn, member_id: UUID | None) -> str | None:
    if member_id is None:
        return None
    return await conn.fetchval("SELECT name FROM members WHERE id = $1", member_id)


def _files(paths: list[str]) -> list[str]:
    """Files or folders a note is about, as project paths. A folder may end in "/"; it's stored without."""
    return claims._targets([p.strip().rstrip("/") or p for p in paths], refuse_empty=False)


def _kind(note, kind: str, verb: str) -> None:
    if note["kind"] != kind:
        raise HTTPException(409, f"#{note['number']} is a {note['kind']}; you can only {verb} a {kind}.")


def _taken_by_you(note, member: Member) -> None:
    if note["status"] != "taken" or note["taken_by"] != member.id:
        raise HTTPException(409, f"Take #{note['number']} before finishing it (it's {note['status']}"
                                 + (" by someone else" if note["status"] == "taken" else "") + ").")


def _author(note, member: Member) -> None:
    if note["author"] != member.id:
        raise HTTPException(409, f"Only #{note['number']}'s author can answer a flag on it.")


def _line(text: str, low: int, high: int, what: str) -> str:
    text = " ".join(text.split())
    if not low <= len(text) <= high:
        raise HTTPException(422, f"The {what} must be {low} to {high} characters.")
    return text


def _text(text: str, high: int, what: str) -> str:
    text = text.strip()
    if len(text) > high:
        raise HTTPException(422, f"The {what} must be at most {high} characters.")
    if any(not c.isprintable() and c not in "\n\t" for c in text):
        raise HTTPException(422, f"The {what} has characters that can't be shown.")
    return text


SHOWN_TITLE_MAX = 400  # characters of a result's text shown in lists when its title was cut


def shown_title(title: str, body: str | None) -> str:
    """The title for lists and briefings. A result's title is its text cut to TITLE_MAX (the
    database's limit for titles); then the start of its text is shown instead, up to
    SHOWN_TITLE_MAX. Agents in the Dec 20 test read "net change, averag..." and had to guess."""
    if body and title.endswith("...") and len(title) >= TITLE_MAX - 3:
        return _short(" ".join(body.split()), SHOWN_TITLE_MAX)
    return title


def _title_from(text: str) -> tuple[str, str]:
    """A result's title: its first line, shortened. The rest (or all of it, if shortened) is its text."""
    one_line = " ".join(text.split())
    if len(one_line) <= TITLE_MAX:
        return one_line, ""
    return one_line[:TITLE_MAX - 3].rstrip() + "...", text


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def _like(search: str) -> str:
    """A word search as an ILIKE pattern: % and _ are matched literally."""
    escaped = search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


# --- HTTP routes ---

router = APIRouter()


@router.post("/projects/{project_id}/sessions/{session_id}/notes")
async def post_route(project_id: UUID, session_id: UUID, body: PostNote, request: Request,
                     member: Member = Depends(project_member)) -> NoteAnswer:
    return await post(request.app.state.db, member, session_id, body)


@router.post("/projects/{project_id}/sessions/{session_id}/notes/{number}/respond")
async def respond_route(project_id: UUID, session_id: UUID, number: int, body: RespondToNote, request: Request,
                        member: Member = Depends(project_member)) -> NoteAnswer:
    return await respond(request.app.state.db, member, session_id, number, body)


@router.post("/projects/{project_id}/sessions/{session_id}/notes/{number}/flag")
async def flag_route(project_id: UUID, session_id: UUID, number: int, body: FlagNote, request: Request,
                     member: Member = Depends(project_member)) -> NoteAnswer:
    return await flag(request.app.state.db, member, session_id, number, body)


@router.post("/projects/{project_id}/notes/recall")
async def recall_route(project_id: UUID, body: Recall, request: Request,
                       member: Member = Depends(project_member)) -> NoteList | NotesFull:
    return await recall(request.app.state.db, member, body)


@router.get("/projects/{project_id}/settings")
async def settings_route(project_id: UUID, request: Request,
                         member: Member = Depends(project_member)) -> ProjectSettingsNow:
    return await settings(request.app.state.db, project_id, member)


@router.patch("/projects/{project_id}/settings")
async def change_settings_route(project_id: UUID, body: ProjectSettings, request: Request,
                                member: Member = Depends(project_member)) -> ProjectSettingsNow:
    return await change_settings(request.app.state.db, member, body)
