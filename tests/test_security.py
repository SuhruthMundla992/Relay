"""The database's safety rules (migration 012) and the server's refusal to log in as an admin.
See planning/plan/tests/test_security.md.

The database tests run with: pytest --db
"""

import secrets
import uuid

import asyncpg
import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from relay_server import hub
from relay_server import main as server_main
from relay_server.config import Settings

CODE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # the letters project codes may use


def _new_code() -> str:
    return "".join(secrets.choice(CODE_LETTERS) for _ in range(6))

real_db = pytest.mark.real_db


# --- No database needed ---

def test_the_role_setting_takes_only_a_plain_name():
    good = "postgresql://u:p@localhost:5432/db"
    assert Settings(_env_file=None, DATABASE_URL=good, RELAY_DB_ROLE=" relay_app ").database_role == "relay_app"
    assert Settings(_env_file=None, DATABASE_URL=good, RELAY_DB_ROLE="").database_role is None
    for bad in ("relay_app; DROP TABLE x", "Relay", "a b"):
        with pytest.raises(ValueError):
            Settings(_env_file=None, DATABASE_URL=good, RELAY_DB_ROLE=bad)


def test_dev_mode_only_runs_on_this_computer():
    """Dev mode lets anyone with a project code join without an account: never on a hosted server."""
    good = "postgresql://u:p@localhost:5432/db"
    for here in ("127.0.0.1", "localhost", "::1"):
        assert Settings(_env_file=None, DATABASE_URL=good, RELAY_DEV_MODE=True, RELAY_HOST=here).dev_mode
    with pytest.raises(ValueError, match="dev mode"):
        Settings(_env_file=None, DATABASE_URL=good, RELAY_DEV_MODE=True, RELAY_HOST="0.0.0.0")
    hosted = Settings(_env_file=None, DATABASE_URL=good, RELAY_DEV_MODE=False, RELAY_HOST="0.0.0.0")
    assert hosted.host == "0.0.0.0" and not hosted.dev_mode


# Routes that aren't about one project, each checked by hand: a new one must be added here on purpose.
NOT_ABOUT_ONE_PROJECT = {
    "/health",                                  # says nothing about any project
    "/projects", "/join",                       # dev mode only (refused on a hosted server)
    "/sign-in", "/sign-out", "/me",             # the signed-in account itself
    "/account/projects", "/account/join",       # need a signed-in account
    "/account/join/{request_id}",               # only the account that asked (WHERE account_id)
    "/account/requests/{request_id}",           # only the project's owner
    "/admin/stats",                             # only RELAY_ADMIN_EMAILS (test_admin.py); 404 for everyone else
    "/", "/get", "/install.ps1", "/install.sh",  # Get Relay: public on purpose, no project data (downloads.py)
    "/fingerprint",                             # which laptop code the server hands out: public, no data
    "/download/{name}",                         # only the one Relay package (test_downloads.py)
    "/robots.txt", "/sitemap.xml",              # for search engines: public on purpose, no data
    "/favicon.ico", "/apple-touch-icon.png", "/icon-512.png", "/og.png",  # fixed images (relay_server/site)
}
# Something to put in each part of a route's address. The project is filled in separately.
PLACEHOLDERS = {"session_id": str(uuid.uuid4()), "conflict_id": str(uuid.uuid4()), "client_id": str(uuid.uuid4()),
                "member_id": str(uuid.uuid4()), "device_id": str(uuid.uuid4()),
                "number": "1", "content_hash": "0" * 64}


def _every_route(routes):
    for route in routes:
        inner = getattr(route, "original_router", None)
        yield from (_every_route(inner.routes) if inner is not None else [route])


# --- With a database ---

@real_db
async def test_every_table_has_row_level_security_and_only_relay_apps_rule(db, db_schema):
    async with db.connection() as conn:
        tables = await conn.fetch(
            """SELECT c.relname, c.relrowsecurity,
                      array(SELECT p.polname FROM pg_policy p WHERE p.polrelid = c.oid ORDER BY 1) AS rules
               FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = $1 AND c.relkind = 'r' ORDER BY 1""", db_schema)
    assert len(tables) >= 22
    # A table a later migration adds must turn this on too (and add the relay_app_all rule).
    missing = [t["relname"] for t in tables if not t["relrowsecurity"] or t["rules"] != ["relay_app_all"]]
    assert missing == [], f"tables without row-level security or relay_app's rule: {missing}"


@real_db
async def test_relay_app_reads_and_writes_rows_but_cannot_change_anything_else(db, db_schema):
    async with db.connection() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL ROLE relay_app")
            powers = await conn.fetchrow(
                "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname = current_user")
            assert not any(powers.values())
            code = _new_code()
            await conn.execute("INSERT INTO projects (name, code) VALUES ('p', $1)", code)
            assert await conn.fetchval("SELECT count(*) FROM projects WHERE code = $1", code) == 1
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute("CREATE TABLE sneaky (x int)")
        async with conn.transaction():
            await conn.execute("SET LOCAL ROLE relay_app")
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute("ALTER TABLE projects ADD COLUMN sneaky int")
        async with conn.transaction():
            await conn.execute("SET LOCAL ROLE relay_app")
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute("CREATE ROLE sneaky")


@real_db
async def test_a_login_granted_access_by_mistake_still_sees_no_rows(db, db_schema):
    """Row-level security is the safety net: a grant without a rule shows nothing (like Supabase's anon)."""
    nobody = f"relay_test_nobody_{secrets.token_hex(4)}"
    async with db.connection() as conn:
        await conn.execute(f"CREATE ROLE {nobody} NOLOGIN")
        try:
            await conn.execute(f"GRANT USAGE ON SCHEMA {db_schema} TO {nobody}")
            await conn.execute(f"GRANT SELECT ON {db_schema}.projects TO {nobody}")
            await conn.execute("INSERT INTO projects (name, code) VALUES ('p', $1)", _new_code())
            async with conn.transaction():
                await conn.execute(f"SET LOCAL ROLE {nobody}")
                assert await conn.fetchval("SELECT count(*) FROM projects") == 0
        finally:
            await conn.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {db_schema} FROM {nobody}")
            await conn.execute(f"REVOKE ALL ON SCHEMA {db_schema} FROM {nobody}")
            await conn.execute(f"DROP ROLE {nobody}")


@real_db
def test_a_real_server_refuses_to_log_in_as_the_admin(db_url, db_schema, monkeypatch):
    monkeypatch.delenv("RELAY_DB_ROLE")  # as the admin: the tests' database login
    admin = server_main.create_app(Settings(_env_file=None, DATABASE_URL=db_url, RELAY_DEV_MODE=False),
                                   schema=db_schema)
    with pytest.raises(server_main.AdminLogin, match="relay_app"):
        with TestClient(admin):
            pass
    # Testing (dev mode) may use the admin; a real server acting as relay_app starts.
    with TestClient(server_main.create_app(Settings(_env_file=None, DATABASE_URL=db_url, RELAY_DEV_MODE=True),
                                           schema=db_schema)) as client:
        assert client.get("/health").json() == {"ok": True}
    as_app = Settings(_env_file=None, DATABASE_URL=db_url, RELAY_DEV_MODE=False, RELAY_DB_ROLE="relay_app")
    with TestClient(server_main.create_app(as_app, schema=db_schema)) as client:
        assert client.get("/health").json() == {"ok": True}


@real_db
def test_no_route_lets_one_project_see_into_another(db_url, db_schema):
    """Calls every route of project A with project B's laptop key, with a made-up key and with none.
    Each must be refused before it does anything. New routes are covered without changing this test."""
    app = server_main.create_app(Settings(_env_file=None, DATABASE_URL=db_url, RELAY_DEV_MODE=True), schema=db_schema)
    with TestClient(app) as client:
        a = client.post("/projects", json={"name": "secret", "your_name": "Alex"}).json()
        b = client.post("/projects", json={"name": "other", "your_name": "Sam"}).json()
        target = a["project_id"]
        keys = {"B's key": (f"Bearer {b['device_token']}", 403), "a made-up key": ("Bearer not-a-real-key", 401),
                "no key": (None, 401)}

        tried = 0
        for route in _every_route(app.routes):
            if isinstance(route, APIWebSocketRoute):
                continue
            if not isinstance(route, APIRoute):
                continue
            if "{project_id}" not in route.path:
                assert route.path in NOT_ABOUT_ONE_PROJECT, f"new route {route.path}: check who may use it"
                continue
            path = route.path.replace("{project_id}", target)
            for name, value in PLACEHOLDERS.items():
                path = path.replace("{" + name + "}", value)
            assert "{" not in path, f"add a placeholder for {path}"
            for method in route.methods:
                for who, (header, refused) in keys.items():
                    headers = {"Authorization": header} if header else {}
                    reply = client.request(method, path, json={}, headers=headers)
                    assert reply.status_code == refused, f"{method} {route.path} with {who}: {reply.status_code}"
                    assert "secret" not in reply.text
                tried += 1
        assert tried >= 37  # so this test can't pass by finding nothing

        # The live connection: B's key is turned away from A's updates.
        for header, code in ((f"Bearer {b['device_token']}", hub.NOT_A_MEMBER),
                             ("Bearer not-a-real-key", hub.UNKNOWN_TOKEN)):
            with pytest.raises(WebSocketDisconnect) as refused:
                with client.websocket_connect(f"/ws/projects/{target}", headers={"Authorization": header}) as ws:
                    ws.receive_text()
            assert refused.value.code == code

        # A's own key still works, so the refusals above weren't for some other reason.
        mine = {"Authorization": f"Bearer {a['device_token']}"}
        assert client.get(f"/projects/{target}", headers=mine).status_code == 200
