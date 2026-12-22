"""Encrypts people's files and prompts before they reach the database. See planning/plan/relay_server/vault.md.

The key lives in the server's settings (RELAY_DATA_KEY), never in the database: a leaked database
or backup shows scrambled bytes. The server itself can still read everything, because it merges
files and writes briefings.

What's sealed: file contents (blobs), prompts' text, and saved publish replies (they can hold a
whole merged file). What isn't: file names, who did what and when, and the notes agents write.

AES-256-GCM: it hides the data and notices any change to it. Each value is sealed together with
where it belongs ("blob:<project>:<hash>"), so a value copied onto another row won't open.

Changing the key: put the new one in RELAY_DATA_KEY and the old one in RELAY_OLD_DATA_KEYS. The
server re-seals everything with the new key as it starts; then the old one can go.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
from pathlib import Path

import asyncpg
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

log = logging.getLogger(__name__)

KEY_BYTES = 32
NONCE_BYTES = 12  # random for every value; what AES-GCM expects
BATCH = 20  # rows re-sealed per transaction: a file can be several MB


class CantOpen(RuntimeError):
    """Stored data was sealed with a key this server doesn't have, or was changed since."""


class CantStart(RuntimeError):
    """The key is missing or isn't the one the stored data was sealed with. The message says what to do."""


class Vault:
    def __init__(self, key: bytes, old: tuple[bytes, ...] = ()):
        self.key_id = key_id(key)
        self._keys = {key_id(k): AESGCM(k) for k in (key, *old)}

    def seal(self, data: bytes, place: str) -> bytes:
        nonce = os.urandom(NONCE_BYTES)
        return nonce + self._keys[self.key_id].encrypt(nonce, data, place.encode())

    def open(self, sealed: bytes, key: str, place: str) -> bytes:
        if key not in self._keys:
            raise CantOpen(f"Stored data needs another key ({key}).")
        try:
            return self._keys[key].decrypt(sealed[:NONCE_BYTES], sealed[NONCE_BYTES:], place.encode())
        except InvalidTag:
            raise CantOpen("Stored data was changed, or isn't where it was saved.") from None

    @property
    def known(self) -> list[str]:
        return list(self._keys)


def key_id(key: bytes) -> str:
    """A key's short name, saved next to what it sealed. It says nothing useful about the key."""
    return hashlib.sha256(b"relay key name:" + key).hexdigest()[:8]


def read_key(text: str) -> bytes:
    """RELAY_DATA_KEY as bytes. Raises ValueError without showing the text."""
    try:
        key = base64.urlsafe_b64decode(text.strip().encode())
    except (binascii.Error, ValueError):
        key = b""
    if len(key) != KEY_BYTES:
        raise ValueError("a data key must be one made by `relay-server make-key`")
    return key


# This server process's vault. None: testing without a key, so data is saved as it is.
_current: Vault | None = None


def use(vault: Vault | None) -> None:
    global _current
    _current = vault


# --- Sealing and opening, with or without a vault ---

def seal(data: bytes, place: str) -> tuple[bytes, str | None]:
    """(what to store, the key's name or None if it's stored as it is)."""
    return (data, None) if _current is None else (_current.seal(data, place), _current.key_id)


def unseal(stored: bytes, key: str | None, place: str) -> bytes:
    if key is None:
        return stored
    if _current is None:
        raise CantOpen("Stored data is sealed, but this server has no RELAY_DATA_KEY.")
    return _current.open(stored, key, place)


def blob_place(project_id, content_hash: str) -> str:
    return f"blob:{project_id}:{content_hash}"


def seal_prompt(text: str | None, project_id, client_id) -> tuple[str | None, bytes | None, str | None]:
    """The prompt's `text`, `sealed_text` and `key_id` columns."""
    if text is None or _current is None:
        return text, None, None
    sealed, key = seal(text.encode("utf-8"), f"prompt:{project_id}:{client_id}")
    return None, sealed, key


def prompt_text(row) -> str | None:
    """A prompt row's text (needs text, sealed_text, key_id, project_id, client_id). None: not shared."""
    if row["sealed_text"] is None:
        return row["text"]
    return unseal(row["sealed_text"], row["key_id"], f"prompt:{row['project_id']}:{row['client_id']}").decode("utf-8")


def seal_reply(reply: str, project_id, request_id) -> str:
    """A publish reply's JSON, as the JSON to store."""
    sealed, key = seal(reply.encode("utf-8"), f"reply:{project_id}:{request_id}")
    return reply if key is None else json.dumps({"key": key, "sealed": base64.b64encode(sealed).decode()})


def open_reply(stored: str, project_id, request_id) -> str:
    data = json.loads(stored)
    if "sealed" not in data:
        return stored
    return unseal(base64.b64decode(data["sealed"]), data["key"], f"reply:{project_id}:{request_id}").decode("utf-8")


# --- As the server starts ---

async def prepare(db) -> None:
    """Refuse to start with a missing or wrong key; then seal whatever isn't sealed with the current
    key yet (saved before there was one, or with an old key). Safe to stop halfway and run again."""
    known = _current.known if _current else []
    try:
        async with db.connection() as conn:
            foreign = await conn.fetchval(
                """SELECT EXISTS (SELECT 1 FROM blobs WHERE key_id <> ALL($1::text[]))
                       OR EXISTS (SELECT 1 FROM prompts WHERE key_id <> ALL($1::text[]))
                       OR EXISTS (SELECT 1 FROM publish_replies WHERE reply->>'key' <> ALL($1::text[]))""", known)
    except asyncpg.UndefinedColumnError:
        raise CantStart("The database needs migration 014 first (relay_server/migrations/014_sealed_data.sql).") from None
    if foreign:
        raise CantStart("Some stored files or prompts were sealed with a key this server doesn't have. Set "
                        "RELAY_DATA_KEY to the key used before. If you changed it, put the old one in "
                        "RELAY_OLD_DATA_KEYS. Without the old key, that data can't be read.")
    if _current is None:
        return
    done = await _all(db, _reseal_blobs) + await _all(db, _reseal_prompts) + await _all(db, _reseal_replies)
    if done:
        log.info("Sealed %s stored files, prompts and replies with the current data key", done)


async def _all(db, some) -> int:
    done = 0
    while True:
        async with db.transaction() as tx:
            count = await some(tx)
        done += count
        if count < BATCH:
            return done


async def _reseal_blobs(tx) -> int:
    rows = await tx.fetch("SELECT project_id, hash, content, key_id FROM blobs WHERE key_id IS DISTINCT FROM $1 "
                          "LIMIT $2 FOR UPDATE SKIP LOCKED", _current.key_id, BATCH)
    for r in rows:
        place = blob_place(r["project_id"], r["hash"])
        sealed, key = seal(unseal(r["content"], r["key_id"], place), place)
        await tx.execute("UPDATE blobs SET content = $3, key_id = $4 WHERE project_id = $1 AND hash = $2",
                         r["project_id"], r["hash"], sealed, key)
    return len(rows)


async def _reseal_prompts(tx) -> int:
    rows = await tx.fetch("SELECT id, project_id, client_id, text, sealed_text, key_id FROM prompts "
                          "WHERE text IS NOT NULL OR key_id <> $1 LIMIT $2 FOR UPDATE SKIP LOCKED", _current.key_id, BATCH)
    for r in rows:
        text, sealed, key = seal_prompt(prompt_text(r), r["project_id"], r["client_id"])
        await tx.execute("UPDATE prompts SET text = $2, sealed_text = $3, key_id = $4 WHERE id = $1",
                         r["id"], text, sealed, key)
    return len(rows)


async def _reseal_replies(tx) -> int:
    rows = await tx.fetch("SELECT project_id, request_id, reply::text AS reply FROM publish_replies "
                          "WHERE reply->>'key' IS DISTINCT FROM $1 LIMIT $2 FOR UPDATE SKIP LOCKED",
                          _current.key_id, BATCH)
    for r in rows:
        where = r["project_id"], r["request_id"]
        await tx.execute("UPDATE publish_replies SET reply = $3::jsonb WHERE project_id = $1 AND request_id = $2",
                         *where, seal_reply(open_reply(r["reply"], *where), *where))
    return len(rows)


# --- `relay-server make-key` ---

def make_key(env_file: Path) -> str:
    """Add a new RELAY_DATA_KEY to .env, unless there is one. What to tell the person; never the key itself."""
    text = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
    if any(line.split("=", 1)[0].strip().removeprefix("export ").strip() == "RELAY_DATA_KEY"
           for line in text.splitlines()) or os.environ.get("RELAY_DATA_KEY"):
        return ("There's already a RELAY_DATA_KEY, so nothing was changed. Replacing it would make everything "
                "sealed with it unreadable.")
    key = base64.urlsafe_b64encode(os.urandom(KEY_BYTES)).decode()
    with open(env_file, "a", encoding="utf-8") as f:
        f.write(("" if not text or text.endswith("\n") else "\n") + f"RELAY_DATA_KEY={key}\n")
    return (f"Made a data key and saved it in {env_file} as RELAY_DATA_KEY.\n"
            "Copy that line to your password manager now. If the key is lost, the files and prompts sealed with "
            "it can't be read by anyone. Never put it in the database, in git or in a chat.")
