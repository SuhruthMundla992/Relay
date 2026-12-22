"""Tests for the operator's dev page: relay_server/admin.py, monitor.py, and the relay app's /admin.
See planning/plan/tests/test_admin.md.

Supabase is never called: each test swaps in its own check_sign_in. The database tests run with: pytest --db
"""

import base64
import uuid

import httpx
import pytest

from relay_core.hashing import hash_bytes
from relay_server import main
from relay_server.accounts import Identity
from relay_server.config import Settings
from relay_server.monitor import Monitor

GOOD = "postgresql://user:pw@db.example:5432/postgres?sslmode=require"
real_db = pytest.mark.real_db
SECRET_TEXT = b"the launch password is hunter2"
SECRET_PATH = "secret-plans/acquisition.md"


# --- No database needed ---

def test_the_operator_list_is_plain_lower_case_emails():
    s = Settings(_env_file=None, DATABASE_URL=GOOD, RELAY_ADMIN_EMAILS=" Ana@Example.com , ,ben@example.com")
    assert s.admins == {"ana@example.com", "ben@example.com"}
    assert Settings(_env_file=None, DATABASE_URL=GOOD).admins == set()  # nobody unless listed


def test_the_monitor_counts_routes_times_and_errors():
    m = Monitor()
    for ms in range(1, 101):
        m.record("GET /projects/{project_id}/changes", float(ms), 200)
    m.record("POST /projects/{project_id}/publish", 7.0, 503)
    busiest, failing = m.summary()
    assert busiest == {"route": "GET /projects/{project_id}/changes", "count": 100, "errors": 0,
                       "typical_ms": 51.0, "slow_ms": 96.0}
    assert failing["errors"] == 1 and m.errors[0]["route"] == "POST /projects/{project_id}/publish"


# --- With a database ---

@pytest.fixture
async def http(db):
    """The real server's routes, with Google sign-in on, and ana@example.com as the operator."""
    settings = Settings(_env_file=None, DATABASE_URL=GOOD, RELAY_DEV_MODE=False, SUPABASE_URL="https://abc.supabase.co",
                        SUPABASE_ANON_KEY="public-anon-key", RELAY_ADMIN_EMAILS="Ana@Example.com")
    app = main.create_app(settings)
    app.state.db = db
    fresh = uuid.uuid4().hex
    people = {"ana-token": Identity(f"auth-ana-{fresh}", "ana@example.com", "Ana"),
              "ben-token": Identity(f"auth-ben-{fresh}", "ben@example.com", "Ben")}

    async def check(access_token):
        return people.get(access_token)

    app.state.check_sign_in = check
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        client.app = app
        yield client


async def sign_in(http, who):
    reply = await http.post("/sign-in", json={"access_token": f"{who}-token"})
    assert reply.status_code == 200, reply.text
    return {"Authorization": f"Bearer {reply.json()['account_token']}"}


@real_db
async def test_only_the_operator_sees_the_dev_page(http):
    ana, ben = await sign_in(http, "ana"), await sign_in(http, "ben")
    # Everyone else gets 404, as if the page didn't exist: signed out, a made-up key, or another account.
    for headers in ({}, {"Authorization": "Bearer made-up"}, ben):
        assert (await http.get("/admin/stats", headers=headers)).status_code == 404
    reply = await http.get("/admin/stats", headers=ana)
    assert reply.status_code == 200, reply.text
    stats = reply.json()
    assert stats["totals"]["accounts"] >= 2 and stats["storage_limit_bytes"] == 500 * 1024 * 1024
    assert len(stats["syncs_by_hour"]) == 24
    assert stats["server"]["laptops_connected"] == 0
    # The requests just made are counted by their route.
    routes = {r["route"]: r for r in stats["requests"]}
    assert routes["POST /sign-in"]["count"] == 2 and routes["GET /admin/stats"]["count"] >= 3


@real_db
async def test_nobody_is_the_operator_unless_listed(http):
    ana = await sign_in(http, "ana")
    http.app.state.settings = http.app.state.settings.model_copy(update={"admin_emails": ""})
    assert (await http.get("/admin/stats", headers=ana)).status_code == 404


@real_db
async def test_the_dev_page_never_shows_contents_paths_or_prompts(http):
    ana = await sign_in(http, "ana")
    made = (await http.post("/account/projects", json={"name": "Moonshot", "your_name": "Ana"}, headers=ana)).json()
    project, laptop = made["project_id"], {"Authorization": f"Bearer {made['device_token']}"}
    published = await http.post(f"/projects/{project}/publish", headers=laptop, json={
        "request_id": str(uuid.uuid4()), "path": SECRET_PATH, "kind": "write", "base_version": None,
        "content": base64.b64encode(SECRET_TEXT).decode(), "content_hash": hash_bytes(SECRET_TEXT)})
    assert published.json()["status"] == "accepted"

    stats = (await http.get("/admin/stats", headers=ana)).json()
    text = str(stats)
    assert "hunter2" not in text and "acquisition" not in text and "secret-plans" not in text
    [mine] = [p for p in stats["projects"] if p["name"] == "Moonshot"]
    assert mine["owner"] == "Ana" and mine["people"] == 1 and mine["laptops"] == 1
    assert mine["stored_bytes"] == len(SECRET_TEXT) and mine["versions"] == 1
    assert sum(h["syncs"] for h in stats["syncs_by_hour"]) >= 1
    assert any(e["what"] == "Made a project" and e["project"] == "Moonshot" for e in stats["recent"])
    # Routes are counted with their pattern, never the real project id.
    assert all(project not in r["route"] for r in stats["requests"])


def test_the_relay_app_serves_the_dev_page_but_only_with_its_secret_and_a_sign_in(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from relay_cli import local_app

    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("RELAY_SERVER", "http://127.0.0.1:9")
    app = local_app.create_app("page-secret", None, local_app.LocalServer(port=-1), check_every=None)
    with TestClient(app) as c:
        assert "Relay · Dev page" in c.get("/admin").text
        assert c.get("/api/admin").status_code == 403  # without the page's secret
        signed_out = c.get("/api/admin", headers={"X-Relay-Token": "page-secret"})
        assert signed_out.status_code == 400 and "Sign in with Google" in signed_out.json()["error"]
