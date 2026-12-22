"""Tests for relay_server/hub.py. See planning/plan/tests/test_hub.md.

FastAPI's TestClient runs the app in its own thread, so events are sent with
client.portal.call(...), which runs them inside the app.
"""

import asyncio
import json
import uuid
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from relay_core.hashing import hash_bytes
from relay_core.schemas import ChangePublished, Person, server_event
from relay_server import hub as hub_module
from relay_server import sync
from relay_server.auth import new_device_token
from relay_server.db import Database
from relay_server.hub import NOT_A_MEMBER, TRY_AGAIN, UNKNOWN_TOKEN, Hub

PROJECT, OTHER = uuid.uuid4(), uuid.uuid4()


class FakeDb:
    """Token hash -> member row, like the real lookup."""

    def __init__(self):
        self.rows, self.error = {}, None

    def add(self, name, project_id):
        token, token_hash = new_device_token()
        self.rows[token_hash] = {"id": uuid.uuid4(), "name": name, "project_id": project_id, "device_id": uuid.uuid4()}
        return {"Authorization": f"Bearer {token}"}

    @asynccontextmanager
    async def connection(self):
        if self.error:
            raise self.error
        yield self

    async def fetchrow(self, sql, token_hash):
        return self.rows.get(token_hash)

    async def execute(self, sql, *args):
        self.seen = args  # the laptop's last connection, noted by the hub


def event(version, path="a.py"):
    return ChangePublished(version=version, path=path, kind="write", content_hash=hash_bytes(path.encode()),
                           author=Person(name="Alex"), summary="")


@pytest.fixture
def app():
    app = FastAPI()
    app.state.db, app.state.hub = FakeDb(), Hub()
    app.include_router(hub_module.router)
    return app


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        yield client


def url(project_id=PROJECT):
    return f"/ws/projects/{project_id}"


def send(client, app, project_id, *events):
    for e in events:
        client.portal.call(app.state.hub.broadcast, project_id, e)


def leave(client, app, project_id, *sockets):
    """Disconnect and wait for the hub to notice. Leaving the `with` while the hub is still
    running makes TestClient stop the app mid-cleanup, which fails the test at random."""
    for ws in sockets:
        ws.close()
    for _ in range(200):
        if app.state.hub.connected(project_id) == 0:
            return
        client.portal.call(asyncio.sleep, 0.01)
    raise AssertionError("the hub never noticed the laptop leave")


def closed_with(client, headers, project_id=PROJECT):
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect(url(project_id), headers=headers) as ws:
            ws.receive_text()
    return e.value.code


def test_everyone_in_the_project_gets_each_event_in_order(client, app):
    alex, sam = app.state.db.add("Alex", PROJECT), app.state.db.add("Sam", PROJECT)
    with client.websocket_connect(url(), headers=alex) as a, client.websocket_connect(url(), headers=sam) as s:
        assert app.state.hub.connected(PROJECT) == 2
        send(client, app, PROJECT, event(1), event(2))
        for ws in (a, s):
            got = [server_event.validate_json(ws.receive_text()) for _ in range(2)]
            assert [e.version for e in got] == [1, 2]
        leave(client, app, PROJECT, a, s)


def test_other_projects_hear_nothing(client, app):
    kim = app.state.db.add("Kim", OTHER)
    with client.websocket_connect(url(OTHER), headers=kim) as ws:
        send(client, app, PROJECT, event(1))
        send(client, app, OTHER, event(7))
        assert json.loads(ws.receive_text())["version"] == 7  # not 1
        leave(client, app, OTHER, ws)


def test_a_broadcast_to_nobody_is_fine(client, app):
    send(client, app, PROJECT, event(1))


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}, {"Authorization": "Basic x"}])
def test_strangers_are_told_to_join_again(client, headers):
    assert closed_with(client, headers) == UNKNOWN_TOKEN


def test_members_of_another_project_are_refused(client, app):
    assert closed_with(client, app.state.db.add("Kim", OTHER)) == NOT_A_MEMBER
    assert app.state.hub.connected(PROJECT) == 0


def test_a_database_problem_says_try_again(client, app):
    headers = app.state.db.add("Alex", PROJECT)
    app.state.db.error = OSError("down")
    assert closed_with(client, headers) == TRY_AGAIN


def test_leaving_removes_the_laptop(client, app):
    with client.websocket_connect(url(), headers=app.state.db.add("Alex", PROJECT)) as ws:
        assert app.state.hub.connected(PROJECT) == 1
        leave(client, app, PROJECT, ws)
    send(client, app, PROJECT, event(1))  # and sending to it does nothing


class FakeLaptop:
    """A connection whose reading we control. TestClient's never blocks, so it can't be slow."""

    def __init__(self, headers, reads=True):
        self.headers = headers
        self.reads = reads
        self.got, self.closed_with = [], None
        self.gone = asyncio.Event()

    async def accept(self):
        pass

    async def send_text(self, text):
        if not self.reads:
            await asyncio.Event().wait()  # stuck forever
        self.got.append(json.loads(text)["version"])

    async def receive_text(self):
        await self.gone.wait()
        raise WebSocketDisconnect(1000)

    async def close(self, code=1000, reason=None):
        self.closed_with = code


async def connect(hub, db, laptop):
    task = asyncio.create_task(hub.serve(laptop, PROJECT, db))
    for _ in range(100):
        if hub.connected(PROJECT) and laptop in {li.websocket for li in hub._rooms[PROJECT]}:
            return task
        await asyncio.sleep(0.01)
    raise AssertionError("never connected")


async def test_a_laptop_that_falls_behind_is_dropped_and_told_to_catch_up(monkeypatch):
    monkeypatch.setattr(hub_module, "QUEUE_LIMIT", 3)
    hub, db = Hub(), FakeDb()
    stuck = FakeLaptop(db.add("Alex", PROJECT), reads=False)
    task = await connect(hub, db, stuck)
    for v in range(1, 10):
        await hub.broadcast(PROJECT, event(v))
    await asyncio.wait_for(task, 5)
    assert stuck.closed_with == TRY_AGAIN and hub.connected(PROJECT) == 0


async def test_a_stuck_send_times_out(monkeypatch):
    monkeypatch.setattr(hub_module, "SEND_TIMEOUT", 0.05)
    hub, db = Hub(), FakeDb()
    stuck = FakeLaptop(db.add("Alex", PROJECT), reads=False)
    task = await connect(hub, db, stuck)
    await hub.broadcast(PROJECT, event(1))
    await asyncio.wait_for(task, 5)
    assert stuck.closed_with == TRY_AGAIN


async def test_a_slow_laptop_never_holds_up_the_others(monkeypatch):
    monkeypatch.setattr(hub_module, "QUEUE_LIMIT", 3)
    hub, db = Hub(), FakeDb()
    stuck, quick = FakeLaptop(db.add("Slow", PROJECT), reads=False), FakeLaptop(db.add("Quick", PROJECT))
    tasks = [await connect(hub, db, stuck), await connect(hub, db, quick)]
    for v in range(1, 30):
        await hub.broadcast(PROJECT, event(v))
        await asyncio.sleep(0)
    for _ in range(100):
        if len(quick.got) == 29:
            break
        await asyncio.sleep(0.01)
    assert quick.got == list(range(1, 30)) and stuck.closed_with == TRY_AGAIN
    quick.gone.set()
    await asyncio.wait_for(asyncio.gather(*tasks), 5)
    assert hub.connected(PROJECT) == 0


async def test_close_all_ends_every_connection():
    hub, db = Hub(), FakeDb()
    tasks = [await connect(hub, db, FakeLaptop(db.add(n, PROJECT))) for n in ("A", "B")]
    await hub.close_all()
    await asyncio.wait_for(asyncio.gather(*tasks), 5)
    assert hub.connected(PROJECT) == 0


# --- With the real database: publish over HTTP, hear it live ---

@pytest.mark.real_db
def test_a_publish_reaches_everyone_live(db_url, db_schema):
    @asynccontextmanager
    async def lifespan(app):
        app.state.db = Database(db_url, schema=db_schema)
        await app.state.db.connect()
        yield
        await app.state.db.close()

    app = FastAPI(lifespan=lifespan)
    app.state.hub = Hub()
    app.include_router(sync.router)
    app.include_router(hub_module.router)

    async def make_project():
        async with app.state.db.transaction() as tx:
            project_id = await tx.fetchval(
                "INSERT INTO projects (name, code) VALUES ('p', $1) RETURNING id",
                "".join("ABCDEFGHJKLMNPQRSTUVWXYZ23456789"[b % 32] for b in uuid.uuid4().bytes[:6]))
            tokens = []
            for name in ("Alex", "Sam"):
                member_id = await tx.fetchval(
                    "INSERT INTO members (project_id, name) VALUES ($1, $2) RETURNING id", project_id, name)
                token, token_hash = new_device_token()
                await tx.execute("INSERT INTO devices (member_id, token_hash) VALUES ($1, $2)", member_id, token_hash)
                tokens.append({"Authorization": f"Bearer {token}"})
        return project_id, tokens

    with TestClient(app) as client:
        project_id, (alex, sam) = client.portal.call(make_project)
        with client.websocket_connect(url(project_id), headers=sam) as ws:
            body = json.dumps({"request_id": str(uuid.uuid4()), "path": "a.py", "kind": "write", "base_version": None,
                               "content": "aGkK", "content_hash": hash_bytes(b"hi\n")})
            reply = client.post(f"/projects/{project_id}/publish", content=body,
                                headers={**alex, "Content-Type": "application/json"})
            assert reply.json()["status"] == "accepted"
            heard = server_event.validate_json(ws.receive_text())
            assert (heard.version, heard.path, heard.author.name) == (1, "a.py", "Alex")
            leave(client, app, project_id, ws)
