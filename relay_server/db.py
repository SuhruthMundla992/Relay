"""Postgres connection pool and transactions. See planning/plan/relay_server/db.md.

The only file that knows how to reach the database. Everything else asks it for
a connection (`connection()`) or an all-or-nothing block (`transaction()`).
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg

# Supabase's free tier allows only a few dozen connections, so keep the pool small.
MIN_SIZE = 1
MAX_SIZE = 5
# A query that takes longer than this is stuck; fail it rather than hang the request.
QUERY_TIMEOUT = 10.0


class Database:
    """A pool of open connections, shared by every request.

    Usage:
        db = Database(url)
        await db.connect()                      # once, when the server starts
        async with db.connection() as conn:     # a read
            row = await conn.fetchrow("SELECT ... WHERE id = $1", project_id)
        async with db.transaction() as tx:      # several writes, all or nothing
            await tx.execute(...)
        await db.close()                        # once, when the server stops
    """

    def __init__(self, url: str, *, schema: str | None = None, role: str | None = None) -> None:
        self.url = url
        # If set, unqualified table names (`projects`) resolve to this schema.
        # Tests use it to get a fresh, throwaway schema per run.
        self.schema = schema
        # If set, every connection acts as this login (SET ROLE): tests run the server as relay_app.
        self.role = role
        self._pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        """Open the pool: TCP connect, TLS, and login happen here, a few times, once."""
        if self._pool is not None:
            return
        self._pool = await asyncpg.create_pool(
            self.url,
            min_size=MIN_SIZE,
            max_size=MAX_SIZE,
            command_timeout=QUERY_TIMEOUT,
            setup=self._setup_connection,
        )

    async def admin_powers(self) -> list[str]:
        """What the login can do that the server never needs: empty for relay_app (migration 012).

        The admin login (postgres) can skip row-level security, make logins and read every
        schema, so a server broken into while logged in as it would hand over the whole database.
        """
        async with self.connection() as conn:
            row = await conn.fetchrow(
                """SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication
                   FROM pg_roles WHERE rolname = current_user""")
        names = {"rolsuper": "superuser", "rolbypassrls": "skips row-level security",
                 "rolcreaterole": "makes logins", "rolcreatedb": "makes databases",
                 "rolreplication": "copies the whole database"}
        return [text for key, text in names.items() if row[key]]

    async def close(self) -> None:
        """Close every pooled connection cleanly."""
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[asyncpg.Connection]:
        """Borrow one connection; it goes back to the pool when the block ends, even on error."""
        async with self._require_pool().acquire() as conn:
            yield conn

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[asyncpg.Connection]:
        """Borrow a connection and wrap the block in BEGIN ... COMMIT.

        If the block raises, ROLLBACK instead and re-raise, so none of its writes
        happen. Row locks taken inside (SELECT ... FOR UPDATE) last until then.
        """
        async with self._require_pool().acquire() as conn:
            async with conn.transaction():
                yield conn

    async def _setup_connection(self, conn: asyncpg.Connection) -> None:
        """Runs every time a connection is borrowed, because returning one resets its settings."""
        if self.role is not None:
            await conn.execute("SELECT set_config('role', $1, false)", self.role)  # the same as SET ROLE
        if self.schema is not None:
            # A $1 placeholder, never string formatting, even for a schema name.
            await conn.execute("SELECT set_config('search_path', $1, false)", self.schema)

    def _require_pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("Database.connect() hasn't been called")
        return self._pool
