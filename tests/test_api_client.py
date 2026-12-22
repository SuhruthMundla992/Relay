"""Tests for relay_cli/api_client.py. See planning/plan/tests/test_api_client.md.

The real-server cases run with: pytest --db
"""

import ssl
import uuid

import httpx
import pytest
from test_main import server  # noqa: F401  (a fixture: the real server on a free port)
from test_sync_engine import FakeClock, Laptop

from relay_cli import tls
from relay_cli.api_client import ApiClient, NotAllowed, NotLoggedIn, Refused, TooManyTries
from relay_cli.config import InsecureServer
from relay_cli.sync_engine import Offline, Reconnected
from relay_core.hashing import hash_bytes
from relay_core.schemas import Accepted, Conflict, ConflictState, PublishChange, ResolveConflict
from relay_server import projects
from relay_server.projects import CodeGuard

PROJECT = uuid.uuid4()


def write(path, data, base=None):
    return PublishChange(request_id=uuid.uuid4(), path=path, kind="write", base_version=base,
                         content=data, content_hash=hash_bytes(data))


# --- No server needed: what each failure becomes ---

def answering(status, body=b"", headers=None, seen=None):
    def reply(request):
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, content=body, headers=headers)
    return httpx.MockTransport(reply)


def client(transport, token="tok"):
    return ApiClient("https://relay.example", token, PROJECT, transport=transport)


def test_certificates_are_loaded_once_and_not_at_all_for_this_computer(monkeypatch):
    """Loading them took 1.4 seconds, for every request the relay app made (Dec 21)."""
    loaded = []
    real = httpx.create_ssl_context
    monkeypatch.setattr(httpx, "create_ssl_context", lambda *a, **k: loaded.append(1) or real(*a, **k))
    tls._trusted.cache_clear()
    ApiClient("http://127.0.0.1:8000")
    ApiClient("http://localhost:8000", "tok")
    assert loaded == []
    ApiClient("https://relay.example")
    ApiClient("https://relay.example", "tok")
    assert loaded == [1]
    secure, local = tls.context("https://relay.example"), tls.context("http://127.0.0.1")
    for context in (secure, local):  # sharing one must never mean checking less
        assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert secure.cert_store_stats()["x509_ca"] > 0 and local.cert_store_stats()["x509_ca"] == 0


@pytest.mark.parametrize("status", [500, 502, 503, 504])
async def test_server_errors_mean_try_again_later(status):
    async with client(answering(status)) as api:
        with pytest.raises(Offline):
            await api.changes_since(0)


@pytest.mark.parametrize("error", [httpx.ConnectError("no"), httpx.ReadTimeout("slow"), httpx.RemoteProtocolError("cut")])
async def test_network_trouble_means_offline(error):
    def fail(request):
        raise error
    async with client(httpx.MockTransport(fail)) as api:
        with pytest.raises(Offline):
            await api.fetch("a" * 64)


@pytest.mark.parametrize("status, kind", [(401, NotLoggedIn), (403, NotAllowed), (404, Refused), (422, Refused)])
async def test_refusals_keep_the_servers_reason(status, kind):
    async with client(answering(status, b'{"detail": "Because."}')) as api:
        with pytest.raises(kind) as e:
            await api.info()
    assert str(e.value) == "Because." and e.value.status == status


async def test_a_refusal_without_a_reason_still_says_something():
    async with client(answering(400, b"<html>oops</html>")) as api:
        with pytest.raises(Refused, match="400"):
            await api.info()


@pytest.mark.parametrize("header, wait", [("17", 17), ("soon", 60), (None, 60)])
async def test_too_many_tries_says_how_long_to_wait(header, wait):
    headers = {"Retry-After": header} if header else {}
    async with client(answering(429, b'{"detail": "Slow down."}', headers)) as api:
        with pytest.raises(TooManyTries) as e:
            await api.join("ABCDEF", "Alex")
    assert e.value.wait == wait


async def test_every_request_carries_the_token():
    seen = []
    async with client(answering(200, b'{"current_version": 0, "changes": []}', seen=seen)) as api:
        await api.changes_since(5)
    assert seen[0].headers["Authorization"] == "Bearer tok" and seen[0].url.params["since"] == "5"


async def test_a_redirect_is_never_followed():
    seen = []
    async with client(answering(302, headers={"Location": "https://elsewhere.example/steal"}, seen=seen)) as api:
        with pytest.raises(Refused):
            await api.info()
    assert len(seen) == 1  # the token never went to the other address


async def test_a_missing_conflict_is_none():
    async with client(answering(404, b'{"detail": "No such conflict."}')) as api:
        assert await api.conflict(uuid.uuid4()) is None


def test_an_unencrypted_server_is_refused():
    with pytest.raises(InsecureServer):
        ApiClient("http://relay.example", "tok")


async def test_a_client_without_a_project_says_so():
    async with ApiClient("https://relay.example", transport=answering(200)) as api:
        with pytest.raises(ValueError):
            await api.files()


# --- The real server ---

@pytest.fixture(autouse=True)
def fresh_code_guard(monkeypatch):
    monkeypatch.setattr(projects, "_guard", CodeGuard())  # wrong-code counts can't leak between tests


async def project(server, name="Alex"):  # noqa: F811
    async with ApiClient(f"http://{server}") as api:
        made = await api.create_project("demo", name)
    return made, ApiClient(f"http://{server}", made.device_token, made.project_id)


@pytest.mark.real_db
async def test_every_request_against_the_real_server(server):  # noqa: F811
    made, alex = await project(server)
    async with ApiClient(f"http://{server}") as anyone:
        joined = await anyone.join(made.code.lower(), "Sam")
    sam = ApiClient(f"http://{server}", joined.device_token, joined.project_id)
    async with alex, sam:
        assert [m.name for m in (await sam.info()).members] == ["Alex", "Sam"]
        reply = await alex.publish(write("a.py", b"base\n"))
        assert isinstance(reply, Accepted) and reply.version == 1
        changes = await sam.changes_since(0)
        assert [c.path for c in changes.changes] == ["a.py"]
        assert await sam.fetch(changes.changes[0].content_hash) == b"base\n"
        assert [f.path for f in (await sam.files()).files] == ["a.py"]

        await alex.publish(write("a.py", b"alex\n", base=1))
        conflict = await sam.publish(write("a.py", b"sam\n", base=1))
        assert isinstance(conflict, Conflict)
        assert await sam.conflict(conflict.conflict_id) == ConflictState(resolved=None)
        assert await sam.conflict(uuid.uuid4()) is None
        decided = await alex.resolve(conflict.conflict_id, ResolveConflict(choice="mine"))
        assert (await sam.conflict(conflict.conflict_id)).resolved == decided


@pytest.mark.real_db
async def test_an_agent_session_against_the_real_server(server):  # noqa: F811
    made, alex = await project(server)
    async with alex:
        started = await alex.start_session("Claude Code", "fixing login")
        await alex.heartbeat(started.session_id, doing="testing")
        [entry] = (await alex.board()).sessions
        assert (entry.name, entry.agent, entry.doing, entry.online) == ("Alex", "Claude Code", "testing", True)
        await alex.end_session(started.session_id)
        assert (await alex.board()).sessions == []
        with pytest.raises(Refused) as e:
            await alex.heartbeat(started.session_id)
        assert e.value.status == 410  # relay mcp starts a new session when it sees this


@pytest.mark.real_db
async def test_refusals_from_the_real_server(server):  # noqa: F811
    made, alex = await project(server)
    other, kim = await project(server, "Kim")
    stranger = ApiClient(f"http://{server}", "not-a-token", made.project_id)
    wrong_project = ApiClient(f"http://{server}", other.device_token, made.project_id)
    async with alex, kim, stranger, wrong_project, ApiClient(f"http://{server}") as anyone:
        with pytest.raises(NotLoggedIn):
            await stranger.info()
        with pytest.raises(NotAllowed):
            await wrong_project.files()
        with pytest.raises(Refused) as e:
            await anyone.join("ZZZZZZ", "Sam")
        assert e.value.status == 404
        for _ in range(7):
            with pytest.raises(Refused):
                await anyone.join("ZZZZZZ", "Sam")
        with pytest.raises(TooManyTries):
            await anyone.join(made.code, "Sam")


@pytest.mark.real_db
async def test_a_stopped_server_means_offline(server):  # noqa: F811
    async with ApiClient("http://127.0.0.1:9", "tok", PROJECT) as api:  # nothing listens on port 9
        with pytest.raises(Offline):
            await api.changes_since(0)


# --- Two laptops' sync engines through the real server ---

class RealServer:
    """Gives each Laptop an ApiClient with its own token, in place of the fake server."""

    def __init__(self, url, project_id, tokens):
        self.url, self.project_id, self.tokens = url, project_id, tokens
        self.clients = []

    def client(self, name):
        api = ApiClient(self.url, self.tokens[name], self.project_id)
        self.clients.append(api)
        return api


@pytest.mark.real_db
async def test_two_laptops_sync_through_the_real_server(server, tmp_path):  # noqa: F811
    made, alex_api = await project(server)
    await alex_api.close()
    async with ApiClient(f"http://{server}") as anyone:
        joined = await anyone.join(made.code, "Sam")
    real = RealServer(f"http://{server}", made.project_id,
                      {"Alex": made.device_token, "Sam": joined.device_token})
    clock = FakeClock()
    alex, sam = Laptop(tmp_path / "alex", real, "Alex", clock), Laptop(tmp_path / "sam", real, "Sam", clock)
    try:
        # A new file reaches the other laptop.
        await alex.save("app.py", b"one\ntwo\nthree\nfour\nfive\n")
        await alex.settle()
        await sam.engine.handle(Reconnected())  # stands in for live updates: catch up
        assert sam.read("app.py") == b"one\ntwo\nthree\nfour\nfive\n"

        # Edits to different lines merge, on both laptops.
        await alex.save("app.py", b"ONE\ntwo\nthree\nfour\nfive\n")
        await alex.settle()
        await sam.save("app.py", b"one\ntwo\nthree\nfour\nFIVE\n")
        await sam.settle()
        assert sam.read("app.py") == b"ONE\ntwo\nthree\nfour\nFIVE\n"
        await alex.engine.handle(Reconnected())
        assert alex.read("app.py") == b"ONE\ntwo\nthree\nfour\nFIVE\n"

        # The same line: Sam's file is held, then Alex keeps Sam's version and both match.
        await alex.save("app.py", b"ONE\ntwo\nALEX\nfour\nFIVE\n")
        await alex.settle()
        await sam.save("app.py", b"ONE\ntwo\nSAM\nfour\nFIVE\n")
        await sam.settle()
        assert sam.engine.held == ["app.py"]
        conflict_id = uuid.UUID(sam.engine._held["app.py"]["conflict_id"])
        await real.clients[0].resolve(conflict_id, ResolveConflict(choice="mine"))
        await sam.engine.handle(Reconnected())  # asks about the held file
        await alex.engine.handle(Reconnected())
        assert sam.engine.held == []
        assert alex.read("app.py") == sam.read("app.py") == b"ONE\ntwo\nSAM\nfour\nFIVE\n"
    finally:
        for api in real.clients:
            await api.close()
