"""Tests for relay_server/history.py: file history, snapshots and restores. See planning/plan/tests/test_history.md.

The database tests run with: pytest --db
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute
from pydantic import ValidationError
from test_database import World

from relay_core.schemas import (ClaimRequest, Moment, PostNote, ProjectSettings, PromptEdited, PromptIn,
                                RestoreAnswer, RestoreRequest, RestoreScope, SessionStart)
from relay_server import claims, feed, history, notes, sessions
from relay_server.auth import project_member

real_db = pytest.mark.real_db


# --- No database needed ---

def test_every_history_route_checks_membership():
    routes = [r for r in history.router.routes if isinstance(r, APIRoute)]
    assert len(routes) == 7
    for route in routes:
        assert "{project_id}" in route.path
        assert project_member in [d.call for d in route.dependant.dependencies], route.path


def test_a_moment_is_exactly_one_thing_and_a_time_needs_its_zone():
    assert Moment(version=3).version == 3
    for wrong in ({}, {"version": 3, "before_task": 2}):
        with pytest.raises(ValidationError):
            Moment(**wrong)
    with pytest.raises(ValidationError, match="time zone"):
        Moment(time=datetime(2026, 12, 17, 15, 0))
    with pytest.raises(HTTPException) as e:
        history.moment_from(None, None, None, None)
    assert e.value.status_code == 422


def test_a_restore_is_of_exactly_one_thing():
    assert RestoreScope(prompt=4).prompt == 4
    for wrong in ({}, {"files": ["a.py"], "project": True}, {"prompt": 1, "task": 2}):
        with pytest.raises(ValidationError):
            RestoreScope(**wrong)


# --- With a database ---

@pytest.fixture
async def w(db):
    return await World(db).setup()


def ask(*, files=(), prompt=None, task=None, project=False, delete_new=False, preview=False, **moment):
    return RestoreRequest(scope=RestoreScope(files=list(files), prompt=prompt, task=task, project=project),
                          moment=Moment(**moment) if moment else None, delete_new=delete_new, preview_only=preview)


async def restore(w, who, request):
    return await history.ask(w.db, who, request, w.broadcast)


async def answer(w, who, number, approve=True, reason="", for_others=False):
    return await history.answer(w.db, who, number, RestoreAnswer(approve=approve, reason=reason,
                                                                  for_others=for_others), w.broadcast)


async def start(w, who, agent="Claude Code"):
    return (await sessions.start(w.db, who, SessionStart(agent=agent, doing="working"))).session_id


async def task(w, who, session_id, title="Login page"):
    return (await notes.post(w.db, who, session_id, PostNote(
        kind="task", title=title, body="add a login form that posts to /auth"))).number


async def write(w, who, path, text, base=None):
    """Publish like a laptop does; base defaults to the current version (no merge needed)."""
    base = await w.version() if base is None else base
    reply = await w.publish(who, path, text.encode() if text is not None else None, base=base)
    assert reply.status == "accepted", reply
    return reply.version


@real_db
async def test_a_files_history_is_newest_first_with_who_and_why(w):
    await write(w, w.alex, "app.py", "one")
    await write(w, w.sam, "app.py", "two")
    await write(w, w.alex, "other.py", "x")
    found = await history.file_history(w.db, w.alex, "app.py")
    assert [(v.version, v.author, v.kind) for v in found.versions] == [(2, "Sam", "write"), (1, "Alex", "write")]
    assert found.versions[0].size == 3 and found.versions[0].hash and not found.more
    assert (await history.file_history(w.db, w.alex, "app.py", limit=1)).more
    with pytest.raises(HTTPException) as e:
        await history.file_history(w.db, w.alex, "never.py")
    assert e.value.status_code == 404


@real_db
async def test_a_snapshot_is_every_file_as_it_was_then(w):
    await write(w, w.alex, "app.py", "one")          # v1
    await write(w, w.alex, "gone.py", "bye")         # v2
    await write(w, w.sam, "app.py", "two")           # v3
    await write(w, w.alex, "gone.py", None)          # v4: deleted
    await write(w, w.alex, "new.py", "later")        # v5
    then = await history.snapshot(w.db, w.alex, Moment(version=2))
    assert then.moment == "version 2" and then.at_version == 2
    assert [(f.path, f.version, f.author) for f in then.files] == [("app.py", 1, "Alex"), ("gone.py", 2, "Alex")]
    now = await history.snapshot(w.db, w.alex, Moment(version=5))
    assert [f.path for f in now.files] == ["app.py", "new.py"]  # a deleted file isn't in it
    one = await history.snapshot(w.db, w.alex, Moment(version=3), path="app.py")
    assert [(f.path, f.version) for f in one.files] == [("app.py", 3)]
    with pytest.raises(HTTPException) as e:
        await history.snapshot(w.db, w.alex, Moment(version=99))
    assert e.value.status_code == 422 and "only at version 5" in e.value.detail


@real_db
async def test_moments_by_time_and_before_a_task(w):
    await write(w, w.alex, "app.py", "one")
    session = await start(w, w.alex)
    number = await task(w, w.alex, session)
    await write(w, w.alex, "app.py", "two")
    before = await history.snapshot(w.db, w.alex, Moment(before_task=number))
    assert before.moment == f"before task #{number}" and before.at_version == 1
    later = await history.snapshot(w.db, w.alex, Moment(time=datetime.now(timezone.utc) + timedelta(minutes=1)))
    assert later.at_version == 2
    early = await history.snapshot(w.db, w.alex, Moment(time=datetime(2000, 1, 1, tzinfo=timezone.utc)))
    assert early.at_version == 0 and early.files == []
    question = (await notes.post(w.db, w.alex, session, PostNote(kind="question", title="Which port?"))).number
    with pytest.raises(HTTPException, match="not a task"):
        await history.snapshot(w.db, w.alex, Moment(before_task=question))


@real_db
async def test_prompts_are_numbered_in_order_and_a_resent_prompt_keeps_its_number(w):
    client = uuid.uuid4()
    first = await feed.add(w.db, w.alex, PromptIn(client_id=client, agent="Claude Code", text="a",
                                                  sent_at=datetime.now(timezone.utc)))
    second = await feed.add(w.db, w.sam, PromptIn(client_id=uuid.uuid4(), agent="Codex", text="b",
                                                   sent_at=datetime.now(timezone.utc)))
    again = await feed.add(w.db, w.alex, PromptIn(client_id=client, agent="Claude Code", text="a",
                                                  sent_at=datetime.now(timezone.utc)))
    assert (first.number, second.number, again.number) == (1, 2, 1)


@real_db
async def test_undoing_only_your_own_work_needs_nobodys_ok_and_keeps_history(w):
    await write(w, w.alex, "app.py", "one")   # v1
    await write(w, w.alex, "app.py", "two")   # v2
    w.events.clear()
    done = await restore(w, w.alex, ask(files=["app.py"], version=1))
    assert done.status == "applied" and done.approval == "none" and done.votes == []
    assert (done.first_version, done.last_version) == (3, 3) and "nobody else's OK" in done.message
    assert await w.live("app.py") == b"one"
    versions = (await history.file_history(w.db, w.alex, "app.py")).versions
    assert [v.version for v in versions] == [3, 2, 1]  # a new version: nothing rewritten
    assert "Restored to version 1 (restore #1)" in versions[0].summary
    assert versions[-1].summary == "saved without a conflict"  # not "No one else had changed it."
    assert len(w.events) == 1 and w.events[0][1].path == "app.py"  # everyone's laptop is told


@real_db
async def test_undoing_someone_elses_work_waits_for_their_ok(w):
    await write(w, w.alex, "app.py", "one")
    await write(w, w.sam, "app.py", "sams change")
    asked = await restore(w, w.alex, ask(files=["app.py"], version=1))
    assert asked.status == "waiting" and asked.approval == "everyone" and asked.number == 1
    [f] = asked.files
    assert (f.path, f.action, f.back_to, f.to_version, f.undoes) == ("app.py", "restore", "content", 1, ["Sam"])
    assert [(v.name, v.approve) for v in asked.votes] == [("Sam", None)] and "until Sam approve" in asked.message
    assert await w.live("app.py") == b"sams change"  # nothing yet
    assert not asked.for_you and (await history.get(w.db, w.sam, 1)).for_you  # Sam's answer is the one waited for
    assert [r.for_you for r in (await history.list_restores(w.db, w.sam, waiting_only=True)).restores] == [True]
    with pytest.raises(HTTPException, match="cancel it"):
        await answer(w, w.alex, 1)  # the asker doesn't vote
    done = await answer(w, w.sam, 1)
    assert done.status == "applied" and not done.for_you and await w.live("app.py") == b"one"
    assert "approved by Sam" in (await history.file_history(w.db, w.alex, "app.py")).versions[0].summary
    with pytest.raises(HTTPException) as e:
        await answer(w, w.sam, 1)
    assert e.value.status_code == 409


@real_db
async def test_one_decline_ends_it_and_needs_a_reason(w):
    await write(w, w.alex, "app.py", "one")
    await write(w, w.sam, "app.py", "two")
    await restore(w, w.alex, ask(files=["app.py"], version=1))
    with pytest.raises(HTTPException, match="Say why"):
        await answer(w, w.sam, 1, approve=False)
    declined = await answer(w, w.sam, 1, approve=False, reason="I still need that change")
    assert declined.status == "declined" and declined.status_reason == "Sam: I still need that change"
    assert await w.live("app.py") == b"two"


@real_db
async def test_a_file_that_changes_while_waiting_cancels_the_restore(w):
    await write(w, w.alex, "app.py", "one")
    await write(w, w.sam, "app.py", "two")
    await restore(w, w.alex, ask(files=["app.py"], version=1))
    await write(w, w.sam, "app.py", "three")  # newer work nobody approved undoing
    done = await answer(w, w.sam, 1)
    assert done.status == "cancelled" and "changed since it was asked for" in done.status_reason
    assert await w.live("app.py") == b"three"


@real_db
async def test_files_made_since_are_kept_unless_asked_and_deleted_files_come_back(w):
    await write(w, w.alex, "app.py", "one")    # v1
    await write(w, w.alex, "old.py", "old")    # v2
    await write(w, w.alex, "old.py", None)     # v3: deleted
    await write(w, w.alex, "new.py", "new")    # v4
    await write(w, w.alex, "app.py", "two")    # v5
    kept = await restore(w, w.alex, ask(project=True, version=2))
    by_path = {f.path: f for f in kept.files}
    assert kept.scope == "project" and kept.status == "applied"
    assert by_path["new.py"].action == "keep_new" and by_path["old.py"].back_to == "content"
    assert (await w.live("new.py"), await w.live("old.py"), await w.live("app.py")) == (b"new", b"old", b"one")
    gone = await restore(w, w.alex, ask(project=True, version=2, delete_new=True))
    assert {f.path: f.back_to for f in gone.files} == {"new.py": "no file"}
    assert await w.live("new.py") is None


@real_db
async def test_files_another_agent_holds_are_left_alone(w):
    await write(w, w.alex, "app.py", "one")
    await write(w, w.alex, "lib.py", "one")
    await write(w, w.alex, "app.py", "two")
    await write(w, w.alex, "lib.py", "two")
    sam = await start(w, w.sam)
    await claims.claim(w.db, w.sam, sam, ClaimRequest(targets=["lib.py"], task=await task(w, w.sam, sam)))
    done = await restore(w, w.alex, ask(files=["app.py", "lib.py"], version=2))
    by_path = {f.path: f for f in done.files}
    assert by_path["lib.py"].action == "skip_claimed" and "Sam's Claude Code for #1" in by_path["lib.py"].note
    assert (await w.live("app.py"), await w.live("lib.py")) == (b"one", b"two")


@real_db
async def test_a_preview_stores_nothing(w):
    await write(w, w.alex, "app.py", "one")
    await write(w, w.sam, "app.py", "two")
    seen = await restore(w, w.alex, ask(files=["app.py"], version=1, preview=True))
    assert seen.status == "preview" and seen.number is None and [v.name for v in seen.votes] == ["Sam"]
    assert await w.val("SELECT count(*) FROM restores WHERE project_id = $1", w.id) == 0
    nothing = await restore(w, w.alex, ask(files=["app.py"], version=2))
    assert nothing.status == "preview" and nothing.files == [] and "Nothing would change" in nothing.message


@real_db
async def test_undoing_a_prompt_puts_each_file_back_to_just_before_it(w):
    await write(w, w.alex, "app.py", "one")
    session = await start(w, w.alex)
    client = uuid.uuid4()
    saved = await feed.add(w.db, w.alex, PromptIn(client_id=client, agent="Claude Code", session_id=session,
                                                   text="rewrite app.py", sent_at=datetime.now(timezone.utc)))
    await feed.edited(w.db, w.alex, client, PromptEdited(files=["app.py", "made.py"]))
    await write(w, w.alex, "app.py", "rewritten")
    await write(w, w.alex, "made.py", "new file")
    await feed.finished(w.db, w.alex, client)
    assert (await history.file_history(w.db, w.alex, "app.py")).versions[0].prompt == saved.number
    with pytest.raises(HTTPException, match="leave out the moment"):
        await restore(w, w.alex, ask(prompt=saved.number, version=1))
    undone = await restore(w, w.alex, ask(prompt=saved.number, delete_new=True))
    assert undone.scope == "prompt" and undone.moment == f"before prompt #{saved.number}"
    assert (await w.live("app.py"), await w.live("made.py")) == (b"one", None)


@real_db
async def test_undoing_a_task_puts_back_what_was_changed_for_it(w):
    await write(w, w.alex, "app.py", "one")
    await write(w, w.alex, "other.py", "untouched")
    session = await start(w, w.alex)
    number = await task(w, w.alex, session)
    await claims.claim(w.db, w.alex, session, ClaimRequest(targets=["app.py"], task=number))
    await write(w, w.alex, "app.py", "for the task")
    await write(w, w.alex, "other.py", "not claimed")  # not for the task
    undone = await restore(w, w.alex, ask(task=number))
    assert [f.path for f in undone.files] == ["app.py"] and undone.status == "applied"
    assert (await w.live("app.py"), await w.live("other.py")) == (b"one", b"not claimed")
    empty = await task(w, w.alex, session, title="Nothing done yet")
    with pytest.raises(HTTPException, match="didn't change any synced files"):
        await restore(w, w.alex, ask(task=empty))


@real_db
async def test_who_approves_follows_the_project_setting(w):
    pat, _ = await w.join("Pat")
    await write(w, w.alex, "app.py", "one")
    await write(w, w.sam, "app.py", "two")
    everyone = await restore(w, w.alex, ask(files=["app.py"], version=1))
    assert [v.name for v in everyone.votes] == ["Pat", "Sam"]
    await history.cancel(w.db, w.alex, everyone.number)

    await notes.change_settings(w.db, w.alex, ProjectSettings(restore_approval="affected"))
    affected = await restore(w, w.alex, ask(files=["app.py"], version=1))
    assert affected.approval == "affected" and [v.name for v in affected.votes] == ["Sam"]
    with pytest.raises(HTTPException) as e:
        await answer(w, pat, affected.number)
    assert e.value.status_code == 403  # Pat's OK isn't needed
    await history.cancel(w.db, w.alex, affected.number)

    # The owner rule: without an owner (a project made with a plain code), everyone instead.
    await notes.change_settings(w.db, w.alex, ProjectSettings(restore_approval="owner"))
    no_owner = await restore(w, w.alex, ask(files=["app.py"], version=1))
    assert no_owner.approval == "everyone"
    await history.cancel(w.db, w.alex, no_owner.number)
    account = await w.val("INSERT INTO accounts (auth_id, email, name) VALUES ($1, 'p@x', 'Pat') RETURNING id",
                          str(uuid.uuid4()))
    await w.val("UPDATE members SET account_id = $1 WHERE id = $2", account, pat.id)
    await w.val("UPDATE projects SET owner = $1 WHERE id = $2", account, w.id)
    owner = await restore(w, w.alex, ask(files=["app.py"], version=1))
    assert owner.approval == "owner" and [v.name for v in owner.votes] == ["Pat"]
    assert (await answer(w, pat, owner.number)).status == "applied"


@real_db
async def test_the_owner_can_approve_for_someone_whos_away(w):
    pat, _ = await w.join("Pat")
    account = await w.val("INSERT INTO accounts (auth_id, email, name) VALUES ($1, 'a@x', 'Alex') RETURNING id",
                          str(uuid.uuid4()))
    await w.val("UPDATE members SET account_id = $1 WHERE id = $2", account, w.alex.id)
    await w.val("UPDATE projects SET owner = $1 WHERE id = $2", account, w.id)
    await write(w, w.sam, "app.py", "one")
    await write(w, pat, "app.py", "two")
    asked = await restore(w, w.sam, ask(files=["app.py"], version=1))
    assert [v.name for v in asked.votes] == ["Alex", "Pat"]
    with pytest.raises(HTTPException) as e:
        await answer(w, pat, asked.number, for_others=True)
    assert e.value.status_code == 403  # only the owner
    done = await answer(w, w.alex, asked.number, for_others=True)
    assert done.status == "applied" and [(v.name, v.for_others) for v in done.votes] == [("Alex", False),
                                                                                         ("Pat", True)]


@real_db
async def test_only_the_asker_or_the_owner_cancels(w):
    await write(w, w.alex, "app.py", "one")
    await write(w, w.sam, "app.py", "two")
    asked = await restore(w, w.alex, ask(files=["app.py"], version=1))
    with pytest.raises(HTTPException) as e:
        await history.cancel(w.db, w.sam, asked.number)
    assert e.value.status_code == 403
    cancelled = await history.cancel(w.db, w.alex, asked.number)
    assert cancelled.status == "cancelled" and await w.live("app.py") == b"two"
    listed = await history.list_restores(w.db, w.sam)
    assert [(r.number, r.status) for r in listed.restores] == [(1, "cancelled")]
    assert (await history.list_restores(w.db, w.sam, waiting_only=True)).restores == []
