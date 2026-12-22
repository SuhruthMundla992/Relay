"""Tests for relay_cli/ws_client.py. See planning/plan/tests/test_ws_client.md.

Most cases use a tiny stand-in hub, so they need no database. The real-server
case runs with: pytest --db
"""

import asyncio
import json
import uuid

import pytest
from test_api_client import RealServer, project
from test_main import server  # noqa: F401  (a fixture: the real server on a free port)
from test_sync_engine import FakeClock, Laptop
from websockets.asyncio.server import serve

from relay_cli import ws_client
from relay_cli.api_client import ApiClient, NotAllowed, NotLoggedIn
from relay_cli.config import InsecureServer
from relay_cli.sync_engine import Reconnected
from relay_cli.ws_client import LiveConnection, live_url
from relay_core.hashing import hash_bytes
from relay_core.schemas import ChangePublished, ConflictOpened, ConflictRegion, ConflictResolved, Person

PROJECT = uuid.UUID(int=7)


def change(version):
    return ChangePublished(version=version, path="a.py", kind="write", content_hash=hash_bytes(b"x"),
                           author=Person(name="Alex"), summary="")


class StandIn:
    """A tiny hub. Each connection gets the next plan: messages to send, then how to close."""

    def __init__(self, plans):
        self.plans = list(plans)
        self.headers = []
        self.paths = []

    async def handler(self, websocket):
        self.headers.append(websocket.request.headers.get("Authorization"))
        self.paths.append(websocket.request.path)
        messages, close = self.plans.pop(0) if self.plans else ([], None)
        for m in messages:
            await websocket.send(m)
        if close is None:
            await websocket.wait_closed()  # stay open until the laptop leaves
        else:
            await websocket.close(close)


class Watcher:
    """Collects what the connection hands to the engine and the person."""

    def __init__(self):
        self.events, self.notes, self.waits = [], [], []

    def submit(self, event):
        self.events.append(event)

    async def sleep(self, seconds):
        self.waits.append(seconds)
        await asyncio.sleep(0)


async def run_against(plans, until, token="tok", alerts=None):
    hub, seen = StandIn(plans), Watcher()
    async with serve(hub.handler, "127.0.0.1", 0) as stand_in:
        port = stand_in.sockets[0].getsockname()[1]
        live = LiveConnection(f"http://127.0.0.1:{port}", token, PROJECT, seen.submit,
                              notify=seen.notes.append, sleep=seen.sleep,
                              alert=(lambda *a: alerts.append(a)) if alerts is not None else None)
        task = asyncio.create_task(live.run())
        try:
            for _ in range(500):
                if until(seen) or task.done():
                    break
                await asyncio.sleep(0.01)
        finally:
            if not task.done():
                task.cancel()
            result = await asyncio.gather(task, return_exceptions=True)
    return hub, seen, result[0]


# --- No database needed ---

@pytest.mark.parametrize("url, expected", [
    ("https://relay.example", f"wss://relay.example/ws/projects/{PROJECT}"),
    ("https://relay.example/", f"wss://relay.example/ws/projects/{PROJECT}"),
    ("http://127.0.0.1:8000", f"ws://127.0.0.1:8000/ws/projects/{PROJECT}"),
])
def test_the_live_address(url, expected):
    assert live_url(url, PROJECT) == expected


def test_an_unencrypted_server_is_refused():
    with pytest.raises(InsecureServer):
        live_url("http://relay.example", PROJECT)


async def test_connecting_catches_up_then_hands_over_events():
    events = [change(1).model_dump_json(), change(2).model_dump_json()]
    hub, seen, _ = await run_against([(events, None)], until=lambda s: len(s.events) >= 3)
    assert isinstance(seen.events[0], Reconnected)  # first: catch up on anything missed
    assert [e.version for e in seen.events[1:]] == [1, 2]
    assert hub.headers == ["Bearer tok"] and hub.paths == [f"/ws/projects/{PROJECT}"]


async def test_a_decision_is_handed_over():
    decided = ConflictResolved(conflict_id=uuid.uuid4(), path="a.py", choice="theirs",
                               resolved_by=Person(name="Alex"), version=3, content_hash=None)
    _, seen, _ = await run_against([([decided.model_dump_json()], None)], until=lambda s: len(s.events) >= 2)
    assert seen.events[1] == decided


async def test_a_new_conflict_is_told_to_the_person():
    opened = ConflictOpened(conflict_id=uuid.uuid4(), path="a.py",
                            regions=[ConflictRegion(start_line=1, base="", mine="a", theirs="b")],
                            between=[Person(name="Alex"), Person(name="Sam")])
    _, seen, _ = await run_against([([opened.model_dump_json()], None)], until=lambda s: s.notes)
    assert seen.notes == ["Alex and Sam both changed a.py. It stays as it is until one of them decides."]


async def test_a_new_conflict_pops_up_on_the_screen():
    opened = ConflictOpened(conflict_id=uuid.uuid4(), path="a.py",
                            regions=[ConflictRegion(start_line=1, base="", mine="a", theirs="b")],
                            between=[Person(name="Alex"), Person(name="Sam")])
    alerts = []
    await run_against([([opened.model_dump_json()], None)], until=lambda s: s.notes, alerts=alerts)
    assert alerts == [("Conflict in a.py",
                       "Alex and Sam both changed the same lines. Open Relay to choose which version to keep.")]


async def test_unknown_or_broken_messages_are_ignored():
    messages = ['{"type": "from_the_future"}', "not json", "[1, 2]", change(5).model_dump_json()]
    _, seen, _ = await run_against([(messages, None)], until=lambda s: len(s.events) >= 2)
    assert [type(e).__name__ for e in seen.events] == ["Reconnected", "ChangePublished"]


async def test_a_dropped_connection_reconnects_and_catches_up_again():
    plans = [([change(1).model_dump_json()], 1013), ([], 1011), ([change(2).model_dump_json()], None)]
    _, seen, _ = await run_against(plans, until=lambda s: len(s.events) >= 5)
    assert [type(e).__name__ for e in seen.events] == [
        "Reconnected", "ChangePublished", "Reconnected", "Reconnected", "ChangePublished"]


async def test_waiting_doubles_up_to_a_limit(monkeypatch):
    monkeypatch.setattr(ws_client.random, "uniform", lambda a, b: 1.0)

    async def refuse(connection, request):
        return connection.respond(503, "down")  # every try fails at once

    seen = Watcher()
    async with serve(lambda ws: None, "127.0.0.1", 0, process_request=refuse) as stand_in:
        port = stand_in.sockets[0].getsockname()[1]
        live = LiveConnection(f"http://127.0.0.1:{port}", "tok", PROJECT, seen.submit, sleep=seen.sleep)
        task = asyncio.create_task(live.run())
        for _ in range(1000):
            if len(seen.waits) >= 8:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert seen.waits[:8] == [1, 2, 4, 8, 16, 30, 30, 30]
    assert seen.events == []  # never connected, so nothing to catch up on yet


async def test_the_wait_resets_once_connected(monkeypatch):
    monkeypatch.setattr(ws_client.random, "uniform", lambda a, b: 1.0)
    _, seen, _ = await run_against([([], 1013), ([], 1013), ([], 1013)], until=lambda s: len(s.waits) >= 3)
    assert seen.waits[:3] == [1, 1, 1]  # each try did connect, so it never backs off


@pytest.mark.parametrize("code, error", [(4401, NotLoggedIn), (4403, NotAllowed)])
async def test_refusals_stop_instead_of_retrying(code, error):
    _, seen, result = await run_against([([], code)], until=lambda s: False)
    assert isinstance(result, error) and seen.waits == []


async def test_a_redirect_is_never_followed(monkeypatch):
    async def redirect(connection, request):
        return connection.respond(302, "moved")

    seen = Watcher()
    async with serve(lambda ws: None, "127.0.0.1", 0, process_request=redirect) as stand_in:
        port = stand_in.sockets[0].getsockname()[1]
        live = LiveConnection(f"http://127.0.0.1:{port}", "tok", PROJECT, seen.submit, sleep=seen.sleep)
        task = asyncio.create_task(live.run())
        for _ in range(300):
            if seen.waits:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert seen.waits and seen.events == []  # it treated the redirect as a failure and will retry


# --- The real server ---

@pytest.mark.real_db
async def test_live_updates_keep_two_laptops_in_sync(server, tmp_path):  # noqa: F811
    made, alex_api = await project(server)
    await alex_api.close()
    async with ApiClient(f"http://{server}") as anyone:
        joined = await anyone.join(made.code, "Sam")
    real = RealServer(f"http://{server}", made.project_id, {"Alex": made.device_token, "Sam": joined.device_token})
    clock = FakeClock()
    alex, sam = Laptop(tmp_path / "alex", real, "Alex", clock), Laptop(tmp_path / "sam", real, "Sam", clock)
    live = LiveConnection(f"http://{server}", joined.device_token, made.project_id, sam.engine.submit)
    sam_worker = asyncio.create_task(sam.engine.run())
    sam_live = asyncio.create_task(live.run())
    try:
        for _ in range(500):
            if live.connected:
                break
            await asyncio.sleep(0.01)
        await alex.save("app.py", b"hello from alex\n")
        await alex.settle()  # Alex publishes; Sam's laptop hears it live, with no asking
        for _ in range(500):
            if sam.read("app.py") == b"hello from alex\n":
                break
            await asyncio.sleep(0.02)
        assert sam.read("app.py") == b"hello from alex\n"
    finally:
        sam_live.cancel()
        sam_worker.cancel()
        await asyncio.gather(sam_live, sam_worker, return_exceptions=True)
        for api in real.clients:
            await api.close()
