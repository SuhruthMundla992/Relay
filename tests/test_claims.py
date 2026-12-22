"""Tests for relay_server/claims.py. See planning/plan/tests/test_claims.md.

The database tests run with: pytest --db
"""

import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute
from test_database import World

from relay_core.schemas import (STRUCTURE, ClaimRequest, PostNote, Recall, ReleaseRequest, RespondToNote,
                                SessionStart, SessionUpdate)
from relay_server import claims, notes, sessions
from relay_server.auth import project_member

real_db = pytest.mark.real_db


# --- No database needed ---

def test_every_claim_route_checks_membership():
    routes = [r for r in claims.router.routes if isinstance(r, APIRoute)]
    assert len(routes) == 2
    for route in routes:
        assert "{project_id}" in route.path
        assert project_member in [d.call for d in route.dependant.dependencies], route.path


@pytest.mark.parametrize("target", ["", "/etc/passwd", "../outside.py", "a/../b.py", "C:\\x.py", ".relay/x", "a\nb"])
def test_bad_targets_are_refused(target):
    with pytest.raises(HTTPException) as e:
        claims._targets([target])
    assert e.value.status_code == 422


def test_a_claims_plan_is_its_tasks_title_and_text_on_one_line_with_a_limit():
    row = {"number": 4, "title": "Google login", "body": "  Add Google login.\n  Won't touch   email.  ",
           "intent": None}
    assert claims._plan_of(row) == "#4 Google login: Add Google login. Won't touch email."
    long = claims._plan_of({**row, "body": "word " * 200})
    assert len(long) <= 500 and long.endswith("...")
    assert claims._plan_of({"number": None, "intent": "a claim made before 007"}) == "a claim made before 007"


def test_targets_are_trimmed_and_duplicates_dropped():
    assert claims._targets([" src/a.py ", "src/a.py", STRUCTURE, "b.py"]) == ["src/a.py", STRUCTURE, "b.py"]


# --- With a database ---

@pytest.fixture
async def w(db):
    return await World(db).setup()


async def start(w, who, doing="working"):
    return (await sessions.start(w.db, who, SessionStart(agent="Claude Code", doing=doing))).session_id


async def task(w, who, session_id, plan="tidy up this file and add tests", title="Tidy up"):
    """Post a task with this plan: claims are made for it."""
    return (await notes.post(w.db, who, session_id, PostNote(kind="task", title=title, body=plan))).number


async def take(w, who, session_id, *targets, intent="tidy up this file and add tests", task_number=None):
    """Claim for a task: a new one with `intent` as its plan, unless task_number is given."""
    number = task_number or await task(w, who, session_id, intent)
    return await claims.claim(w.db, who, session_id, ClaimRequest(targets=list(targets), task=number))


async def held(w):
    """{target: who} from the board."""
    board = await sessions.board(w.db, w.id)
    return {c.target: s.name for s in board.sessions for c in s.claims}


async def age_claims(w, session_id, minutes):
    await w.val("UPDATE claims SET claimed_at = claimed_at - make_interval(mins => $2), "
                "renewed_at = renewed_at - make_interval(mins => $2) WHERE session_id = $1 RETURNING 1",
                session_id, minutes)


async def silence(w, session_id, minutes):
    await w.val("UPDATE sessions SET started_at = started_at - make_interval(mins => $2), "
                "last_seen = last_seen - make_interval(mins => $2) WHERE id = $1 RETURNING 1", session_id, minutes)


@real_db
async def test_a_free_file_is_granted_and_shows_on_the_board(w):
    alex = await start(w, w.alex)
    reply = await take(w, w.alex, alex, "src/auth.py", intent="add Google login to the sign-in page")
    assert reply.granted and reply.targets == ["src/auth.py"] and reply.taken == []
    assert reply.task == 1 and reply.took_task  # Alex's own open task: claiming took it
    [entry] = (await sessions.board(w.db, w.id)).sessions
    assert [(c.target, c.intent, c.task) for c in entry.claims] == \
        [("src/auth.py", "#1 Tidy up: add Google login to the sign-in page", 1)]


@real_db
async def test_a_taken_file_is_refused_with_who_and_their_plan(w):
    alex, sam = await start(w, w.alex, doing="login page"), await start(w, w.sam)
    await take(w, w.alex, alex, "src/auth.py", intent="add Google login to the sign-in page")
    reply = await take(w, w.sam, sam, "src/auth.py")
    assert not reply.granted and reply.targets == []
    [holder] = reply.taken
    assert (holder.target, holder.name, holder.intent, holder.doing, holder.task) == \
        ("src/auth.py", "Alex", "#1 Tidy up: add Google login to the sign-in page", "login page", 1)


@real_db
async def test_a_claim_names_files_a_teammate_just_changed(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    await w.publish(w.sam, "src/api.py", b"one\n")
    await w.publish(w.sam, "src/api.py", b"two\n", 1)
    await w.publish(w.sam, "srcfile.py", b"not in src\n")
    await w.publish(w.alex, "src/mine.py", b"my own\n")
    reply = await take(w, w.alex, alex, "src/api.py", "src/mine.py")
    assert [(c.path, c.name, c.version, c.deleted) for c in reply.changed] == [("src/api.py", "Sam", 2, False)]
    await claims.release(w.db, w.alex, alex, ReleaseRequest())
    assert [c.path for c in (await take(w, w.alex, alex, "src")).changed] == ["src/api.py"]  # a folder: its files
    await claims.release(w.db, w.alex, alex, ReleaseRequest())

    refused_to = await take(w, w.sam, sam, "src/api.py")
    assert refused_to.changed == []  # their own change
    refused = await take(w, w.alex, alex, "src/api.py")
    assert not refused.granted and refused.changed == []
    await claims.release(w.db, w.sam, sam, ReleaseRequest())
    async with w.db.transaction() as tx:
        await tx.execute("UPDATE changes SET created_at = now() - interval '16 minutes'")
    assert (await take(w, w.alex, alex, "src/api.py")).changed == []  # old news


@real_db
async def test_all_or_nothing(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    await take(w, w.alex, alex, "b.py")
    reply = await take(w, w.sam, sam, "a.py", "b.py", "c.py")
    assert not reply.granted and [h.target for h in reply.taken] == ["b.py"]
    assert await held(w) == {"b.py": "Alex"}  # a.py and c.py weren't claimed either

    # Sam rethinks and claims what's free.
    assert (await take(w, w.sam, sam, "a.py", "c.py")).granted
    assert await held(w) == {"a.py": "Sam", "b.py": "Alex", "c.py": "Sam"}


@real_db
async def test_claiming_your_own_file_again_renews_it_for_the_new_task(w):
    alex = await start(w, w.alex)
    await take(w, w.alex, alex, "a.py", intent="the first plan for this file")
    await age_claims(w, alex, 15)
    assert (await take(w, w.alex, alex, "a.py", intent="the second plan for this file")).granted
    assert await w.val("SELECT count(*) FROM claims WHERE session_id = $1", alex) == 1
    row = await w.row("SELECT t.number, c.renewed_at > c.claimed_at AS renewed "
                      "FROM claims c JOIN notes t ON t.id = c.task_id WHERE c.session_id = $1", alex)
    assert row["number"] == 2 and row["renewed"]


@real_db
async def test_one_person_with_two_agents_still_takes_turns(w):
    first, second = await start(w, w.alex), await start(w, w.alex)
    await take(w, w.alex, first, "a.py")
    assert not (await take(w, w.alex, second, "a.py")).granted


@real_db
async def test_release_some_or_all_then_others_can_claim(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    await take(w, w.alex, alex, "a.py", "b.py", "c.py")
    released = await claims.release(w.db, w.alex, alex, ReleaseRequest(targets=["a.py"]))
    assert released.targets == ["a.py"]
    assert (await take(w, w.sam, sam, "a.py")).granted
    released = await claims.release(w.db, w.alex, alex, ReleaseRequest())
    assert released.targets == ["b.py", "c.py"]
    assert await held(w) == {"a.py": "Sam"}


@real_db
async def test_ending_the_session_frees_everything(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    await take(w, w.alex, alex, "a.py")
    await sessions.end(w.db, w.alex, alex)
    assert (await take(w, w.sam, sam, "a.py")).granted


@real_db
async def test_an_offline_session_holds_nothing_until_it_comes_back(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    await take(w, w.alex, alex, "a.py")
    await silence(w, alex, 5)  # past the 4 minutes
    assert await held(w) == {}
    await sessions.heartbeat(w.db, w.alex, alex, SessionUpdate())
    assert await held(w) == {"a.py": "Alex"}  # back, and still nobody else took it


@real_db
async def test_twenty_idle_minutes_free_a_claim(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    await take(w, w.alex, alex, "a.py")
    await age_claims(w, alex, 21)
    assert await held(w) == {}
    assert (await take(w, w.sam, sam, "a.py")).granted


@real_db
async def test_syncing_a_change_to_the_file_keeps_the_claim_in_use(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    await take(w, w.alex, alex, "a.py")
    await age_claims(w, alex, 21)
    await w.publish(w.alex, "a.py", b"working on it\n")  # Alex's laptop syncs a change to it
    assert not (await take(w, w.sam, sam, "a.py")).granted

    # A change by someone else doesn't count as Alex using it.
    await w.publish(w.sam, "b.py", b"x\n")
    await take(w, w.alex, alex, "b.py")
    await age_claims(w, alex, 21)
    assert (await take(w, w.sam, sam, "b.py")).granted


@real_db
async def test_project_structure_can_be_claimed_once(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    assert (await take(w, w.alex, alex, STRUCTURE, intent="FastAPI backend in server/, React in web/")).granted
    reply = await take(w, w.sam, sam, STRUCTURE)
    assert not reply.granted and reply.taken[0].intent == "#1 Tidy up: FastAPI backend in server/, React in web/"


@real_db
async def test_fifty_agents_claim_one_file_at_the_same_instant_and_exactly_one_wins(w):
    who = [w.alex, w.sam] * 25
    ids = [await start(w, member) for member in who]
    tasks = [await task(w, member, sid) for member, sid in zip(who, ids)]
    replies = await asyncio.gather(*(take(w, member, sid, "race.py", task_number=n)
                                     for member, sid, n in zip(who, ids, tasks)))
    assert sum(r.granted for r in replies) == 1
    assert await w.val("SELECT count(*) FROM claims WHERE project_id = $1 AND released_at IS NULL", w.id) == 1


@real_db
async def test_two_agents_setting_up_the_project_at_the_same_instant(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    ta, ts = await task(w, w.alex, alex), await task(w, w.sam, sam)
    replies = await asyncio.gather(take(w, w.alex, alex, STRUCTURE, task_number=ta),
                                   take(w, w.sam, sam, STRUCTURE, task_number=ts))
    assert sorted(r.granted for r in replies) == [False, True]


@real_db
async def test_claims_never_cross_projects(w, db):
    other = await World(db).setup()
    alex, theirs = await start(w, w.alex), await start(other, other.alex)
    await take(w, w.alex, alex, "a.py")
    assert (await take(other, other.alex, theirs, "a.py")).granted


@real_db
async def test_nobody_can_claim_or_release_with_someone_elses_session(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    await take(w, w.alex, alex, "a.py")
    theirs = await task(w, w.sam, sam)
    for attempt in (take(w, w.sam, alex, "b.py", task_number=theirs),
                    take(w, w.sam, uuid.uuid4(), "b.py", task_number=theirs),
                    claims.release(w.db, w.sam, alex, ReleaseRequest())):
        with pytest.raises(HTTPException) as e:
            await attempt
        assert e.value.status_code == 404
    assert await held(w) == {"a.py": "Alex"}


@real_db
async def test_an_ended_session_cannot_claim(w):
    alex, other = await start(w, w.alex), await start(w, w.alex)
    mine = await task(w, w.alex, other)
    await sessions.end(w.db, w.alex, alex)
    with pytest.raises(HTTPException) as e:
        await take(w, w.alex, alex, "a.py", task_number=mine)
    assert e.value.status_code == 410


async def by_plan(w, who, session_id, *targets, **more):
    return await claims.claim(w.db, who, session_id, ClaimRequest(targets=list(targets), **more))


@real_db
async def test_a_claim_with_a_plan_posts_its_task_in_the_same_step(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    plan = "Add Google login to auth.py. Won't touch the email login."
    reply = await by_plan(w, w.alex, alex, "auth.py", plan=plan)
    assert reply.granted and reply.posted and reply.took_task and reply.task == 1
    [task_line] = (await notes.recall(w.db, w.sam, Recall(files=["auth.py"]))).open
    assert (task_line.number, task_line.title, task_line.taken_by, task_line.files) == (1, plan, "Alex", ["auth.py"])

    # Refused: the plan stays as an open task, so teammates see it, and claiming again uses it.
    refused = await by_plan(w, w.sam, sam, "auth.py", plan="Add rate limits to every route in auth.py.", title="Limits")
    assert not refused.granted and refused.posted and refused.task == 2
    again = await by_plan(w, w.sam, sam, "auth.py", plan="Add rate limits to every route in auth.py.", title="Limits")
    assert again.task == 2 and not again.posted  # the same plan: not a second task
    changed = await by_plan(w, w.sam, sam, "limits.py", task=2, plan="Put the rate limits in limits.py instead.")
    assert changed.granted and changed.task == 2
    assert (await held(w)) == {"auth.py": "Alex", "limits.py": "Sam"}
    body = await w.db_value("SELECT body FROM notes WHERE number = 2 AND project_id = $1", w.id) if hasattr(w, "db_value") else \
        await w.val("SELECT body FROM notes WHERE number = 2 AND project_id = $1", w.id)
    assert body == "Put the rate limits in limits.py instead."


@real_db
async def test_a_claim_needs_a_plan_or_a_task(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    for more in ({}, {"plan": "fix it"}):
        with pytest.raises(HTTPException) as e:
            await by_plan(w, w.alex, alex, "a.py", **more)
        assert e.value.status_code == 422 and "your plan" in e.value.detail
    sams = await task(w, w.sam, sam)
    with pytest.raises(HTTPException) as e:  # a teammate's plan isn't yours to rewrite
        await by_plan(w, w.alex, alex, "a.py", task=sams, plan="Do something else entirely in a.py.")
    assert e.value.status_code == 409
    assert await w.val("SELECT count(*) FROM notes WHERE project_id = $1", w.id) == 1  # nothing was posted by the refused ones


@real_db
async def test_a_claim_for_a_task_without_a_plan_claims_nothing(w):
    alex = await start(w, w.alex)
    bare = await task(w, w.alex, alex, plan="")
    with pytest.raises(HTTPException) as e:
        await take(w, w.alex, alex, "a.py", task_number=bare)
    assert e.value.status_code == 422 and "update" in e.value.detail
    assert await held(w) == {}

    # Adding the plan to the task fixes it.
    await notes.respond(w.db, w.alex, alex, bare,
                        RespondToNote(action="update", text="split the parser into two parts"))
    assert (await take(w, w.alex, alex, "a.py", task_number=bare)).granted


@real_db
async def test_a_claim_must_be_for_a_task_of_yours(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    question = (await notes.post(w.db, w.alex, alex, PostNote(kind="question", title="Which database?"))).number
    sams = await task(w, w.sam, sam)
    for number, status, words in ((99, 404, "no note"), (question, 422, "not a task"),
                                  (sams, 409, "take it first")):
        with pytest.raises(HTTPException) as e:
            await take(w, w.alex, alex, "a.py", task_number=number)
        assert e.value.status_code == status and words in e.value.detail

    # Taken by Sam: Alex can't claim for it either.
    await notes.respond(w.db, w.sam, sam, sams, RespondToNote(action="take"))
    with pytest.raises(HTTPException) as e:
        await take(w, w.alex, alex, "a.py", task_number=sams)
    assert e.value.status_code == 409 and "taken by Sam" in e.value.detail

    # A finished task can't be claimed for.
    mine = await task(w, w.alex, alex)
    await take(w, w.alex, alex, "a.py", task_number=mine)
    await notes.respond(w.db, w.alex, alex, mine, RespondToNote(action="finish", text="Tidied a.py and added tests."))
    with pytest.raises(HTTPException) as e:
        await take(w, w.alex, alex, "a.py", task_number=mine)
    assert e.value.status_code == 409 and "done" in e.value.detail
    assert await held(w) == {}


@real_db
async def test_a_teammates_task_can_be_claimed_for_once_taken(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    sams = await task(w, w.sam, sam, plan="fix the date parsing in a.py")
    await notes.respond(w.db, w.alex, alex, sams, RespondToNote(action="take"))
    reply = await take(w, w.alex, alex, "a.py", task_number=sams)
    assert reply.granted and not reply.took_task


@real_db
async def test_claiming_links_the_task_to_its_files(w):
    alex = await start(w, w.alex)
    number = await task(w, w.alex, alex)
    await take(w, w.alex, alex, "a.py", "src/b.py", task_number=number)
    [full] = (await notes.recall(w.db, w.alex, Recall(notes=[number]))).notes
    assert full.line.files == ["a.py", "src/b.py"] and full.claimed == ["a.py", "src/b.py"]
    assert full.line.status == "taken" and full.line.taken_by == "Alex"


@real_db
async def test_updating_the_plan_shows_on_the_board_and_keeps_the_old_one(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    number = await task(w, w.alex, alex, plan="add email login to auth.py")
    await take(w, w.alex, alex, "auth.py", task_number=number)
    await age_claims(w, alex, 15)
    reply = await notes.respond(w.db, w.alex, alex, number, RespondToNote(
        action="update", text="switch to Google sign-in: magic links don't arrive", files=["callback.py"]))
    assert "updated" in reply.message

    board = await sessions.board(w.db, w.id)
    assert [c.intent for s in board.sessions for c in s.claims] == \
        [f"#{number} Tidy up: switch to Google sign-in: magic links don't arrive"]
    refused = await take(w, w.sam, sam, "auth.py")
    assert "Google sign-in" in refused.taken[0].intent

    [full] = (await notes.recall(w.db, w.alex, Recall(notes=[number]))).notes
    assert full.edits == 1 and "callback.py" in full.line.files
    assert await w.val("SELECT old_body FROM note_edits WHERE project_id = $1", w.id) == "add email login to auth.py"
    # Updating counts as using the claim: the 20 idle minutes started over.
    assert await w.val("SELECT renewed_at > claimed_at FROM claims WHERE session_id = $1", alex)


@real_db
async def test_only_the_tasks_holder_can_update_its_plan(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    number = await task(w, w.alex, alex)
    with pytest.raises(HTTPException) as e:
        await notes.respond(w.db, w.sam, sam, number, RespondToNote(action="update", text="a different plan entirely"))
    assert e.value.status_code == 409
    with pytest.raises(HTTPException) as e:
        await notes.respond(w.db, w.alex, alex, number, RespondToNote(action="update", text="short"))
    assert e.value.status_code == 422


@real_db
@pytest.mark.parametrize("action, text", [("finish", "Tidied both files and added tests."), ("drop", "")])
async def test_finishing_or_dropping_a_task_releases_its_files(w, action, text):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    number = await task(w, w.alex, alex)
    await take(w, w.alex, alex, "a.py", "b.py", task_number=number)
    other = await task(w, w.alex, alex)
    await take(w, w.alex, alex, "c.py", task_number=other)
    reply = await notes.respond(w.db, w.alex, alex, number, RespondToNote(action=action, text=text))
    assert "Released the files claimed for it: a.py, b.py" in reply.message
    assert await held(w) == {"c.py": "Alex"}  # the other task's claim stays
    assert (await take(w, w.sam, sam, "a.py")).granted


@real_db
async def test_the_database_refuses_a_claim_without_a_task(w):
    alex = await start(w, w.alex)  # even if a bug skipped the check in claims.py
    with pytest.raises(Exception, match="claims_need_a_task"):
        await w.val("INSERT INTO claims (project_id, session_id, target, intent) "
                    "VALUES ($1, $2, 'a.py', 'a plan long enough to pass') RETURNING id", w.id, alex)


@real_db
async def test_claiming_counts_as_a_heartbeat(w):
    alex = await start(w, w.alex)
    await silence(w, alex, 5)
    await take(w, w.alex, alex, "a.py")
    [entry] = (await sessions.board(w.db, w.id)).sessions
    assert entry.online


# --- Over HTTP ---

@pytest.fixture
async def http(w):
    app = FastAPI()
    app.state.db = w.db
    app.include_router(claims.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


@real_db
async def test_claims_over_http(w, http):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    ta = await task(w, w.alex, alex, plan="refactor the parser into two parts")
    ts = await task(w, w.sam, sam, plan="fix the date bug in a.py")
    base = f"/projects/{w.id}/sessions"
    reply = await http.post(f"{base}/{alex}/claims", json={"targets": ["a.py"], "task": ta},
                            headers=bearer(w.alex_token))
    assert reply.status_code == 200 and reply.json()["granted"]
    reply = await http.post(f"{base}/{sam}/claims", json={"targets": ["a.py"], "task": ts},
                            headers=bearer(w.sam_token))
    assert reply.status_code == 200 and not reply.json()["granted"]  # refused is an answer, not an error
    assert reply.json()["taken"][0]["name"] == "Alex"
    reply = await http.post(f"{base}/{alex}/claims/release", json={}, headers=bearer(w.alex_token))
    assert reply.json() == {"targets": ["a.py"]}
    for body in ({"targets": ["../x"], "task": ts}, {"targets": [], "task": ts}, {"targets": ["a.py"]}):
        reply = await http.post(f"{base}/{sam}/claims", json=body, headers=bearer(w.sam_token))
        assert reply.status_code == 422, body


# --- Waiting in line (migration 015; the Dec 22 test) ---

async def lee(w):
    """A third teammate, with a running session."""
    member, _ = await w.join("Lee")
    return member, await start(w, member)


@real_db
async def test_a_waiting_agent_is_first_in_line_when_the_file_is_free(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    lee_member, lees = await lee(w)
    await take(w, w.alex, alex, "polish.js")
    mine = await task(w, w.sam, sam)
    refused = await claims.claim(w.db, w.sam, sam, ClaimRequest(targets=["polish.js"], task=mine, wait=True))
    assert not refused.granted and refused.queued
    # Asking again keeps Sam's place.
    await claims.claim(w.db, w.sam, sam, ClaimRequest(targets=["polish.js"], task=mine, wait=True))

    await claims.release(w.db, w.alex, alex, ReleaseRequest())
    # Lee asks first, but Sam was in line: Lee is told who is ahead, and gets in line behind.
    behind = await claims.claim(w.db, lee_member, lees, ClaimRequest(
        targets=["polish.js"], task=await task(w, lee_member, lees), wait=True))
    [ahead] = behind.taken
    assert not behind.granted and ahead.queued and (ahead.target, ahead.name, ahead.task) == ("polish.js", "Sam", mine)
    got = await claims.claim(w.db, w.sam, sam, ClaimRequest(targets=["polish.js"], task=mine))
    assert got.granted  # first in line
    assert await w.val("SELECT count(*) FROM claim_queue WHERE session_id = $1", sam) == 0


@real_db
async def test_a_place_in_line_lapses(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    await take(w, w.alex, alex, "a.js")
    first = await task(w, w.sam, sam)
    await claims.claim(w.db, w.sam, sam, ClaimRequest(targets=["a.js"], task=first, wait=True))
    await claims.release(w.db, w.alex, alex, ReleaseRequest())

    # Without wait (the agent can't be woken), nobody gets in line.
    lee_member, lees = await lee(w)
    assert (await take(w, lee_member, lees, "b.js")).granted
    assert not (await take(w, w.alex, alex, "b.js")).granted
    assert await w.val("SELECT count(*) FROM claim_queue WHERE session_id = $1", alex) == 0

    async def alex_can_have_a_js():
        return (await take(w, w.alex, alex, "a.js")).granted

    assert not await alex_can_have_a_js()  # Sam is ahead
    await w.val("UPDATE claim_queue SET queued_at = queued_at - interval '31 minutes' RETURNING 1")
    assert await alex_can_have_a_js()  # too long ago: Sam's hook gave up
    await claims.release(w.db, w.alex, alex, ReleaseRequest())

    await w.val("UPDATE claim_queue SET queued_at = now() RETURNING 1")
    await silence(w, sam, 10)  # Sam's agent went offline
    assert await alex_can_have_a_js()
    await claims.release(w.db, w.alex, alex, ReleaseRequest())

    await w.val("UPDATE sessions SET last_seen = now() WHERE id = $1 RETURNING 1", sam)
    await notes.respond(w.db, w.sam, sam, first, RespondToNote(action="drop"))  # Sam no longer needs it
    assert await w.val("SELECT count(*) FROM claim_queue WHERE session_id = $1", sam) == 0
    assert await alex_can_have_a_js()


@real_db
async def test_ending_the_session_leaves_the_line(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    await take(w, w.alex, alex, "a.js")
    await claims.claim(w.db, w.sam, sam, ClaimRequest(targets=["a.js"], task=await task(w, w.sam, sam), wait=True))
    await sessions.end(w.db, w.sam, sam)
    assert await w.val("SELECT count(*) FROM claim_queue WHERE project_id = $1", w.id) == 0


@real_db
async def test_a_task_waiting_for_its_files_cant_be_taken_from_its_agent(w):
    alex, sam = await start(w, w.alex), await start(w, w.sam)
    await take(w, w.alex, alex, "polish.js")
    mine = await task(w, w.sam, sam)
    await claims.claim(w.db, w.sam, sam, ClaimRequest(targets=["polish.js"], task=mine, wait=True))
    with pytest.raises(HTTPException) as e:
        await notes.respond(w.db, w.alex, alex, mine, RespondToNote(action="take"))
    assert e.value.status_code == 409 and "Sam's: their agent is waiting for files" in e.value.detail
    # Sam can still take (and so start) it.
    assert (await notes.respond(w.db, w.sam, sam, mine, RespondToNote(action="take"))).status == "taken"
