"""File contents (blobs), stored by content hash, separately per project. See plan/relay_server/storage.md.

For the MVP the bytes live in a Postgres table, so a blob is written in the same
transaction as the change that points at it. Both functions take the caller's
connection for that reason: pass the transaction's `tx`, and the blob commits or
rolls back together with everything else.

Every lookup includes the project id, so one project can never read another's
files, even if it knows the hash.
"""

from uuid import UUID

import asyncpg

from relay_core.hashing import hash_bytes


async def put(conn: asyncpg.Connection, project_id: UUID, content: bytes) -> str:
    """Store the bytes for this project and return their hash.

    If the project already has this content (an old version restored, two files
    with the same text), nothing is written: the existing blob is reused.
    """
    content_hash = hash_bytes(content)
    await conn.execute(
        """INSERT INTO blobs (project_id, hash, content, size) VALUES ($1, $2, $3, $4)
           ON CONFLICT (project_id, hash) DO NOTHING""",
        project_id, content_hash, content, len(content))
    return content_hash


async def get(conn: asyncpg.Connection, project_id: UUID, content_hash: str) -> bytes | None:
    """The bytes for a hash in this project, or None if this project has no such blob."""
    return await conn.fetchval(
        "SELECT content FROM blobs WHERE project_id = $1 AND hash = $2",
        project_id, content_hash)
