"""Tests for relay_server/projects.py. See planning/plan/tests/test_projects.md.

The database tests run with: pytest --db
"""

import asyncio
import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute
from test_database import World

from relay_core.hashing import hash_bytes
from relay_core.schemas import JoinRequest, ProjectCreate
from relay_server import projects
from relay_server.auth import hash_token, member_for_token, project_member
from relay_server.projects import CODE_LETTERS, CodeGuard, _free_name, clean

real_db = pytest.mark.real_db


class FakeClock:
    now = 1000.0

    def __call__(self):
        return self.now


# --- No database needed ---

@pytest.mark.parametrize("taken, expected", [
    ([], "Alex"),
    (["Alex"], "Alex(2)"),
    (["alex"], "Alex(2)"),
    (["Alex", "Alex(2)"], "Alex(3)"),
    (["Alex", "Alex(3)"], "Alex(2)"),
    (["Alex(2)"], "Alex"),
])
def test_names_that_are_taken_get_a_number(taken, expected):
    assert _free_name("Alex", {n.casefold() for n in taken}) == expected


def test_a_numbered_name_still_fits_the_limit():
    name = "a" * 50
    found = _free_name(name, {name})
    assert len(found) == 50 and found.endswith("(2)")


@pytest.mark.parametrize("name", ["", "   ", "a\x00b", "a\nb"])
def test_unusable_names_are_refused(name):
    with pytest.raises(HTTPException) as e:
        clean(name)
    assert e.value.status_code == 422


def test_eight_wrong_codes_then_wait_a_minute():
    clock = FakeClock()
    guard = CodeGuard(clock)
    for _ in range(8):
        guard.start()
    with pytest.raises(HTTPException) as e:
        guard.start()
    assert e.value.status_code == 429 and e.value.headers["Retry-After"]
    clock.now += 60
    guard.start()


def test_old_wrong_codes_are_forgotten():
    clock = FakeClock()
    guard = CodeGuard(clock)
    for _ in range(20):  # one every 10 seconds never adds up to 8 in a minute
        guard.start()
        clock.now += 10


def test_every_route_about_a_project_checks_membership():
    routes = [r for r in projects.router.routes if isinstance(r, APIRoute) and "{project_id}" in r.path]
    assert len(routes) == 2
    for route in routes:
        assert project_member in [d.call for d in route.dependant.dependencies], route.path


# --- Real database ---

def new(name="My app", your_name="Alex"):
    return ProjectCreate(name=name, your_name=your_name)


async def join(db, code, your_name="Sam", guard=None):
    return await projects.join(db, JoinRequest(code=code, your_name=your_name), guard or CodeGuard())


async def names(db, project_id):
    return [m.name for m in (await projects.info(db, project_id)).members]


@real_db
async def test_creating_a_project(db):
    made = await projects.create(db, new(" My app ", " Alex "))
    assert len(made.code) == 6 and all(letter in CODE_LETTERS for letter in made.code) and made.version == 0
    member = await member_for_token(db, made.device_token)
    assert (member.name, member.project_id) == ("Alex", made.project_id)
    found = await projects.info(db, made.project_id)
    assert (found.name, found.code, found.version) == ("My app", made.code, 0)


@real_db
async def test_only_the_tokens_hash_is_stored(db):
    made = await projects.create(db, new())
    async with db.connection() as conn:
        stored = await conn.fetchval("""SELECT token_hash FROM devices d JOIN members m ON m.id = d.member_id
                                        WHERE m.project_id = $1""", made.project_id)
    assert stored == hash_token(made.device_token) != made.device_token


@real_db
async def test_joining_gives_a_different_token_to_the_same_project(db):
    made = await projects.create(db, new())
    joined = await join(db, f" {made.code.lower()} ")  # small letters and spaces are fine
    assert joined.project_id == made.project_id and joined.device_token != made.device_token
    assert (await member_for_token(db, joined.device_token)).name == "Sam"
    assert await names(db, made.project_id) == ["Alex", "Sam"]


@real_db
async def test_two_people_with_one_name_joining_at_once(db):
    made = await projects.create(db, new())
    await asyncio.gather(*(join(db, made.code, "Alex") for _ in range(3)))
    assert sorted(await names(db, made.project_id)) == ["Alex", "Alex(2)", "Alex(3)", "Alex(4)"]


@real_db
async def test_the_same_name_in_another_project_is_fine(db):
    await projects.create(db, new())
    other = await projects.create(db, new())
    assert await names(db, other.project_id) == ["Alex"]


@real_db
@pytest.mark.parametrize("code", ["ZZZZZZ", "00OO", "a\x00bcde", "'; DROP"])
async def test_a_wrong_code_is_refused_and_counted(db, code):
    guard = CodeGuard()
    with pytest.raises(HTTPException) as e:
        await join(db, code, guard=guard)
    assert e.value.status_code == 404 and len(guard._wrong) == 1


@real_db
async def test_too_many_wrong_codes_block_even_the_right_one(db):
    made = await projects.create(db, new())
    guard = CodeGuard()
    for _ in range(8):
        with pytest.raises(HTTPException):
            await join(db, "ZZZZZZ", guard=guard)
    with pytest.raises(HTTPException) as e:
        await join(db, made.code, guard=guard)
    assert e.value.status_code == 429 and await names(db, made.project_id) == ["Alex"]


@real_db
async def test_many_guesses_at_the_same_moment_cannot_slip_past(db):
    guard = CodeGuard()
    replies = await asyncio.gather(*(join(db, "ZZZZZZ", guard=guard) for _ in range(20)), return_exceptions=True)
    assert sorted(r.status_code for r in replies) == [404] * 8 + [429] * 12


@real_db
async def test_right_codes_are_never_counted(db):
    made = await projects.create(db, new())
    guard = CodeGuard()
    for _ in range(10):
        await join(db, made.code, guard=guard)
    assert len(guard._wrong) == 0


@real_db
async def test_a_code_that_is_taken_is_replaced(db, monkeypatch):
    first = await projects.create(db, new())
    letters = iter(first.code + "".join(CODE_LETTERS[b % 32] for b in uuid.uuid4().bytes[:6]))
    monkeypatch.setattr(projects.secrets, "choice", lambda _: next(letters))
    second = await projects.create(db, new())
    assert second.code != first.code and second.project_id != first.project_id


@real_db
async def test_the_file_list_is_the_newest_of_each_and_no_deleted_ones(db):
    w = await World(db).setup()
    await w.publish(w.alex, "a.py", b"old\n")
    await w.publish(w.alex, "a.py", b"newer\n", base=1)
    await w.publish(w.alex, "gone.py", b"x\n")
    await w.publish(w.alex, "gone.py", None, base=3)
    await w.publish(w.alex, "copy.py", b"newer\n")  # the same content in a second file
    await w.publish(w.alex, "empty.py", b"")
    found = await projects.files(db, w.id)
    assert found.version == 6
    assert [(f.path, f.hash, f.size) for f in found.files] == [
        ("a.py", hash_bytes(b"newer\n"), 6), ("copy.py", hash_bytes(b"newer\n"), 6), ("empty.py", hash_bytes(b""), 0)]


@real_db
async def test_a_new_project_has_no_files(db):
    made = await projects.create(db, new())
    found = await projects.files(db, made.project_id)
    assert found.version == 0 and found.files == []


# --- Over HTTP ---

@pytest.fixture
async def http(request):
    """`dev_mode` comes from the test's parameter; on unless it says otherwise."""
    app = FastAPI()
    app.state.settings = SimpleNamespace(dev_mode=getattr(request, "param", True))
    app.include_router(projects.router)
    app.dependency_overrides[projects.code_guard] = (lambda guard: lambda: guard)(CodeGuard())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        client.app = app
        yield client


@pytest.mark.parametrize("http", [False], indirect=True)
async def test_codes_are_off_outside_dev_mode(http):
    assert (await http.post("/projects", json={"name": "p", "your_name": "Alex"})).status_code == 403
    assert (await http.post("/join", json={"code": "ABCDEF", "your_name": "Alex"})).status_code == 403


@real_db
async def test_the_whole_path_over_http(http, db):
    http.app.state.db = db
    made = (await http.post("/projects", json={"name": "p", "your_name": "Alex"})).json()
    joined = (await http.post("/join", json={"code": made["code"], "your_name": "alex"})).json()
    url = f"/projects/{made['project_id']}"
    headers = {"Authorization": f"Bearer {joined['device_token']}"}
    assert [m["name"] for m in (await http.get(url, headers=headers)).json()["members"]] == ["Alex", "alex(2)"]
    assert (await http.get(f"{url}/files", headers=headers)).json() == {"version": 0, "files": []}


@real_db
async def test_strangers_and_other_projects_see_nothing(http, db):
    http.app.state.db = db
    made = (await http.post("/projects", json={"name": "p", "your_name": "Alex"})).json()
    other = (await http.post("/projects", json={"name": "q", "your_name": "Kim"})).json()
    for url in (f"/projects/{made['project_id']}", f"/projects/{made['project_id']}/files"):
        assert (await http.get(url)).status_code == 401
        kim = {"Authorization": f"Bearer {other['device_token']}"}
        assert (await http.get(url, headers=kim)).status_code == 403


async def test_a_server_problem_is_not_a_wrong_code():
    class Broken:
        def transaction(self):
            raise OSError("down")

    guard = CodeGuard()
    with pytest.raises(OSError):
        await join(Broken(), "ABCDEF", guard=guard)
    assert len(guard._wrong) == 0
