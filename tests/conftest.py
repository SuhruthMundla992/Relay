"""Shared pytest fixtures. See plan/tests/conftest.md."""

import asyncio
import os
import re
import secrets
from pathlib import Path

import asyncpg
import pytest
from dotenv import dotenv_values

from relay_server.db import Database

ROOT = Path(__file__).parent.parent
MIGRATION = ROOT / "relay_server" / "migrations" / "001_initial.sql"


def pytest_addoption(parser):
    parser.addoption("--db", action="store_true", help="also run the tests that use a real database")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--db"):
        return
    for item in items:
        if "real_db" in item.keywords:
            item.add_marker(pytest.mark.skip(reason="needs a real database: run pytest --db"))


def migration_for(schema: str) -> str:
    """001_initial.sql, aimed at a throwaway schema instead of `relay`."""
    _check_test_schema(schema)
    sql, changed = re.subn(r"\b(SCHEMA|search_path TO) relay\b", rf"\1 {schema}", MIGRATION.read_text(encoding="utf-8"))
    assert changed == 3, "001_initial.sql changed: make sure tests can't touch the real tables"
    return sql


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

    async def run(sql):
        conn = await asyncpg.connect(db_url)
        try:
            await conn.execute(sql)
        finally:
            await conn.close()

    try:
        asyncio.run(run(migration_for(schema)))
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
