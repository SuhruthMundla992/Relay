"""Tests for relay_server/main.py: the whole server, really running. See planning/plan/tests/test_main.md.

The database tests run with: pytest --db
"""

import asyncio
import base64
import json
import uuid

import httpx
import pytest
import uvicorn
import websockets
from fastapi.routing import APIRoute, APIWebSocketRoute

from relay_core.hashing import hash_bytes
from relay_server import main
from relay_server.auth import current_member, project_member
from relay_server.config import Settings

GOOD = "postgresql://user:pw@db.example:5432/postgres?sslmode=require"


def settings(url=GOOD, dev_mode=True):
    return Settings(_env_file=None, DATABASE_URL=url, RELAY_DEV_MODE=dev_mode)


# --- No database needed ---

def all_routes(routes):
    """Every route, including those inside included routers (FastAPI keeps those nested)."""
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from all_routes(inner.routes)
        else:
            yield route


def test_every_part_is_plugged_in():
    app = main.create_app(settings())
    paths = {r.path for r in all_routes(app.routes) if isinstance(r, (APIRoute, APIWebSocketRoute))}
    assert {"/projects", "/join", "/projects/{project_id}", "/projects/{project_id}/files",
            "/projects/{project_id}/publish", "/projects/{project_id}/changes",
            "/projects/{project_id}/blobs/{content_hash}", "/projects/{project_id}/conflicts/{conflict_id}",
            "/projects/{project_id}/conflicts/{conflict_id}/resolve", "/ws/projects/{project_id}",
            "/projects/{project_id}/sessions", "/projects/{project_id}/sessions/{session_id}",
            "/projects/{project_id}/board", "/projects/{project_id}/sessions/{session_id}/claims",
            "/projects/{project_id}/sessions/{session_id}/claims/release",
            "/projects/{project_id}/sessions/{session_id}/notes",
            "/projects/{project_id}/sessions/{session_id}/notes/{number}/respond",
            "/projects/{project_id}/sessions/{session_id}/notes/{number}/flag",
            "/projects/{project_id}/notes/recall", "/projects/{project_id}/settings",
            "/projects/{project_id}/prompts", "/projects/{project_id}/prompts/{client_id}/edited",
            "/projects/{project_id}/prompts/{client_id}/finished", "/projects/{project_id}/prompt-sharing",
            "/projects/{project_id}/sessions/{session_id}/briefing",
            "/projects/{project_id}/history", "/projects/{project_id}/snapshot", "/projects/{project_id}/restores",
            "/projects/{project_id}/restores/{number}", "/projects/{project_id}/restores/{number}/answer",
            "/projects/{project_id}/restores/{number}/cancel",
            "/health"} <= paths


def test_every_project_route_checks_membership():
    app = main.create_app(settings())
    checked = 0
    for route in all_routes(app.routes):
        if isinstance(route, APIRoute) and "{project_id}" in route.path:
            checked += 1
            assert project_member in [d.call for d in route.dependant.dependencies], route.path
            assert current_member not in [d.call for d in route.dependant.dependencies], route.path
    assert checked == 37  # so this test can't pass by finding nothing


def test_the_api_map_is_only_shown_in_dev_mode():
    assert main.create_app(settings(dev_mode=True)).docs_url == "/docs"
    off = main.create_app(settings(dev_mode=False))
    assert off.docs_url is None and off.openapi_url is None


def test_it_only_listens_on_this_computer():
    assert main.HOST == "127.0.0.1"
    assert settings().host == "127.0.0.1"  # unless RELAY_HOST says otherwise


# --- The real server, with the real database ---

@pytest.fixture
async def server(db_url, db_schema):
    """uvicorn on a free port, using the throwaway test schema."""
    app = main.create_app(settings(db_url), schema=db_schema)
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on")
    running = uvicorn.Server(config)
    task = asyncio.create_task(running.serve())
    for _ in range(500):
        if running.started:
            break
        await asyncio.sleep(0.02)
    assert running.started, "the server didn't start"
    port = running.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"127.0.0.1:{port}"
    finally:
        running.should_exit = True
        await asyncio.wait_for(task, 10)


def write(path, data, base=None):
    return {"request_id": str(uuid.uuid4()), "path": path, "kind": "write", "base_version": base,
            "content": base64.b64encode(data).decode(), "content_hash": hash_bytes(data)}


@pytest.mark.real_db
async def test_two_laptops_through_the_real_server(server):
    async with httpx.AsyncClient(base_url=f"http://{server}") as http:
        assert (await http.get("/health")).json() == {"ok": True}

        # Alex makes a project; Sam joins it with the code.
        alex = (await http.post("/projects", json={"name": "demo", "your_name": "Alex"})).json()
        sam = (await http.post("/join", json={"code": alex["code"], "your_name": "Sam"})).json()
        project = alex["project_id"]
        as_alex = {"Authorization": f"Bearer {alex['device_token']}"}
        as_sam = {"Authorization": f"Bearer {sam['device_token']}"}

        # Sam connects live, then Alex publishes a file.
        async with websockets.connect(f"ws://{server}/ws/projects/{project}", additional_headers=as_sam) as live:
            reply = await http.post(f"/projects/{project}/publish", json=write("app.py", b"x = 1\n"),
                                    headers=as_alex)
            assert reply.json()["status"] == "accepted"
            heard = json.loads(await asyncio.wait_for(live.recv(), 10))
            assert (heard["type"], heard["path"], heard["version"]) == ("change_published", "app.py", 1)

            # Sam downloads it, the way a laptop would.
            blob = await http.get(f"/projects/{project}/blobs/{heard['content_hash']}", headers=as_sam)
            assert blob.content == b"x = 1\n"

            # Both edit the same line: Sam's waits as a conflict, and Alex decides.
            await http.post(f"/projects/{project}/publish", json=write("app.py", b"x = 2\n", base=1), headers=as_alex)
            conflict = (await http.post(f"/projects/{project}/publish", json=write("app.py", b"x = 3\n", base=1),
                                        headers=as_sam)).json()
            assert conflict["status"] == "conflict"
            decided = await http.post(f"/projects/{project}/conflicts/{conflict['conflict_id']}/resolve",
                                      json={"choice": "mine"}, headers=as_alex)
            assert decided.json()["choice"] == "mine"
            types = [json.loads(await asyncio.wait_for(live.recv(), 10))["type"] for _ in range(4)]
            assert types == ["change_published", "conflict_opened", "change_published", "conflict_resolved"]

        files = (await http.get(f"/projects/{project}/files", headers=as_sam)).json()
        assert files["version"] == 3 and [f["path"] for f in files["files"]] == ["app.py"]
        assert (await http.get(f"/projects/{project}/blobs/{files['files'][0]['hash']}",
                               headers=as_sam)).content == b"x = 3\n"


@pytest.mark.real_db
async def test_strangers_get_nothing_from_the_real_server(server):
    async with httpx.AsyncClient(base_url=f"http://{server}") as http:
        alex = (await http.post("/projects", json={"name": "demo", "your_name": "Alex"})).json()
        project = alex["project_id"]
        assert (await http.get(f"/projects/{project}/files")).status_code == 401
        with pytest.raises(websockets.ConnectionClosed) as e:
            async with websockets.connect(f"ws://{server}/ws/projects/{project}") as live:
                await asyncio.wait_for(live.recv(), 10)
        assert e.value.rcvd.code == 4401


async def test_a_database_that_is_down_stops_the_server_from_starting():
    app = main.create_app(settings("postgresql://user:pw@127.0.0.1:9/nowhere"))
    with pytest.raises(OSError):
        async with app.router.lifespan_context(app):
            pass


async def test_a_database_problem_mid_request_is_503(db_url, db_schema, monkeypatch):
    app = main.create_app(settings(db_url), schema=db_schema)

    async def broken(*args, **kwargs):
        raise ConnectionResetError("lost")

    monkeypatch.setattr(main.projects, "create", broken)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            reply = await http.post("/projects", json={"name": "demo", "your_name": "Alex"})
    assert reply.status_code == 503 and "database" in reply.json()["detail"]


test_a_database_problem_mid_request_is_503 = pytest.mark.real_db(test_a_database_problem_mid_request_is_503)
