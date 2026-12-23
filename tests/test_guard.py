"""Tests for relay_server/guard.py: the size cap and the safety headers. No database."""

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from relay_server import guard
from relay_server.guard import BIG, SMALL, Guard


def _client() -> TestClient:
    app = FastAPI()
    read = []

    @app.post("/projects/{pid}/publish")
    @app.post("/projects/{pid}/notes")
    async def take(request: Request):
        read.append(len(await request.body()))
        return {"ok": True}

    @app.get("/")
    async def page():
        return {"ok": True}

    app.add_middleware(Guard)
    client = TestClient(app)
    client.read = read
    return client


def test_a_too_big_request_is_refused_before_its_body_is_read():
    client = _client()
    reply = client.post("/projects/p/notes", content=b"x" * (SMALL + 1))
    assert reply.status_code == 413 and client.read == []


def test_a_file_upload_may_be_as_big_as_the_biggest_file():
    assert BIG > guard.HARD_MAX * 4 // 3  # a 50 MB file, as base64 in JSON, still fits
    client = _client()
    assert client.post("/projects/p/publish", content=b"x" * (SMALL + 1)).status_code == 200


def test_a_claimed_size_over_the_cap_is_refused_without_reading():
    client = _client()
    reply = client.post("/projects/p/publish", content=b"{}", headers={"content-length": str(BIG + 1)})
    assert reply.status_code == 413 and client.read == []


def test_a_body_of_unknown_size_is_refused():
    client = _client()

    def chunks():
        yield b"x" * 10

    reply = client.post("/projects/p/notes", content=chunks())  # sent chunked, with no Content-Length
    assert reply.status_code == 411 and client.read == []


def test_ordinary_requests_pass_and_every_answer_has_the_safety_headers():
    client = _client()
    for reply in (client.get("/"), client.post("/projects/p/notes", json={"a": 1}),
                  client.post("/projects/p/notes", content=b"x" * (SMALL + 1))):
        assert reply.headers["x-frame-options"] == "DENY"
        assert reply.headers["content-security-policy"] == "frame-ancestors 'none'"
        assert "max-age" in reply.headers["strict-transport-security"]
        assert reply.headers["x-content-type-options"] == "nosniff"
    assert client.read == [7]
