"""Tests for relay_server/vault.py: files and prompts are sealed in the database. See planning/plan/tests/test_vault.md."""

import base64
import os
import uuid

import pytest
from pydantic import ValidationError
from test_database import World
from test_feed import send

from relay_core.hashing import hash_bytes
from relay_core.schemas import Accepted, Conflict
from relay_server import main, storage, vault
from relay_server.config import Settings
from relay_server.vault import CantOpen, CantStart, Vault

real_db = pytest.mark.real_db
SECRET = "the launch code is tulip-seven"


@pytest.fixture(autouse=True)
def put_the_vault_back():
    before = vault._current
    yield
    vault.use(before)


def new_key() -> bytes:
    return os.urandom(vault.KEY_BYTES)


# --- No database needed ---

def test_sealed_data_opens_only_with_its_key_in_its_place_and_unchanged():
    key = new_key()
    v = Vault(key)
    sealed = v.seal(b"x = 1\n", "blob:p:h")
    assert b"x = 1" not in sealed and v.seal(b"x = 1\n", "blob:p:h") != sealed  # never the same twice
    assert v.open(sealed, v.key_id, "blob:p:h") == b"x = 1\n"
    assert Vault(new_key(), old=(key,)).open(sealed, v.key_id, "blob:p:h") == b"x = 1\n"
    for broken in (lambda: v.open(sealed, v.key_id, "blob:other:h"),  # copied onto another row
                   lambda: v.open(sealed[:-1] + bytes([sealed[-1] ^ 1]), v.key_id, "blob:p:h"),
                   lambda: Vault(new_key()).open(sealed, v.key_id, "blob:p:h")):
        with pytest.raises(CantOpen):
            broken()


def test_without_a_key_data_is_kept_as_it_is_but_sealed_data_isnt_guessed_at():
    vault.use(None)
    assert vault.seal(b"x", "place") == (b"x", None) and vault.unseal(b"x", None, "place") == b"x"
    assert vault.seal_prompt("hi", 1, 2) == ("hi", None, None)
    with pytest.raises(CantOpen, match="RELAY_DATA_KEY"):
        vault.unseal(b"sealed", "0a1b2c3d", "place")


def test_a_bad_key_is_refused_without_showing_it():
    url = "postgresql://u:p@localhost/x"
    for bad in ("short", base64.urlsafe_b64encode(b"x" * 31).decode(), "not base64 at all!"):
        with pytest.raises(ValidationError) as e:
            Settings(_env_file=None, DATABASE_URL=url, RELAY_DATA_KEY=bad)
        assert bad not in str(e.value) and "make-key" in str(e.value)
    good = base64.urlsafe_b64encode(new_key()).decode()
    settings = Settings(_env_file=None, DATABASE_URL=url, RELAY_DATA_KEY=good)
    assert settings.vault is not None and good not in repr(settings)


def test_make_key_adds_one_key_and_never_replaces_it(tmp_path, monkeypatch):
    monkeypatch.delenv("RELAY_DATA_KEY")
    env = tmp_path / ".env"
    env.write_text("RELAY_DEV_MODE=true")  # no newline at the end
    said = vault.make_key(env)
    lines = env.read_text().splitlines()
    assert lines[0] == "RELAY_DEV_MODE=true" and lines[1].startswith("RELAY_DATA_KEY=")
    key = lines[1].split("=", 1)[1]
    assert len(vault.read_key(key)) == 32 and key not in said and "password manager" in said
    assert "already" in vault.make_key(env) and env.read_text().splitlines() == lines


# --- With a database ---

@pytest.fixture
async def w(db):
    return await World(db).setup()


async def everything_stored(w) -> str:
    """Every value in every table, as someone holding a copy of the database would see it."""
    found = []
    async with w.db.connection() as conn:
        tables = [r[0] for r in await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")]
        for table in tables:
            for row in await conn.fetch(f'SELECT * FROM "{table}"'):
                if row.get("project_id", w.id) != w.id:
                    continue  # another test's project
                for value in row.values():
                    found.append(value.decode("latin-1") if isinstance(value, bytes) else str(value))
    text = "\n".join(found)
    # Also what's inside base64, which would only look unreadable.
    for word in text.replace('"', " ").split():
        if len(word) > 40:
            try:
                text += "\n" + base64.b64decode(word, validate=True).decode("latin-1")
            except ValueError:
                pass
    return text


@real_db
async def test_a_copy_of_the_database_shows_no_file_or_prompt(w):
    base = "one\ntwo\nthree\nfour\nfive\n"
    await w.publish(w.alex, "a.py", base.encode())
    await w.publish(w.alex, "a.py", base.replace("one", SECRET).encode(), base=1)
    merged = await w.publish(w.sam, "a.py", base.replace("five", f"{SECRET} too").encode(), base=1)
    assert isinstance(merged, Accepted) and SECRET in merged.merged_content.decode()
    clash = await w.publish(w.sam, "a.py", base.replace("one", f"no, {SECRET}").encode(), base=1)
    assert isinstance(clash, Conflict) and any(SECRET in r.mine for r in clash.regions)
    await send(w, w.alex, text=f"remember that {SECRET}")

    stored = await everything_stored(w)
    assert "a.py" in stored  # file names aren't sealed: this really reads the tables
    assert SECRET not in stored and "three" not in stored


@real_db
async def test_what_was_sealed_reads_back_and_a_retry_gets_the_same_answer(w):
    base = b"one\ntwo\nthree\n"
    await w.publish(w.alex, "a.py", base)
    await w.publish(w.alex, "a.py", b"ONE\ntwo\nthree\n", base=1)
    ask = uuid.uuid4()
    first = await w.publish(w.sam, "a.py", b"one\ntwo\nTHREE\n", base=1, request_id=ask)
    assert first.merged_content == await w.live("a.py") == b"ONE\ntwo\nTHREE\n"
    assert await w.publish(w.sam, "a.py", b"one\ntwo\nTHREE\n", base=1, request_id=ask) == first
    assert await w.val("SELECT size FROM blobs WHERE project_id = $1 AND size = 14 LIMIT 1", w.id) == 14  # real size


@real_db
async def test_old_unsealed_data_and_an_old_key_are_resealed_as_the_server_starts(w, monkeypatch):
    monkeypatch.setattr(vault, "BATCH", 2)  # more rows than one batch
    vault.use(None)
    contents = [f"{SECRET} {n}\n".encode() for n in range(5)]
    for n, content in enumerate(contents):
        await w.publish(w.alex, f"f{n}.py", content)
    _, said = await send(w, w.alex, text=SECRET)
    assert SECRET in await everything_stored(w)

    first, second = new_key(), new_key()
    test_key = vault.read_key(os.environ["RELAY_DATA_KEY"])  # other tests' rows share these tables
    for v in (Vault(first, old=(test_key,)), Vault(second, old=(first, test_key)), Vault(test_key, old=(second,))):
        vault.use(v)
        await vault.prepare(w.db)
        assert SECRET not in await everything_stored(w)
        assert await w.val("SELECT count(*) FROM blobs WHERE key_id IS DISTINCT FROM $1", v.key_id) == 0
        assert [await w.live(f"f{n}.py") for n in range(5)] == contents
        row = await w.row("SELECT * FROM prompts WHERE id = $1", said.prompt_id)
        assert vault.prompt_text(row) == SECRET


@real_db
async def test_the_server_wont_start_without_the_right_key(w, db_url, db_schema, monkeypatch):
    await w.publish(w.alex, "a.py", b"sealed\n")

    async def start(dev=True, **env):
        monkeypatch.delenv("RELAY_DATA_KEY", raising=False)
        app = main.create_app(Settings(_env_file=None, DATABASE_URL=db_url, RELAY_DEV_MODE=dev, **env), schema=db_schema)
        async with app.router.lifespan_context(app):
            return True
    good = os.environ["RELAY_DATA_KEY"]
    for env in ({}, {"RELAY_DATA_KEY": base64.urlsafe_b64encode(new_key()).decode()}):
        with pytest.raises(CantStart, match="RELAY_OLD_DATA_KEYS"):
            await start(**env)
    assert await start(RELAY_DATA_KEY=good)
    with pytest.raises(CantStart, match="relay-server make-key"):  # a real server never saves unprotected
        await start(dev=False, RELAY_DB_ROLE="relay_app")


@real_db
async def test_a_value_moved_to_another_file_wont_open(w):
    await w.publish(w.alex, "a.py", b"mine\n")
    await w.publish(w.alex, "b.py", b"other\n")
    hashes = [hash_bytes(b"mine\n"), hash_bytes(b"other\n")]
    await w.val("""UPDATE blobs b SET content = o.content FROM blobs o WHERE b.project_id = $1 AND o.project_id = $1
                   AND b.hash = $2 AND o.hash = $3 RETURNING 1""", w.id, *hashes)
    async with w.db.connection() as conn:
        with pytest.raises(CantOpen):
            await storage.get(conn, w.id, hashes[0])
