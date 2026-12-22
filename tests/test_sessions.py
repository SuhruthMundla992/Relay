"""Tests for relay_server/sessions.py. See planning/plan/tests/test_sessions.md.

The database tests run with: pytest --db
"""

import uuid

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute
from test_database import World

from relay_core.schemas import SessionStart, SessionUpdate
from relay_server import sessions
from relay_server.auth import project_member

real_db = pytest.mark.real_db


# --- No database needed ---

def test_every_session_route_checks_membership():
    routes = [r for r in sessions.router.routes if isinstance(r, APIRoute)]
    assert len(routes) == 4
    for route in routes:
        assert "{project_id}" in route.path
        assert project_member in [d.call for d in route.dependant.dependencies], route.path


def test_offline_after_four_minutes_without_a_heartbeat():
    assert sessions.OFFLINE_AFTER.total_seconds() == 4 * 60 > sessions.HEARTBEAT_EVERY


@pytest.mark.parametrize("text", ["line one\nline two", "a\x00b"])
def test_unusable_descriptions_are_refused(text):
    with pytest.raises(HTTPException) as e:
        sessions._doing(text)
    assert e.value.status_code == 422


def test_descriptions_are_trimmed():
    assert sessions._doing("  fixing login  ") == "fixing login"


# --- With a database ---

@pytest.fixture
async def w(db):
    return await World(db).setup()


async def age(w, session_id, seconds):
    """Pretend the session's last heartbeat was this long ago."""
    await w.val("UPDATE sessions SET started_at = started_at - make_interval(secs => $2), "
                "last_seen = last_seen - make_interval(secs => $2) WHERE id = $1 RETURNING id",
                session_id, seconds)


@real_db
async def test_start_then_the_board_shows_it(w):
    started = await sessions.start(w.db, w.alex, SessionStart(agent="Claude Code", doing="fixing login"))
    assert started.heartbeat_every == sessions.HEARTBEAT_EVERY
    board = await sessions.board(w.db, w.id)
    [entry] = board.sessions
    assert (entry.session_id, entry.name, entry.agent, entry.doing, entry.online) == \
        (started.session_id, "Alex", "Claude Code", "fixing login", True)


@real_db
async def test_one_person_can_run_two_agents(w):
    await sessions.start(w.db, w.alex, SessionStart(agent="Claude Code"))
    await sessions.start(w.db, w.alex, SessionStart(agent="Cursor"))
    assert len((await sessions.board(w.db, w.id)).sessions) == 2


@real_db
async def test_missed_heartbeats_show_offline_and_a_heartbeat_brings_it_back(w):
    started = await sessions.start(w.db, w.alex, SessionStart(agent="Claude Code"))
    await age(w, started.session_id, sessions.OFFLINE_AFTER.total_seconds() + 5)
    [entry] = (await sessions.board(w.db, w.id)).sessions
    assert entry.online is False

    await sessions.heartbeat(w.db, w.alex, started.session_id, SessionUpdate())
    [entry] = (await sessions.board(w.db, w.id)).sessions
    assert entry.online is True


@real_db
async def test_a_long_silent_session_leaves_the_board(w):
    started = await sessions.start(w.db, w.alex, SessionStart(agent="Claude Code"))
    await age(w, started.session_id, sessions.FORGET_AFTER.total_seconds() + 5)
    assert (await sessions.board(w.db, w.id)).sessions == []


@real_db
async def test_a_heartbeat_can_change_what_it_is_doing(w):
    started = await sessions.start(w.db, w.alex, SessionStart(agent="Claude Code", doing="reading"))
    await sessions.heartbeat(w.db, w.alex, started.session_id, SessionUpdate(doing="fixing login"))
    await sessions.heartbeat(w.db, w.alex, started.session_id, SessionUpdate())  # None keeps it
    [entry] = (await sessions.board(w.db, w.id)).sessions
    assert entry.doing == "fixing login"


@real_db
async def test_ending_removes_it_from_the_board_and_can_be_repeated(w):
    started = await sessions.start(w.db, w.alex, SessionStart(agent="Claude Code"))
    await sessions.end(w.db, w.alex, started.session_id)
    first = await w.val("SELECT ended_at FROM sessions WHERE id = $1", started.session_id)
    await sessions.end(w.db, w.alex, started.session_id)  # a retry is fine
    assert await w.val("SELECT ended_at FROM sessions WHERE id = $1", started.session_id) == first
    assert (await sessions.board(w.db, w.id)).sessions == []


@real_db
async def test_a_heartbeat_after_ending_says_start_again(w):
    started = await sessions.start(w.db, w.alex, SessionStart(agent="Claude Code"))
    await sessions.end(w.db, w.alex, started.session_id)
    with pytest.raises(HTTPException) as e:
        await sessions.heartbeat(w.db, w.alex, started.session_id, SessionUpdate())
    assert e.value.status_code == 410


@real_db
async def test_nobody_can_touch_someone_elses_session(w):
    started = await sessions.start(w.db, w.alex, SessionStart(agent="Claude Code"))
    for attempt in (sessions.heartbeat(w.db, w.sam, started.session_id, SessionUpdate()),
                    sessions.end(w.db, w.sam, started.session_id),
                    sessions.heartbeat(w.db, w.sam, uuid.uuid4(), SessionUpdate())):
        with pytest.raises(HTTPException) as e:
            await attempt
        assert e.value.status_code == 404  # the same answer whether it exists or not
    assert (await sessions.board(w.db, w.id)).sessions[0].online


@real_db
async def test_boards_never_mix_projects(w, db):
    other = await World(db).setup()
    await sessions.start(w.db, w.alex, SessionStart(agent="Claude Code"))
    assert (await sessions.board(db, other.id)).sessions == []


@real_db
async def test_times_come_from_the_database_clock(w):
    started = await sessions.start(w.db, w.alex, SessionStart(agent="Claude Code"))
    row = await w.row("SELECT started_at, last_seen, now() AS db_now FROM sessions WHERE id = $1",
                      started.session_id)
    assert row["started_at"] == row["last_seen"] <= row["db_now"]


# --- Over HTTP ---

@pytest.fixture
async def http(w):
    app = FastAPI()
    app.state.db = w.db
    app.include_router(sessions.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


@real_db
async def test_the_whole_session_over_http(w, http):
    base = f"/projects/{w.id}"
    reply = await http.post(f"{base}/sessions", json={"agent": "Claude Code", "doing": "fixing login"},
                            headers=bearer(w.alex_token))
    assert reply.status_code == 201
    session_id = reply.json()["session_id"]

    reply = await http.patch(f"{base}/sessions/{session_id}", json={"doing": "testing"},
                             headers=bearer(w.alex_token))
    assert reply.status_code == 204

    board = (await http.get(f"{base}/board", headers=bearer(w.sam_token))).json()  # teammates see it
    assert [(s["name"], s["doing"], s["online"]) for s in board["sessions"]] == [("Alex", "testing", True)]

    assert (await http.delete(f"{base}/sessions/{session_id}", headers=bearer(w.alex_token))).status_code == 204
    assert (await http.get(f"{base}/board", headers=bearer(w.sam_token))).json() == {"sessions": []}


@real_db
async def test_http_refuses_strangers_and_other_projects(w, db, http):
    other = await World(db).setup()
    assert (await http.get(f"/projects/{w.id}/board")).status_code == 401
    assert (await http.get(f"/projects/{w.id}/board", headers=bearer(other.alex_token))).status_code == 403
    reply = await http.post(f"/projects/{w.id}/sessions", json={"agent": ""}, headers=bearer(w.alex_token))
    assert reply.status_code == 422
