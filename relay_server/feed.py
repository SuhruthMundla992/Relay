"""Prompts: every prompt a person sends their agent, and what it led to. See feed.md and
planning/plan/shared_context.md ("Prompts").

The agent's hooks (relay hook, on the laptop) send three things:
1. the prompt, as the person sends it (secrets already removed on the laptop);
2. each file the agent edits during its turn;
3. the end of the turn.

What a prompt led to is stored as links, for the knowledge graph:
- `edited`: files the agent's hook saw it edit;
- `changed`: synced changes that came from it. Linked when the change is synced
  (sync.py calls link_change), because the laptop syncs a moment after the edit,
  often after the turn has ended. A change counts if it's by the same person, while
  the prompt's turn is open (or just ended), to a file the agent edited or a file
  its session has claimed (that catches files changed by shell commands);
- `task`: tasks its session claimed files for during the turn;
- `posted`: notes its session posted during the turn.

"During the turn" uses the server's clock only: from when the prompt arrived
(created_at) to when the end of the turn arrived (finished_at). Laptop clocks
drift, so the laptop's sent_at is kept for showing, never for matching.

Which session a prompt belongs to: the hook says, when it can find it ("matched").
If not, the server looks at the person's online sessions of that agent: exactly
one is a fair guess ("guessed"); two or more, and it records none rather than risk
a wrong link ("none"). Prompts are kept either way. When an edit or the turn's end
arrives and that session has ended (or there was none), the same guess runs again:
an agent can restart its MCP server, and Grok Build starts one first only to list its
tools, so the hook may have matched a session that closed seconds later.

The first edit of a file in a turn gets a note back (the edit hook passes it to the
model): what the team knows about the file (briefing.for_files), and, if the agent's
session hasn't claimed it, a reminder to claim it. Claims are what stop two agents
editing one file at once, and in the two-agent test (Dec 18) an agent went straight to
editing a file once its briefing said the teammate had released it.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from relay_core.schemas import (PROMPT_MAX, Briefing, PromptEdited, PromptFinished, PromptIn, PromptLinks, PromptSaved, TurnEnd,
                                PromptSharing)
from relay_server import briefing, claims, sessions, vault
from relay_server.auth import Member, project_member
from relay_server.db import Database

JUST_ENDED = timedelta(seconds=30)  # changes synced this soon after a turn ends still came from it
OPEN_TURN_MAX = timedelta(hours=2)  # a turn that never said it ended stops collecting changes


# --- Saving a prompt ---

async def add(db: Database, member: Member, body: PromptIn) -> PromptSaved:
    text = _text(body.text)
    agent = " ".join(body.agent.split())
    if not agent:
        raise HTTPException(422, "Say which agent the prompt went to.")
    async with db.transaction() as tx:
        old = await _saved(tx, member, body.client_id)
        if old is not None:
            return old  # sent again (e.g. after being offline): it's already here
        share = await tx.fetchval("SELECT share_prompts FROM members WHERE id = $1", member.id)
        session_id, match = await _session(tx, member, body.session_id, agent)
        # Numbers in order, one at a time per project ("prompt #52"): held until the transaction ends.
        await tx.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"relay-prompts:{member.project_id}")
        await tx.execute(
            """INSERT INTO prompts (project_id, number, client_id, member_id, session_id, session_match, agent,
                                    text, sealed_text, key_id, sent_at)
               VALUES ($1, (SELECT coalesce(max(number), 0) + 1 FROM prompts WHERE project_id = $1),
                       $2, $3, $4, $5, $6, $7, $8, $9, least($10, now()))   -- a laptop clock ahead: now
               ON CONFLICT (project_id, client_id) DO NOTHING""",
            member.project_id, body.client_id, member.id, session_id, match, agent,
            *vault.seal_prompt(text if share else None, member.project_id, body.client_id), body.sent_at)
        saved = await _saved(tx, member, body.client_id)
        if saved.session_id is None:
            return saved  # no session to brief (and to remember what it was shown)
        # The person's own prompt text is used to find files it names, shared or not.
        told = await briefing.for_prompt(tx, member, saved.session_id, text)
        return saved.model_copy(update={"briefing": told})


async def _session(tx, member: Member, given: UUID | None, agent: str) -> tuple[UUID | None, str]:
    if given is not None:
        found = await tx.fetchval("SELECT id FROM sessions WHERE id = $1 AND project_id = $2 AND member_id = $3",
                                  given, member.project_id, member.id)
        if found is not None:
            return found, "matched"
    # The hook couldn't say: this person's online session of this agent, if there's just one.
    found = await _only_live_session(tx, member, agent)
    return (found, "guessed") if found is not None else (None, "none")


async def _only_live_session(tx, member: Member, agent: str) -> UUID | None:
    """This person's one online session of this agent; None when there's none, or more than one
    (no link beats a wrong one)."""
    candidates = await tx.fetch(
        """SELECT id FROM sessions
           WHERE project_id = $1 AND member_id = $2 AND lower(agent) = lower($3)
             AND ended_at IS NULL AND last_seen > now() - $4::interval""",
        member.project_id, member.id, agent, sessions.OFFLINE_AFTER)
    return candidates[0]["id"] if len(candidates) == 1 else None


async def _relink(tx, member: Member, prompt, given: UUID | None = None):
    """The prompt again, moved to the session really running its turn when its own has ended.

    Grok Build starts an agent's MCP server once only to list its tools, and closes it within
    seconds; the prompt hook can match the prompt to that short-lived session, while the agent
    then works (claims, posts) through the one started next. Seen in the Dec 20 manual test:
    Relay told Sam his own claim was a teammate's. So when an edit, the turn's end or a
    get_briefing comes for a prompt whose session has ended (or that had none), it moves:

    - to `given`, the session the hook or relay mcp says runs the turn now, if that's this
      person's running session ("matched");
    - else to this person's one online session of the same agent, as a guess ("guessed"). A
      guess alone failed when a closed window's session still counted as online (Dec 20 re-test).

    Items the briefing showed the old session move with it, so they aren't shown twice."""
    if prompt["session_id"] is not None:
        ended = await tx.fetchval("SELECT ended_at IS NOT NULL FROM sessions WHERE id = $1", prompt["session_id"])
        if not ended:
            return prompt
    found, match = None, "matched"
    if given is not None:
        found = await tx.fetchval(
            "SELECT id FROM sessions WHERE id = $1 AND project_id = $2 AND member_id = $3 AND ended_at IS NULL",
            given, member.project_id, member.id)
    if found is None:
        found, match = await _only_live_session(tx, member, prompt["agent"]), "guessed"
    if found is None or found == prompt["session_id"]:
        return prompt
    if prompt["session_id"] is not None:
        await tx.execute(
            """INSERT INTO briefing_seen (session_id, item, seen_at)
               SELECT $2, item, seen_at FROM briefing_seen WHERE session_id = $1 ON CONFLICT DO NOTHING""",
            prompt["session_id"], found)
    return await tx.fetchrow("UPDATE prompts SET session_id = $2, session_match = $3 WHERE id = $1 RETURNING *",
                             prompt["id"], found, match)


async def _saved(tx, member: Member, client_id: UUID) -> PromptSaved | None:
    row = await tx.fetchrow("SELECT * FROM prompts WHERE project_id = $1 AND client_id = $2",
                            member.project_id, client_id)
    if row is None:
        return None
    if row["member_id"] != member.id:
        raise HTTPException(409, "That prompt id is already used by someone else's prompt.")
    return PromptSaved(prompt_id=row["id"], number=row["number"], session_id=row["session_id"],
                       session_match=row["session_match"], shared=row["text"] is not None or row["sealed_text"] is not None)


# --- What it led to ---

async def edited(db: Database, member: Member, client_id: UUID, body: PromptEdited) -> PromptLinks:
    files = claims._targets(body.files)
    async with db.transaction() as tx:
        prompt = await _relink(tx, member, await _prompt(tx, member, client_id), body.session_id)
        before = {r["to_file"] for r in await tx.fetch(
            "SELECT to_file FROM prompt_links WHERE prompt_id = $1 AND kind = 'edited'", prompt["id"])}
        await tx.execute(
            """INSERT INTO prompt_links (project_id, prompt_id, kind, to_file)
               SELECT $1, $2, 'edited', f FROM unnest($3::text[]) AS f ON CONFLICT DO NOTHING""",
            member.project_id, prompt["id"], files)
        await tx.execute("UPDATE prompts SET changed_files = true WHERE id = $1", prompt["id"])
        await _link_synced(tx, prompt)  # in case the laptop synced it before the hook said so
        links = await _links(tx, prompt["id"])
        first = [f for f in files if f not in before]  # the first edit of these files this turn
        if prompt["session_id"] is None or not first:
            return links
        remind = await _unclaimed(tx, member, prompt["session_id"], first)
        note = await briefing.for_files(tx, member, prompt["session_id"], first)
        return links.model_copy(update={"note": "\n\n".join(x for x in (remind, note) if x)})


async def _unclaimed(tx, member: Member, session_id: UUID, files: list[str]) -> str:
    """A reminder when the agent edited files its session hasn't claimed; empty when it has.
    Says who holds a file, if a teammate does."""
    rows = await tx.fetch(
        f"""SELECT c.target, c.session_id, m.name FROM claims c JOIN sessions s ON s.id = c.session_id
            JOIN members m ON m.id = s.member_id
            WHERE c.project_id = $1 AND {claims.active('$2', '$3')}""",
        member.project_id, sessions.OFFLINE_AFTER, claims.IDLE_AFTER)
    mine = [r["target"] for r in rows if r["session_id"] == session_id]
    missing = [f for f in files if not briefing._touches(mine, [f])]
    if not missing:
        return ""
    held = {f: r["name"] for f in missing for r in rows
            if r["session_id"] != session_id and briefing._touches([r["target"]], [f])}
    lines = [f"Relay: you edited {', '.join(missing)} without claiming "
             f"{'it' if len(missing) == 1 else 'them'}. Claim files before editing them (claim, with your plan "
             "or your task's number), so a teammate's agent can't edit them at the same time."]
    for path, name in held.items():
        lines.append(f"{name}'s agent holds {path}: stop editing it and ask your person how to go on.")
    return " ".join(lines)


async def finished(db: Database, member: Member, client_id: UUID, session_id: UUID | None = None) -> PromptLinks:
    async with db.transaction() as tx:
        prompt = await _relink(tx, member, await _prompt(tx, member, client_id), session_id)
        if prompt["finished_at"] is None:  # the first end counts; saying it twice changes nothing
            prompt = await tx.fetchrow("UPDATE prompts SET finished_at = now() WHERE id = $1 RETURNING *",
                                       prompt["id"])
        await _link_synced(tx, prompt)
        if prompt["session_id"] is not None:
            # Tasks its session claimed files for during the turn.
            await tx.execute(
                """INSERT INTO prompt_links (project_id, prompt_id, kind, to_note)
                   SELECT DISTINCT $1::uuid, $2::uuid, 'task', c.task_id FROM claims c
                   WHERE c.session_id = $3 AND c.task_id IS NOT NULL
                     AND greatest(c.claimed_at, c.renewed_at) BETWEEN $4 AND $5
                   ON CONFLICT DO NOTHING""",
                member.project_id, prompt["id"], prompt["session_id"], prompt["created_at"],
                prompt["finished_at"] + JUST_ENDED)
            # Notes its session posted during the turn.
            await tx.execute(
                """INSERT INTO prompt_links (project_id, prompt_id, kind, to_note)
                   SELECT $1::uuid, $2::uuid, 'posted', n.id FROM notes n
                   WHERE n.project_id = $1 AND n.session_id = $3 AND n.created_at BETWEEN $4 AND $5
                   ON CONFLICT DO NOTHING""",
                member.project_id, prompt["id"], prompt["session_id"], prompt["created_at"],
                prompt["finished_at"] + JUST_ENDED)
        return await _links(tx, prompt["id"])


async def link_change(tx, project_id: UUID, version: int, path: str, author: UUID) -> None:
    """A change was just synced (sync.py, in the same transaction): link it to the prompts of its
    author whose turn is open (or just ended) and that edited the file or whose session claimed it."""
    await tx.execute(
        f"""WITH linked AS (
                INSERT INTO prompt_links (project_id, prompt_id, kind, to_version)
                SELECT p.project_id, p.id, 'changed', $2 FROM prompts p
                WHERE {_OPEN_FOR_CHANGES}
                ON CONFLICT DO NOTHING
                RETURNING prompt_id)
            UPDATE prompts SET changed_files = true WHERE id IN (SELECT prompt_id FROM linked)""",
        project_id, version, path, author, JUST_ENDED, OPEN_TURN_MAX)


# Prompt p (of project $1, by member $4) is collecting changes to path $3, synced now.
_OPEN_FOR_CHANGES = """
    p.project_id = $1 AND p.member_id = $4
    AND p.created_at > now() - $6::interval
    AND (p.finished_at IS NULL OR p.finished_at > now() - $5::interval)
    AND (EXISTS (SELECT 1 FROM prompt_links e WHERE e.prompt_id = p.id AND e.kind = 'edited' AND e.to_file = $3)
         OR EXISTS (SELECT 1 FROM claims c WHERE c.session_id = p.session_id AND c.target = $3
                    AND (c.released_at IS NULL OR c.released_at >= p.created_at)))
"""


async def _link_synced(tx, prompt) -> None:
    """Link changes already synced during this prompt's turn, to files it edited or its session claimed."""
    end = prompt["finished_at"] + JUST_ENDED if prompt["finished_at"] else None
    await tx.execute(
        """WITH linked AS (
               INSERT INTO prompt_links (project_id, prompt_id, kind, to_version)
               SELECT ch.project_id, $2::uuid, 'changed', ch.version FROM changes ch
               WHERE ch.project_id = $1 AND ch.author = $3 AND ch.created_at >= $4
                 AND ($5::timestamptz IS NULL OR ch.created_at <= $5)
                 AND (EXISTS (SELECT 1 FROM prompt_links e
                              WHERE e.prompt_id = $2 AND e.kind = 'edited' AND e.to_file = ch.path)
                      OR EXISTS (SELECT 1 FROM claims c WHERE c.session_id = $6 AND c.target = ch.path
                                 AND c.claimed_at <= ch.created_at
                                 AND (c.released_at IS NULL OR c.released_at >= ch.created_at)))
               ON CONFLICT DO NOTHING
               RETURNING prompt_id)
           UPDATE prompts SET changed_files = true WHERE id IN (SELECT prompt_id FROM linked)""",
        prompt["project_id"], prompt["id"], prompt["member_id"], prompt["created_at"], end, prompt["session_id"])


async def _links(conn, prompt_id: UUID) -> PromptLinks:
    rows = await conn.fetch(
        """SELECT l.kind, l.to_file, l.to_version, n.number FROM prompt_links l
           LEFT JOIN notes n ON n.id = l.to_note WHERE l.prompt_id = $1""", prompt_id)
    changed = await conn.fetchval("SELECT changed_files FROM prompts WHERE id = $1", prompt_id)
    pick = lambda kind, key: sorted(r[key] for r in rows if r["kind"] == kind)  # noqa: E731
    return PromptLinks(changed_files=changed, edited=pick("edited", "to_file"), changes=pick("changed", "to_version"),
                       tasks=pick("task", "number"), posted=pick("posted", "number"))


async def _prompt(tx, member: Member, client_id: UUID):
    row = await tx.fetchrow("SELECT * FROM prompts WHERE project_id = $1 AND client_id = $2 AND member_id = $3",
                            member.project_id, client_id, member.id)
    if row is None:
        raise HTTPException(404, "No such prompt of yours in this project. Send the prompt first.")
    return row


async def turn_end(db: Database, member: Member, client_id: UUID, session_id: UUID | None = None) -> TurnEnd:
    """The agent is about to end the turn of this prompt: what teammates still need from it (#50).
    The stop hook asks before saying "finished"; anything here keeps the turn going."""
    async with db.transaction() as tx:
        prompt = await _prompt(tx, member, client_id)
        # The session running the turn now, as the hook says, if it's this person's; else the prompt's.
        # Nothing is moved here: the turn's end ("finished") does that.
        mine = session_id and await tx.fetchval(
            "SELECT id FROM sessions WHERE id = $1 AND project_id = $2 AND member_id = $3 AND ended_at IS NULL",
            session_id, member.project_id, member.id)
        running = mine or prompt["session_id"]
        if running is None:
            return TurnEnd()  # no session: nothing to remember what was said, so say nothing
        return TurnEnd(text=await briefing.for_turn_end(tx, member, running, str(client_id)))


# --- A briefing on request (agents whose prompt hook can't add context call get_briefing) ---

async def briefing_now(db: Database, member: Member, session_id: UUID, prompt: UUID | None = None) -> Briefing:
    """prompt: the turn whose waiting briefing relay mcp just handed over (Grok Build). Moved to
    this session first, with what it was shown, so this briefing doesn't repeat it."""
    async with db.transaction() as tx:
        await sessions.touch(tx, member, session_id)  # the caller's running session; counts as a heartbeat
        if prompt is not None:
            row = await tx.fetchrow("SELECT * FROM prompts WHERE project_id = $1 AND client_id = $2 AND member_id = $3",
                                    member.project_id, prompt, member.id)
            if row is not None:
                await _relink(tx, member, row, session_id)
        return Briefing(text=await briefing.for_prompt(tx, member, session_id, None))


# --- Sharing on or off, per person per project ---

async def sharing(db: Database, member: Member) -> PromptSharing:
    async with db.connection() as conn:
        return PromptSharing(share=await conn.fetchval("SELECT share_prompts FROM members WHERE id = $1",
                                                       member.id))


async def change_sharing(db: Database, member: Member, body: PromptSharing) -> PromptSharing:
    async with db.connection() as conn:
        await conn.execute("UPDATE members SET share_prompts = $2 WHERE id = $1", member.id, body.share)
    return body


def _text(text: str) -> str:
    text = text.strip()
    if not text:
        raise HTTPException(422, "The prompt is empty.")
    if any(not c.isprintable() and c not in "\n\t" for c in text):
        text = "".join(c if c.isprintable() or c in "\n\t" else " " for c in text)
    return text if len(text) <= PROMPT_MAX else text[:PROMPT_MAX - 3].rstrip() + "..."


# --- HTTP routes ---

router = APIRouter()


@router.post("/projects/{project_id}/prompts")
async def add_route(project_id: UUID, body: PromptIn, request: Request,
                    member: Member = Depends(project_member)) -> PromptSaved:
    return await add(request.app.state.db, member, body)


@router.post("/projects/{project_id}/prompts/{client_id}/edited")
async def edited_route(project_id: UUID, client_id: UUID, body: PromptEdited, request: Request,
                       member: Member = Depends(project_member)) -> PromptLinks:
    return await edited(request.app.state.db, member, client_id, body)


@router.post("/projects/{project_id}/prompts/{client_id}/finished")
async def finished_route(project_id: UUID, client_id: UUID, request: Request, body: PromptFinished | None = None,
                         member: Member = Depends(project_member)) -> PromptLinks:
    return await finished(request.app.state.db, member, client_id, body.session_id if body else None)


@router.post("/projects/{project_id}/prompts/{client_id}/turn-end")
async def turn_end_route(project_id: UUID, client_id: UUID, request: Request, body: PromptFinished | None = None,
                         member: Member = Depends(project_member)) -> TurnEnd:
    return await turn_end(request.app.state.db, member, client_id, body.session_id if body else None)


@router.get("/projects/{project_id}/sessions/{session_id}/briefing")
async def briefing_route(project_id: UUID, session_id: UUID, request: Request, prompt: UUID | None = None,
                         member: Member = Depends(project_member)) -> Briefing:
    return await briefing_now(request.app.state.db, member, session_id, prompt)


@router.get("/projects/{project_id}/prompt-sharing")
async def sharing_route(project_id: UUID, request: Request,
                        member: Member = Depends(project_member)) -> PromptSharing:
    return await sharing(request.app.state.db, member)


@router.patch("/projects/{project_id}/prompt-sharing")
async def change_sharing_route(project_id: UUID, body: PromptSharing, request: Request,
                               member: Member = Depends(project_member)) -> PromptSharing:
    return await change_sharing(request.app.state.db, member, body)
