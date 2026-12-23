"""db.py, storage.py, auth.py and sync.py against real Postgres. See planning/plan/tests/test_database.md.

Run with: pytest --db
"""

import asyncio
import uuid

import asyncpg
import httpx
import pytest
from fastapi import FastAPI

from relay_core.hashing import hash_bytes
from relay_core.schemas import Accepted, Conflict, Failed, FailReason, PublishChange, publish_result
from relay_server import storage, sync
from relay_server.auth import Member, member_for_token, new_device_token

pytestmark = pytest.mark.real_db

CODE = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class World:
    """One project with helpers. Each test makes its own, so tests can't affect each other."""

    def __init__(self, db):
        self.db = db
        self.events = []

    async def setup(self):
        code = "".join(CODE[b % 32] for b in uuid.uuid4().bytes[:6])
        self.id = await self.val("INSERT INTO projects (name, code) VALUES ('p', $1) RETURNING id", code)
        self.alex, self.alex_token = await self.join("Alex")
        self.sam, self.sam_token = await self.join("Sam")
        return self

    async def join(self, name):
        member_id = await self.val(
            "INSERT INTO members (project_id, name) VALUES ($1, $2) RETURNING id", self.id, name)
        token, token_hash = new_device_token()
        await self.val("INSERT INTO devices (member_id, token_hash) VALUES ($1, $2)", member_id, token_hash)
        return Member(member_id, name, self.id), token

    async def val(self, sql, *args):
        async with self.db.connection() as conn:
            return await conn.fetchval(sql, *args)

    async def row(self, sql, *args):
        async with self.db.connection() as conn:
            return await conn.fetchrow(sql, *args)

    async def broadcast(self, project_id, event):
        self.events.append((project_id, event))

    async def publish(self, who, path, content, base=None, request_id=None, broadcast=None):
        return await sync.publish(
            self.db, self.id, who, make(path, content, base, request_id), broadcast or self.broadcast)

    async def version(self):
        return await self.val("SELECT current_version FROM projects WHERE id = $1", self.id)

    async def live(self, path):
        content_hash = await self.val(
            "SELECT hash FROM changes WHERE project_id = $1 AND path = $2 ORDER BY version DESC LIMIT 1",
            self.id, path)
        async with self.db.connection() as conn:
            return await storage.get(conn, self.id, content_hash) if content_hash else None


def make(path, content, base=None, request_id=None):
    return PublishChange(
        request_id=request_id or uuid.uuid4(), path=path, kind="delete" if content is None else "write",
        base_version=base, content=content, content_hash=None if content is None else hash_bytes(content))


@pytest.fixture
async def w(db):
    return await World(db).setup()


# --- db.py ---

async def test_every_borrowed_connection_uses_the_test_schema(db, db_schema):
    for _ in range(3):
        async with db.connection() as conn:
            assert await conn.fetchval("SELECT current_schema()") == db_schema


async def test_an_error_rolls_everything_back(w):
    with pytest.raises(RuntimeError):
        async with w.db.transaction() as tx:
            await tx.execute("UPDATE projects SET current_version = 99 WHERE id = $1", w.id)
            raise RuntimeError
    assert await w.version() == 0


# --- storage.py ---

async def test_blobs_round_trip_any_bytes(w):
    data = bytes(range(256))
    async with w.db.transaction() as tx:
        first = await storage.put(tx, w.id, data)
        assert await storage.put(tx, w.id, data) == first  # stored once
        assert await storage.get(tx, w.id, first) == data
    assert await w.val("SELECT count(*) FROM blobs WHERE project_id = $1", w.id) == 1


async def test_blobs_never_cross_projects(w):
    other = await World(w.db).setup()
    async with w.db.transaction() as tx:
        content_hash = await storage.put(tx, w.id, b"secret")
        assert await storage.get(tx, other.id, content_hash) is None


async def test_a_rolled_back_blob_is_gone(w):
    with pytest.raises(RuntimeError):
        async with w.db.transaction() as tx:
            await storage.put(tx, w.id, b"x")
            raise RuntimeError
    assert await w.val("SELECT count(*) FROM blobs WHERE project_id = $1", w.id) == 0


# --- auth.py ---

async def test_a_token_finds_its_member(w):
    found = await member_for_token(w.db, w.alex_token)
    assert (found.id, found.name, found.project_id) == (w.alex.id, w.alex.name, w.alex.project_id)
    assert found.device_id is not None  # which laptop the request came from
    assert await member_for_token(w.db, "wrong") is None


# --- sync.py: publishing ---

async def test_publish_a_new_file(w):
    reply = await w.publish(w.alex, "a.py", b"hi\n")
    assert isinstance(reply, Accepted) and reply.version == 1
    assert await w.live("a.py") == b"hi\n" and await w.version() == 1
    [(project, event)] = w.events
    assert project == w.id and event.version == 1 and event.author.name == "Alex"


async def test_edits_to_different_lines_merge(w):
    base = b"one\ntwo\nthree\nfour\nfive\n"
    await w.publish(w.alex, "a.py", base)
    await w.publish(w.alex, "a.py", base.replace(b"one", b"ONE"), base=1)
    reply = await w.publish(w.sam, "a.py", base.replace(b"five", b"FIVE"), base=1)
    assert isinstance(reply, Accepted) and reply.version == 3
    assert reply.merged_content == b"ONE\ntwo\nthree\nfour\nFIVE\n" == await w.live("a.py")
    assert "Alex" in reply.summary


async def test_the_same_line_conflicts_and_keeps_the_whole_waiting_file(w):
    await w.publish(w.alex, "a.py", b"base\n")
    await w.publish(w.alex, "a.py", b"alex\n", base=1)
    reply = await w.publish(w.sam, "a.py", b"sam\n", base=1)
    assert isinstance(reply, Conflict) and reply.other.name == "Alex" and reply.live_version == 2
    assert await w.live("a.py") == b"alex\n" and await w.version() == 2  # main is unchanged
    row = await w.row("SELECT * FROM conflicts WHERE id = $1", reply.conflict_id)
    assert (row["held_by"], row["live_author"], row["base_version"]) == (w.sam.id, w.alex.id, 1)
    async with w.db.connection() as conn:
        assert await storage.get(conn, w.id, row["held_hash"]) == b"sam\n"
    assert w.events[-1][1].type == "conflict_opened"


async def test_a_held_file_is_refused_but_others_still_sync(w):
    await w.publish(w.alex, "a.py", b"base\n")
    await w.publish(w.alex, "a.py", b"alex\n", base=1)
    await w.publish(w.sam, "a.py", b"sam\n", base=1)
    held = await w.publish(w.sam, "a.py", b"again\n", base=1)
    assert isinstance(held, Failed) and held.reason is FailReason.FILE_HELD
    assert isinstance(await w.publish(w.sam, "b.py", b"fine\n"), Accepted)


async def test_deleting_against_an_edit_conflicts(w):
    await w.publish(w.alex, "a.py", b"base\n")
    await w.publish(w.alex, "a.py", b"alex\n", base=1)
    reply = await w.publish(w.sam, "a.py", None, base=1)
    assert isinstance(reply, Conflict)
    assert await w.val("SELECT held_hash FROM conflicts WHERE id = $1", reply.conflict_id) is None


async def test_delete_then_create_again(w):
    await w.publish(w.alex, "a.py", b"x\n")
    assert isinstance(await w.publish(w.alex, "a.py", None, base=1), Accepted)
    assert await w.live("a.py") is None
    assert isinstance(await w.publish(w.sam, "a.py", b"new\n"), Accepted)
    assert await w.live("a.py") == b"new\n"


async def test_binary_files_publish(w):
    assert isinstance(await w.publish(w.alex, "logo.png", bytes(range(256))), Accepted)
    assert await w.live("logo.png") == bytes(range(256))


async def test_a_late_null_byte_conflict_is_stored(w):
    late = b"".join(b"line %d\n" % i for i in range(5_000))
    await w.publish(w.alex, "a.txt", late + b"x\x00\n")
    await w.publish(w.alex, "a.txt", late + b"y\x00\n", base=1)
    assert isinstance(await w.publish(w.sam, "a.txt", late + b"z\x00\n", base=1), Conflict)


async def test_a_retry_gets_the_same_answer(w):
    request_id = uuid.uuid4()
    first = await w.publish(w.alex, "a.py", b"x\n", request_id=request_id)
    assert await w.publish(w.alex, "a.py", b"x\n", request_id=request_id) == first
    assert await w.version() == 1 and len(w.events) == 1


async def test_a_retried_conflict_gets_the_same_answer(w):
    await w.publish(w.alex, "a.py", b"base\n")
    await w.publish(w.alex, "a.py", b"alex\n", base=1)
    request_id = uuid.uuid4()
    first = await w.publish(w.sam, "a.py", b"sam\n", base=1, request_id=request_id)
    assert await w.publish(w.sam, "a.py", b"sam\n", base=1, request_id=request_id) == first


async def test_the_same_request_id_in_two_projects(w):
    other = await World(w.db).setup()
    request_id = uuid.uuid4()
    assert isinstance(await w.publish(w.alex, "a.py", b"x\n", request_id=request_id), Accepted)
    assert isinstance(await other.publish(other.alex, "a.py", b"y\n", request_id=request_id), Accepted)


@pytest.mark.parametrize("path", ["../x", ".relay/x", "a\x00b", ".GIT/config", ".claude/settings.json.",
                                  ".mcp.json", ".env"])
async def test_bad_paths_fail_for_good(w, path):
    reply = await w.publish(w.alex, path, b"x")
    assert isinstance(reply, Failed) and reply.reason is FailReason.BAD_PATH


async def test_an_unknown_base_fails(w):
    reply = await w.publish(w.alex, "a.py", b"x", base=50)
    assert isinstance(reply, Failed) and reply.reason is FailReason.UNKNOWN_BASE


async def test_another_projects_member_is_refused(w):
    other = await World(w.db).setup()
    reply = await w.publish(other.alex, "a.py", b"x")
    assert isinstance(reply, Failed) and reply.reason is FailReason.NOT_ALLOWED
    assert await w.version() == 0


async def test_a_crash_midway_changes_nothing_and_can_be_retried(w, monkeypatch):
    request_id = uuid.uuid4()

    async def broken(*args):
        raise OSError("boom")

    with monkeypatch.context() as m:
        m.setattr(storage, "put", broken)  # after the version was already bumped
        reply = await w.publish(w.alex, "a.py", b"x\n", request_id=request_id)
    assert isinstance(reply, Failed) and reply.retryable
    assert await w.version() == 0 and w.events == []
    assert isinstance(await w.publish(w.alex, "a.py", b"x\n", request_id=request_id), Accepted)


async def test_a_failed_broadcast_keeps_the_change(w):
    async def broken(*args):
        raise OSError

    assert isinstance(await w.publish(w.alex, "a.py", b"x\n", broadcast=broken), Accepted)
    assert await w.version() == 1


# --- sync.py: the row lock ---

async def test_publishes_at_the_same_time_get_different_versions(w):
    replies = await asyncio.gather(*(w.publish(w.alex, f"f{i}.py", b"x\n") for i in range(12)))
    assert sorted(r.version for r in replies) == list(range(1, 13))
    assert await w.version() == 12


async def test_the_same_line_at_the_same_time_has_one_winner(w):
    await w.publish(w.alex, "a.py", b"base\n")
    replies = await asyncio.gather(
        w.publish(w.alex, "a.py", b"alex\n", base=1), w.publish(w.sam, "a.py", b"sam\n", base=1))
    assert sorted(type(r).__name__ for r in replies) == ["Accepted", "Conflict"]


async def test_two_copies_of_one_request_at_the_same_time(w):
    request_id = uuid.uuid4()
    first, second = await asyncio.gather(
        *(w.publish(w.alex, "a.py", b"x\n", request_id=request_id) for _ in range(2)))
    assert first == second and await w.version() == 1 and len(w.events) == 1


async def test_a_lock_on_one_project_does_not_block_another(w):
    other = await World(w.db).setup()
    async with w.db.transaction() as tx:
        await tx.execute("SELECT 1 FROM projects WHERE id = $1 FOR UPDATE", w.id)
        waiting = asyncio.create_task(w.publish(w.alex, "a.py", b"x\n"))
        assert isinstance(await asyncio.wait_for(other.publish(other.alex, "a.py", b"x\n"), 8), Accepted)
        assert not waiting.done()
    assert isinstance(await waiting, Accepted)


# --- sync.py: catching up ---

async def test_catching_up(w, monkeypatch):
    await w.publish(w.alex, "a.py", b"1\n")
    await w.publish(w.sam, "b.py", b"2\n")
    await w.publish(w.alex, "a.py", None, base=1)
    found = await sync.changes_since(w.db, w.id, w.alex, 1)
    assert found.current_version == 3
    assert [(c.version, c.path, c.kind, c.author.name) for c in found.changes] == [
        (2, "b.py", "write", "Sam"), (3, "a.py", "delete", "Alex")]
    monkeypatch.setattr(sync, "CATCH_UP_LIMIT", 2)
    assert [c.version for c in (await sync.changes_since(w.db, w.id, w.alex, 0)).changes] == [1, 2]


# --- The tables' own rules ---

async def test_deleting_a_project_deletes_everything_in_it(w):
    await w.publish(w.alex, "a.py", b"base\n")
    await w.publish(w.alex, "a.py", b"alex\n", base=1)
    await w.publish(w.sam, "a.py", b"sam\n", base=1)
    await w.val("DELETE FROM projects WHERE id = $1", w.id)
    for table in ("members", "blobs", "changes", "publish_replies", "conflicts"):
        assert await w.val(f"SELECT count(*) FROM {table} WHERE project_id = $1", w.id) == 0, table
    assert await member_for_token(w.db, w.alex_token) is None


async def test_a_change_cannot_use_another_projects_member_or_blob(w):
    other = await World(w.db).setup()
    await other.publish(other.alex, "a.py", b"theirs\n")
    sql = """INSERT INTO changes (project_id, version, path, kind, hash, author, summary)
             VALUES ($1, 1, 'a.py', $2, $3, $4, '')"""
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await w.val(sql, w.id, "delete", None, other.alex.id)
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await w.val(sql, w.id, "write", hash_bytes(b"theirs\n"), w.alex.id)


async def test_only_one_open_conflict_per_file(w):
    await w.publish(w.alex, "a.py", b"x\n")
    sql = """INSERT INTO conflicts (project_id, path, live_version, live_author, held_by, regions)
             VALUES ($1, 'a.py', 1, $2, $3, '[]')"""
    await w.val(sql, w.id, w.alex.id, w.sam.id)
    with pytest.raises(asyncpg.UniqueViolationError):
        await w.val(sql, w.id, w.alex.id, w.sam.id)


# --- Over HTTP, the way a laptop calls it ---

@pytest.fixture
async def http(w):
    app = FastAPI()
    app.state.db = w.db
    app.state.hub = w
    app.include_router(sync.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def test_the_whole_path_over_http(w, http):
    headers = {"Authorization": f"Bearer {w.alex_token}"}
    data = bytes(range(256))
    reply = await http.post(f"/projects/{w.id}/publish", headers={**headers, "Content-Type": "application/json"},
                            content=make("logo.png", data).model_dump_json())
    assert reply.status_code == 200 and isinstance(publish_result.validate_json(reply.content), Accepted)
    changes = (await http.get(f"/projects/{w.id}/changes?since=0", headers=headers)).json()
    [change] = changes["changes"]
    blob = await http.get(f"/projects/{w.id}/blobs/{change['content_hash']}", headers=headers)
    assert blob.content == data


async def test_http_refuses_strangers_and_other_projects(w, http):
    other = await World(w.db).setup()
    url = f"/projects/{w.id}/changes"
    assert (await http.get(url)).status_code == 401
    assert (await http.get(url, headers={"Authorization": f"Bearer {other.alex_token}"})).status_code == 403
    mine = {"Authorization": f"Bearer {w.alex_token}"}
    assert (await http.get(f"/projects/{w.id}/blobs/{'0' * 64}", headers=mine)).status_code == 404


@pytest.mark.parametrize("since", ["-1", "99999999999"])
async def test_a_silly_version_number_is_refused_politely(w, http, since):
    reply = await http.get(f"/projects/{w.id}/changes?since={since}",
                           headers={"Authorization": f"Bearer {w.alex_token}"})
    assert reply.status_code == 422
