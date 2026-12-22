"""Shared pytest fixtures. See planning/plan/tests/conftest.md."""

import asyncio
import os
import re
import secrets
from pathlib import Path

import asyncpg
import pytest
from dotenv import dotenv_values

from relay_server import vault
from relay_server.db import Database

ROOT = Path(__file__).parent.parent
MIGRATIONS = ROOT / "relay_server" / "migrations"
# Each migration, in order, with how many times it names the real `relay` schema.
SCHEMA_MENTIONS = {"001_initial.sql": 3, "002_accounts.sql": 1, "003_sessions.sql": 1, "004_claims.sql": 1, "005_notes.sql": 1, "006_note_reasons.sql": 1,
                   "007_claim_tasks.sql": 1,
                   "008_fact_sources.sql": 1,
                   "009_prompts.sql": 1,
                   "010_briefings.sql": 1,
                   "011_restores.sql": 1,
                   "012_security.sql": 6, "013_people.sql": 1, "014_sealed_data.sql": 1,
                   "015_claim_queue.sql": 1}

# Tests run sealed, like a real server. This key protects nothing: it's only for throwaway test tables.
os.environ["RELAY_DATA_KEY"] = "dGVzdHMtb25seS1rZXktbm90LWEtc2VjcmV0LTAxMjM="
os.environ.pop("RELAY_OLD_DATA_KEYS", None)
vault.use(vault.Vault(vault.read_key(os.environ["RELAY_DATA_KEY"])))


def pytest_addoption(parser):
    parser.addoption("--db", action="store_true", help="also run the tests that use a real database")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--db"):
        return
    for item in items:
        if "real_db" in item.keywords:
            item.add_marker(pytest.mark.skip(reason="needs a real database: run pytest --db"))


def migration_for(schema: str) -> list[str]:
    """Every migration, in order, aimed at a throwaway schema instead of `relay`."""
    _check_test_schema(schema)
    found = sorted(p.name for p in MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql"))
    assert found == sorted(SCHEMA_MENTIONS), "a migration was added: list it in SCHEMA_MENTIONS"
    scripts = []
    for name in found:
        sql, changed = re.subn(r"\b(SCHEMA|search_path TO) relay\b", rf"\1 {schema}",
                               (MIGRATIONS / name).read_text(encoding="utf-8"))
        assert changed == SCHEMA_MENTIONS[name], f"{name} changed: make sure tests can't touch the real tables"
        scripts.append(sql)
    return scripts


def _check_test_schema(schema: str) -> None:
    if not re.fullmatch(r"test_[0-9a-f]{12}", schema):
        raise ValueError(f"not a test schema: {schema!r}")


@pytest.fixture(scope="session")
def db_url() -> str:
    values = {**dotenv_values(ROOT / ".env"), **os.environ}
    url = values.get("TEST_DATABASE_URL") or values.get("DATABASE_URL")
    if not url:
        pytest.skip("no TEST_DATABASE_URL or DATABASE_URL")
    return url


@pytest.fixture(scope="session")
def db_schema(db_url):
    """A fresh set of tables for this run, dropped at the end even if tests fail."""
    schema = f"test_{secrets.token_hex(6)}"

    async def run(*scripts):
        conn = await asyncpg.connect(db_url)
        try:
            for sql in scripts:
                await conn.execute(sql)
        finally:
            await conn.close()

    try:
        asyncio.run(run(*migration_for(schema)))
        yield schema
    finally:
        _check_test_schema(schema)  # never drop anything else
        asyncio.run(run(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))


@pytest.fixture
async def db(db_url, db_schema):
    database = Database(db_url, schema=db_schema)
    await database.connect()
    yield database
    await database.close()


@pytest.fixture(autouse=True)
def server_runs_as_relay_app(monkeypatch):
    """Every server a test starts acts as relay_app (migration 012), like a real one: a missing
    permission fails the test instead of only failing in production. The tests' own setup and
    checks (the `db` fixture) still use the admin login."""
    monkeypatch.setenv("RELAY_DB_ROLE", "relay_app")


@pytest.fixture(autouse=True)
def no_popups(monkeypatch):
    """Tests never put a real pop-up on the screen (relay_cli/popup.py)."""
    monkeypatch.setenv("RELAY_NO_POPUPS", "1")


@pytest.fixture(autouse=True)
def relay_by_name(monkeypatch):
    """Agent settings written in tests say plain "relay", not this computer's full path to it
    (connect.relay_program). tests/test_connect.py tests the real one."""
    from relay_cli import connect

    monkeypatch.setattr(connect, "relay_program", lambda: "relay")


@pytest.fixture(autouse=True)
def own_working_notes(monkeypatch, tmp_path):
    """Each test keeps its own record of where agents work (hooks.note_working), never in the real
    Relay home: tests run hooks in many folders from one process, which would otherwise look like an
    agent that moved to another project, and make relay mcp refuse."""
    from relay_cli import hooks

    place = tmp_path / "working-notes"
    monkeypatch.setattr(hooks, "_relay_home", lambda: place)
