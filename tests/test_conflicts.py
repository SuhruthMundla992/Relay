"""Tests for relay_server/conflicts.py, against real Postgres. See planning/plan/tests/test_conflicts.md.

Run with: pytest --db
"""

import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from pydantic import ValidationError
from test_database import World

from relay_core.hashing import hash_bytes
from relay_core.schemas import Accepted, Conflict, ConflictState, ResolveConflict
from relay_server import conflicts, sync

real_db = pytest.mark.real_db
MINE, THEIRS = ResolveConflict(choice="mine"), ResolveConflict(choice="theirs")


def combined(content):
    return ResolveConflict(choice="combined", content=content, content_hash=hash_bytes(content))


@pytest.mark.parametrize("fields", [
    {"choice": "combined"},
    {"choice": "combined", "content": b"x"},
    {"choice": "mine", "content": b"x", "content_hash": hash_bytes(b"x")},
    {"choice": "nobody"},
])
def test_decisions_that_make_no_sense_are_refused(fields):
    with pytest.raises(ValidationError):
        ResolveConflict(**fields)


@pytest.fixture
async def w(db):
    """Alex's version of a.py is live (version 2) and Sam's is waiting."""
    world = await World(db).setup()
    await world.publish(world.alex, "a.py", b"base\n")
    await world.publish(world.alex, "a.py", b"alex\n", base=1)
    reply = await world.publish(world.sam, "a.py", b"sam\n", base=1)
    assert isinstance(reply, Conflict)
    world.conflict_id = reply.conflict_id
    world.events.clear()
    return world


async def decide(w, who, decision, broadcast=None):
    return await conflicts.resolve(w.db, w.id, who, w.conflict_id, decision, broadcast or w.broadcast)


async def state(w):
    return await conflicts.state(w.db, w.id, w.conflict_id)


@real_db
async def test_an_open_conflict_says_so(w):
    assert await state(w) == ConflictState(resolved=None)


@real_db
async def test_mine_publishes_the_whole_waiting_file_whoever_decides(w):
    resolved = await decide(w, w.alex, MINE)
    assert await w.live("a.py") == b"sam\n" and await w.version() == 3
    assert (resolved.version, resolved.choice, resolved.resolved_by.name) == (3, "mine", "Alex")
    assert resolved.content_hash == hash_bytes(b"sam\n")
    assert [e.type for _, e in w.events] == ["change_published", "conflict_resolved"]


@real_db
async def test_theirs_keeps_the_live_file_and_makes_no_new_version(w):
    resolved = await decide(w, w.sam, THEIRS)
    assert await w.live("a.py") == b"alex\n" and await w.version() == 2
    assert resolved.version == 2 and resolved.content_hash == hash_bytes(b"alex\n")
    assert [e.type for _, e in w.events] == ["conflict_resolved"]


@real_db
async def test_combined_publishes_what_was_sent(w):
    await decide(w, w.sam, combined(b"both\n"))
    assert await w.live("a.py") == b"both\n" and await w.version() == 3


@real_db
async def test_damaged_combined_content_is_refused(w):
    bad = ResolveConflict(choice="combined", content=b"x", content_hash=hash_bytes(b"y"))
    with pytest.raises(HTTPException) as e:
        await decide(w, w.sam, bad)
    assert e.value.status_code == 422 and (await state(w)).resolved is None


@real_db
async def test_mine_can_be_a_delete(db):
    w = await World(db).setup()
    await w.publish(w.alex, "a.py", b"base\n")
    await w.publish(w.alex, "a.py", b"alex\n", base=1)
    w.conflict_id = (await w.publish(w.sam, "a.py", None, base=1)).conflict_id
    resolved = await decide(w, w.sam, MINE)
    assert resolved.content_hash is None and await w.live("a.py") is None


@real_db
async def test_a_laptop_that_missed_it_can_ask(w):
    resolved = await decide(w, w.alex, MINE)
    assert (await state(w)).resolved == resolved


@real_db
async def test_the_file_syncs_again_afterwards(w):
    resolved = await decide(w, w.alex, MINE)
    assert isinstance(await w.publish(w.sam, "a.py", b"next\n", base=resolved.version), Accepted)


@real_db
async def test_deciding_again_changes_nothing(w):
    first = await decide(w, w.alex, THEIRS)
    assert await decide(w, w.sam, MINE) == first
    assert await w.live("a.py") == b"alex\n" and len(w.events) == 1


@real_db
async def test_two_decisions_at_once_have_one_winner(w):
    first, second = await asyncio.gather(decide(w, w.alex, THEIRS), decide(w, w.sam, MINE))
    assert first == second == (await state(w)).resolved


@real_db
async def test_only_the_two_people_involved_can_decide(w):
    kim, _ = await w.join("Kim")
    with pytest.raises(HTTPException) as e:
        await decide(w, kim, MINE)
    assert e.value.status_code == 403 and (await state(w)).resolved is None


@real_db
async def test_another_project_cannot_see_or_decide_it(w):
    other = await World(w.db).setup()
    assert await conflicts.state(w.db, other.id, w.conflict_id) is None
    with pytest.raises(HTTPException) as e:
        await conflicts.resolve(w.db, other.id, other.alex, w.conflict_id, MINE, w.broadcast)
    assert e.value.status_code == 404


@real_db
async def test_a_failed_broadcast_keeps_the_decision(w):
    async def broken(*args):
        raise OSError

    resolved = await decide(w, w.alex, MINE, broadcast=broken)
    assert (await state(w)).resolved == resolved


@real_db
async def test_over_http(w):
    app = FastAPI()
    app.state.db = w.db
    app.state.hub = w
    app.include_router(sync.router)
    app.include_router(conflicts.router)
    url = f"/projects/{w.id}/conflicts/{w.conflict_id}"
    headers = {"Authorization": f"Bearer {w.sam_token}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        assert (await http.get(url)).status_code == 401
        assert (await http.get(f"/projects/{w.id}/conflicts/{uuid.uuid4()}", headers=headers)).status_code == 404
        assert (await http.get(url, headers=headers)).json() == {"resolved": None}
        body = combined(bytes(range(256))).model_dump_json()
        reply = await http.post(f"{url}/resolve", content=body,
                                headers={**headers, "Content-Type": "application/json"})
        assert reply.status_code == 200
        found = ConflictState.model_validate_json((await http.get(url, headers=headers)).content)
        assert found.resolved.choice == "combined"
    assert await w.live("a.py") == bytes(range(256))
