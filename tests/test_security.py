"""The database's safety rules (migration 012) and the server's refusal to log in as an admin.
See plan/tests/test_security.md.

The database tests run with: pytest --db
"""

import secrets

import asyncpg
import pytest
from fastapi.testclient import TestClient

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
