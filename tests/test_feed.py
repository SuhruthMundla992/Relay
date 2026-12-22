"""Tests for relay_server/feed.py: prompts and what they led to. See planning/plan/tests/test_feed.md.

The database tests run with: pytest --db
"""

import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute
from test_database import World

from relay_core.schemas import (PROMPT_MAX, ClaimRequest, PostNote, PromptEdited, PromptIn, PromptSharing,
                                SessionStart)
from relay_server import claims, feed, notes, sessions, vault
from relay_server.auth import project_member

real_db = pytest.mark.real_db


# --- No database needed ---

def test_every_prompt_route_checks_membership():
    routes = [r for r in feed.router.routes if isinstance(r, APIRoute)]
    assert len(routes) == 7  # six for prompts (one is the turn's end check), one for get_briefing
    for route in routes:
        assert "{project_id}" in route.path
        assert project_member in [d.call for d in route.dependant.dependencies], route.path


def test_prompt_text_is_trimmed_and_capped():
    assert feed._text("  fix the login bug \n") == "fix the login bug"
    long = feed._text("x" * (PROMPT_MAX * 2))
    assert len(long) == PROMPT_MAX and long.endswith("...")
    assert feed._text("tab\there\x07bell") == "tab\there bell"
    with pytest.raises(HTTPException) as e:
        feed._text("   ")
    assert e.value.status_code == 422


# --- With a database ---

@pytest.fixture
async def w(db):
    return await World(db).setup()


def now():
    return datetime.now(timezone.utc)


async def start(w, who, agent="Claude Code"):
    return (await sessions.start(w.db, who, SessionStart(agent=agent, doing="working"))).session_id


async def send(w, who, text="fix the login bug", session_id=None, agent="Claude Code", client_id=None,
               sent_at=None):
    """Send a prompt like the hook does. Returns (client_id, PromptSaved)."""
    client_id = client_id or uuid.uuid4()
    saved = await feed.add(w.db, who, PromptIn(client_id=client_id, agent=agent, session_id=session_id,
                                               text=text, sent_at=sent_at or now()))
    return client_id, saved


async def edit(w, who, client_id, *files):
    return await feed.edited(w.db, who, client_id, PromptEdited(files=list(files)))


async def finish(w, who, client_id):
    return await feed.finished(w.db, who, client_id)


async def links(w, client_id):
    prompt_id = await w.val("SELECT id FROM prompts WHERE project_id = $1 AND client_id = $2", w.id, client_id)
    async with w.db.connection() as conn:
        return await feed._links(conn, prompt_id)


async def task_and_claim(w, who, session_id, *files):
    number = (await notes.post(w.db, who, session_id, PostNote(
        kind="task", title="Login", body="fix the login bug in these files"))).number
    await claims.claim(w.db, who, session_id, ClaimRequest(targets=list(files), task=number))
    return number


@real_db
async def test_a_prompt_with_its_session_is_matched_and_sending_it_again_stores_it_once(w):
    alex = await start(w, w.alex)
    client_id, saved = await send(w, w.alex, session_id=alex)
    assert (saved.session_id, saved.session_match, saved.shared) == (alex, "matched", True)
    _, again = await send(w, w.alex, session_id=alex, client_id=client_id, text="a different text")
    assert again == saved
    row = await w.row("SELECT * FROM prompts WHERE project_id = $1", w.id)
    assert row["text"] is None  # sealed (vault.py)
    assert (vault.prompt_text(row), row["agent"], row["changed_files"]) == ("fix the login bug", "Claude Code", False)


@real_db
async def test_one_online_session_of_that_agent_is_a_fair_guess(w):
    cursor = await start(w, w.alex, agent="Cursor")
    await start(w, w.alex, agent="Claude Code")  # another agent: not a candidate
    await start(w, w.sam, agent="Cursor")  # someone else's: not a candidate
    _, saved = await send(w, w.alex, agent="cursor")
    assert (saved.session_id, saved.session_match) == (cursor, "guessed")


@real_db
async def test_two_sessions_of_that_agent_means_no_session_rather_than_a_wrong_one(w):
    await start(w, w.alex)
    await start(w, w.alex)
    _, saved = await send(w, w.alex)
    assert (saved.session_id, saved.session_match) == (None, "none")


@real_db
async def test_no_online_session_means_none(w):
    alex = await start(w, w.alex)
    await w.val("UPDATE sessions SET started_at = started_at - interval '10 minutes', "
                "last_seen = last_seen - interval '10 minutes' WHERE id = $1 RETURNING 1", alex)
    _, saved = await send(w, w.alex)
    assert saved.session_match == "none"


@real_db
async def test_someone_elses_session_isnt_used(w):
    sam = await start(w, w.sam)
    alex = await start(w, w.alex)
    _, saved = await send(w, w.alex, session_id=sam)  # e.g. a stale file on the laptop
    assert (saved.session_id, saved.session_match) == (alex, "guessed")


@real_db
async def test_someone_elses_prompt_id_is_refused(w):
    client_id, _ = await send(w, w.alex)
    with pytest.raises(HTTPException) as e:
        await send(w, w.sam, client_id=client_id)
    assert e.value.status_code == 409
    for work in (edit(w, w.sam, client_id, "a.py"), finish(w, w.sam, client_id)):
        with pytest.raises(HTTPException) as e:
            await work
        assert e.value.status_code == 404


@real_db
async def test_a_laptop_clock_ahead_is_stored_as_now(w):
    await send(w, w.alex, sent_at=now() + timedelta(hours=3))
    assert await w.val("SELECT sent_at <= now() FROM prompts WHERE project_id = $1", w.id)


@real_db
async def test_turning_sharing_off_keeps_the_prompt_but_not_its_text(w):
    assert (await feed.sharing(w.db, w.alex)).share
    await feed.change_sharing(w.db, w.alex, PromptSharing(share=False))
    assert not (await feed.sharing(w.db, w.alex)).share
    assert (await feed.sharing(w.db, w.sam)).share  # per person
    client_id, saved = await send(w, w.alex)
    assert not saved.shared
    assert await w.val("SELECT text FROM prompts WHERE project_id = $1", w.id) is None
    assert await w.val("SELECT sealed_text FROM prompts WHERE project_id = $1", w.id) is None
    await edit(w, w.alex, client_id, "a.py")  # still linked to what it changed
    assert (await links(w, client_id)).edited == ["a.py"]


@real_db
async def test_an_edited_file_links_its_synced_change(w):
    alex = await start(w, w.alex)
    client_id, _ = await send(w, w.alex, session_id=alex)
    reply = await edit(w, w.alex, client_id, "src/auth.py")
    assert reply.changed_files and reply.edited == ["src/auth.py"]

    mine = await w.publish(w.alex, "src/auth.py", b"login\n")  # the laptop syncs it a moment later
    await w.publish(w.alex, "notes.txt", b"not the agent's\n")  # a file it didn't edit or claim
    await w.publish(w.sam, "src/auth.py", b"login\nsam\n", base=mine.version)  # someone else's change
    assert (await links(w, client_id)).changes == [mine.version]


@real_db
async def test_a_change_synced_before_the_hook_says_so_is_still_linked(w):
    client_id, _ = await send(w, w.alex)
    synced = await w.publish(w.alex, "a.py", b"x\n")
    await edit(w, w.alex, client_id, "a.py")
    assert (await links(w, client_id)).changes == [synced.version]


@real_db
async def test_claimed_files_catch_changes_made_by_shell_commands(w):
    alex = await start(w, w.alex)
    client_id, _ = await send(w, w.alex, session_id=alex)
    await task_and_claim(w, w.alex, alex, "package.json")
    synced = await w.publish(w.alex, "package.json", b"{}\n")  # e.g. `npm init`: no edit hook
    found = await links(w, client_id)
    assert found.changes == [synced.version] and found.changed_files


@real_db
async def test_finishing_links_the_tasks_and_notes_of_the_turn(w):
    alex = await start(w, w.alex)
    before = (await notes.post(w.db, w.alex, alex, PostNote(kind="question", title="An older question"))).number
    client_id, _ = await send(w, w.alex, session_id=alex)
    number = await task_and_claim(w, w.alex, alex, "src/auth.py")
    fact = (await notes.post(w.db, w.alex, alex, PostNote(kind="fact", title="Callback is /auth/cb",
                                                          source="src/auth.py, callback()"))).number
    reply = await finish(w, w.alex, client_id)
    assert reply.tasks == [number] and reply.posted == [number, fact]
    assert before not in reply.posted
    # Finishing twice changes nothing.
    assert await finish(w, w.alex, client_id) == reply


@real_db
async def test_a_prompt_whose_session_ended_moves_to_the_one_running_its_turn(w):
    # Grok Build: an MCP server started only to list tools (the hook matched it), then the real one.
    probe = await start(w, w.alex, agent="Grok Build")
    client_id, saved = await send(w, w.alex, session_id=probe, agent="Grok Build")
    assert saved.session_id == probe
    await sessions.end(w.db, w.alex, probe)
    real = await start(w, w.alex, agent="Grok Build")
    await task_and_claim(w, w.alex, real, "api.py")
    reply = await edit(w, w.alex, client_id, "api.py")
    assert "without claiming" not in (reply.note or "")  # its own claim, not a teammate's
    row = await w.row("SELECT session_id, session_match FROM prompts WHERE client_id = $1", client_id)
    assert (row["session_id"], row["session_match"]) == (real, "guessed")


@real_db
async def test_finishing_also_moves_a_prompt_off_an_ended_session(w):
    probe = await start(w, w.alex, agent="Grok Build")
    client_id, _ = await send(w, w.alex, session_id=probe, agent="Grok Build")
    await sessions.end(w.db, w.alex, probe)
    real = await start(w, w.alex, agent="Grok Build")
    number = await task_and_claim(w, w.alex, real, "api.py")
    assert (await finish(w, w.alex, client_id)).tasks == [number]  # the real session's task is linked


@real_db
async def test_the_session_the_hook_names_wins_over_a_guess(w):
    # Dec 20 re-test: a closed window's session still counted as online, so two sessions could
    # be guessed at; the hook names the one running the turn.
    old_window = await start(w, w.alex, agent="Grok Build")
    probe = await start(w, w.alex, agent="Grok Build")
    client_id, _ = await send(w, w.alex, session_id=probe, agent="Grok Build")
    await sessions.end(w.db, w.alex, probe)
    real = await start(w, w.alex, agent="Grok Build")
    await task_and_claim(w, w.alex, real, "api.py")
    reply = await feed.edited(w.db, w.alex, client_id, PromptEdited(files=["api.py"], session_id=real))
    assert "without claiming" not in (reply.note or "")
    row = await w.row("SELECT session_id, session_match FROM prompts WHERE client_id = $1", client_id)
    assert (row["session_id"], row["session_match"]) == (real, "matched")
    assert old_window != real


@real_db
async def test_a_named_session_that_isnt_yours_or_has_ended_is_ignored(w):
    probe = await start(w, w.alex, agent="Grok Build")
    client_id, _ = await send(w, w.alex, session_id=probe, agent="Grok Build")
    await sessions.end(w.db, w.alex, probe)
    sams = await start(w, w.sam, agent="Grok Build")
    await feed.finished(w.db, w.alex, client_id, sams)  # someone else's: not used, and no guess to make
    assert await w.val("SELECT session_id FROM prompts WHERE client_id = $1", client_id) == probe


@real_db
async def test_a_briefing_for_a_named_prompt_moves_it_and_doesnt_repeat_what_it_showed(w):
    await notes.post(w.db, w.sam, await start(w, w.sam), PostNote(
        kind="decision", title="Quantities are positive integers", body="zero and negatives are refused"))
    probe = await start(w, w.alex, agent="Grok Build")
    client_id, saved = await send(w, w.alex, session_id=probe, agent="Grok Build")
    assert "Quantities are positive" in (saved.briefing or "")  # shown at the prompt, to the probe's session
    await sessions.end(w.db, w.alex, probe)
    real = await start(w, w.alex, agent="Grok Build")
    told = await feed.briefing_now(w.db, w.alex, real, client_id)
    assert "Quantities are positive" not in told.text  # already shown: the marks moved with the prompt
    assert await w.val("SELECT session_id FROM prompts WHERE client_id = $1", client_id) == real


@real_db
async def test_a_prompt_stays_on_its_session_while_that_runs(w):
    alex = await start(w, w.alex)
    client_id, _ = await send(w, w.alex, session_id=alex)
    await start(w, w.alex, agent="Grok Build")  # another agent's session: never a candidate anyway
    await edit(w, w.alex, client_id, "a.py")
    await finish(w, w.alex, client_id)
    assert await w.val("SELECT session_id FROM prompts WHERE client_id = $1", client_id) == alex


@real_db
async def test_an_ended_session_with_two_live_ones_left_is_not_guessed(w):
    alex = await start(w, w.alex)
    client_id, _ = await send(w, w.alex, session_id=alex)
    await sessions.end(w.db, w.alex, alex)
    await start(w, w.alex)
    await start(w, w.alex)  # two windows of the same agent: no guess beats a wrong one
    await edit(w, w.alex, client_id, "a.py")
    assert await w.val("SELECT session_id FROM prompts WHERE client_id = $1", client_id) == alex


@real_db
async def test_a_turn_that_ended_stops_collecting_changes(w):
    client_id, _ = await send(w, w.alex)
    await edit(w, w.alex, client_id, "a.py")
    await finish(w, w.alex, client_id)
    soon = await w.publish(w.alex, "a.py", b"synced just after\n")  # within 30 s: still from it
    await w.val("UPDATE prompts SET created_at = created_at - interval '5 minutes', "
                "finished_at = finished_at - interval '5 minutes' WHERE project_id = $1 RETURNING 1", w.id)
    await w.publish(w.alex, "a.py", b"much later\n", base=soon.version)
    assert (await links(w, client_id)).changes == [soon.version]


@real_db
async def test_a_prompt_with_no_end_stops_collecting_after_two_hours(w):
    client_id, _ = await send(w, w.alex)
    await edit(w, w.alex, client_id, "a.py")
    await w.val("UPDATE prompts SET created_at = created_at - interval '3 hours' WHERE project_id = $1 "
                "RETURNING 1", w.id)
    await w.publish(w.alex, "a.py", b"x\n")
    assert (await links(w, client_id)).changes == []


@real_db
async def test_two_windows_each_get_their_own_changes(w):
    login, api = await start(w, w.alex), await start(w, w.alex)
    first, _ = await send(w, w.alex, session_id=login, text="fix the login bug")
    second, _ = await send(w, w.alex, session_id=api, text="add the orders API")
    await edit(w, w.alex, first, "auth.py")
    await edit(w, w.alex, second, "api.py")
    a = await w.publish(w.alex, "auth.py", b"a\n")
    b = await w.publish(w.alex, "api.py", b"b\n")
    assert (await links(w, first)).changes == [a.version]
    assert (await links(w, second)).changes == [b.version]


@real_db
async def test_prompts_never_cross_projects(w, db):
    other = await World(db).setup()
    client_id, _ = await send(w, w.alex)
    await edit(w, w.alex, client_id, "a.py")
    await other.publish(other.alex, "a.py", b"x\n")
    assert (await links(w, client_id)).changes == []
    with pytest.raises(HTTPException) as e:
        await edit(other, other.alex, client_id, "a.py")
    assert e.value.status_code == 404


@real_db
async def test_the_database_keeps_a_prompts_session_honest(w):
    with pytest.raises(Exception, match="check"):
        await w.val("""INSERT INTO prompts (project_id, number, client_id, member_id, session_match, agent, sent_at)
                       VALUES ($1, 1, $2, $3, 'matched', 'Claude Code', now()) RETURNING id""",
                    w.id, uuid.uuid4(), w.alex.id)


# --- Over HTTP ---

@pytest.fixture
async def http(w):
    app = FastAPI()
    app.state.db = w.db
    app.include_router(feed.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


@real_db
async def test_prompts_over_http(w, http):
    headers = {"Authorization": f"Bearer {w.alex_token}"}
    base = f"/projects/{w.id}/prompts"
    client_id = str(uuid.uuid4())
    reply = await http.post(base, json={"client_id": client_id, "agent": "Codex", "text": "add tests",
                                        "sent_at": now().isoformat()}, headers=headers)
    assert reply.status_code == 200 and reply.json()["session_match"] == "none"
    reply = await http.post(f"{base}/{client_id}/edited", json={"files": ["tests/test_a.py"]}, headers=headers)
    assert reply.json()["edited"] == ["tests/test_a.py"]
    reply = await http.post(f"{base}/{client_id}/edited", json={"files": ["../outside"]}, headers=headers)
    assert reply.status_code == 422
    reply = await http.post(f"{base}/{client_id}/finished", headers=headers)
    assert reply.status_code == 200 and reply.json()["changed_files"]
    reply = await http.patch(f"/projects/{w.id}/prompt-sharing", json={"share": False}, headers=headers)
    assert reply.json() == {"share": False}
    reply = await http.post(base, json={"client_id": client_id, "agent": "Codex", "text": "x",
                                        "sent_at": now().isoformat()})
    assert reply.status_code == 401
