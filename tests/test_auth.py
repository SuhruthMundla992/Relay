"""Tests for relay_server/auth.py. See planning/plan/tests/test_auth.md."""

from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute

from relay_server import sync
from relay_server.auth import Member, hash_token, new_device_token, project_member

PROJECT = uuid4()


class FakeDb:
    """Stands in for the database: token hash -> member row. The real SQL is not run."""

    def __init__(self):
        self.rows = {}
        self.error = None
        self.asked = []

    @asynccontextmanager
    async def connection(self):
        if self.error:
            raise self.error
        yield self

    async def fetchrow(self, sql, token_hash):
        self.asked.append(token_hash)
        return self.rows.get(token_hash)


@pytest.fixture
def db():
    return FakeDb()


@pytest.fixture
def token(db):
    token, token_hash = new_device_token()
    db.rows[token_hash] = {"id": uuid4(), "name": "Alex", "project_id": PROJECT, "device_id": uuid4()}
    return token


async def ask(db, header=None, project=PROJECT):
    app = FastAPI()
    app.state.db = db

    @app.get("/projects/{project_id}/me")
    async def me(member: Member = Depends(project_member)):
        return {"name": member.name}

    headers = {} if header is None else {"Authorization": header}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.get(f"/projects/{project}/me", headers=headers)


def test_tokens_are_long_random_and_stored_as_a_hash():
    token, token_hash = new_device_token()
    assert len(token) >= 43 and token != new_device_token()[0]
    assert token_hash == hash_token(token) and token not in token_hash


async def test_a_good_token_gets_in(db, token):
    reply = await ask(db, f"Bearer {token}")
    assert reply.status_code == 200 and reply.json() == {"name": "Alex"}
    assert db.asked == [hash_token(token)]  # the database never sees the token itself


@pytest.mark.parametrize("header", [None, "", "Bearer", "Bearer ", "Basic abc", "Bearer wrong"])
async def test_missing_or_unknown_tokens_get_401(db, token, header):
    assert (await ask(db, header)).status_code == 401


async def test_the_stored_hash_is_not_a_token(db, token):
    assert (await ask(db, f"Bearer {hash_token(token)}")).status_code == 401


async def test_another_project_gets_403(db, token):
    assert (await ask(db, f"Bearer {token}", project=uuid4())).status_code == 403


@pytest.mark.parametrize("error", [OSError("down"), TimeoutError()])
async def test_a_database_outage_is_503_not_401(db, token, error):
    db.error = error
    assert (await ask(db, f"Bearer {token}")).status_code == 503


def test_every_sync_route_checks_the_project():
    routes = [r for r in sync.router.routes if isinstance(r, APIRoute)]
    assert len(routes) == 3
    for route in routes:
        assert project_member in [d.call for d in route.dependant.dependencies], route.path
