"""Tests for relay_server/people.py: who is in a project, and the owner's controls.
See planning/plan/tests/test_people.md.

A real server (Google sign-in on, dev mode off, acting as relay_app); Supabase is never called.
The database tests run with: pytest --db
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from relay_server import hub
from relay_server import main as server_main
from relay_server.accounts import Identity
from relay_server.config import Settings

real_db = pytest.mark.real_db


@pytest.fixture
def client(db_url, db_schema):
    settings = Settings(_env_file=None, DATABASE_URL=db_url, RELAY_DEV_MODE=False,
                        SUPABASE_URL="https://abc.supabase.co", SUPABASE_ANON_KEY="public-anon-key")
    app = server_main.create_app(settings, schema=db_schema)
    fresh = uuid.uuid4().hex
    people = {f"{who}-token": Identity(f"auth-{who}-{fresh}", f"{who}@example.com", who.title())
              for who in ("ana", "ben")}

    async def check(token):
        return people.get(token)

    app.state.check_sign_in = check
    with TestClient(app) as c:
        yield c


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def sign_in(c, who):
    reply = c.post("/sign-in", json={"access_token": f"{who}-token"})
    assert reply.status_code == 200, reply.text
    return bearer(reply.json()["account_token"])


def let_in(c, owner, account, code, name):
    """`account` asks to join with `code`, the owner says yes, and the asker's laptop gets its key."""
    asked = c.post("/account/join", json={"code": code, "your_name": name}, headers=account).json()
    assert asked["status"] == "waiting", asked
    assert c.post(f"/account/requests/{asked['request_id']}", json={"approve": True}, headers=owner).json() == \
        {"status": "approved"}
    joined = c.get(f"/account/join/{asked['request_id']}", headers=account).json()
    assert joined["status"] == "joined"
    return bearer(joined["joined"]["device_token"]), asked["request_id"]


def team(c):
    """Ana owns a project; Ben is in it. Returns (project id, code, Ana's account, Ana's laptop, Ben's account,
    Ben's laptop, Ben's join request)."""
    ana, ben = sign_in(c, "ana"), sign_in(c, "ben")
    made = c.post("/account/projects", json={"name": "demo", "your_name": "Ana"}, headers=ana).json()
    ben_laptop, request_id = let_in(c, ana, ben, made["code"], "Ben")
    return made["project_id"], made["code"], ana, bearer(made["device_token"]), ben, ben_laptop, request_id


@real_db
def test_everyone_sees_who_is_in_it_but_only_the_owner_sees_emails_and_all_laptops(client):
    c = client
    project, _, _, ana_laptop, _, ben_laptop, _ = team(c)
    as_ana = c.get(f"/projects/{project}/people", headers=ana_laptop).json()
    assert as_ana["you_own_it"] is True
    ana_row, ben_row = as_ana["people"]
    assert (ana_row["name"], ana_row["owner"], ana_row["you"], ana_row["email"]) == ("Ana", True, True, "ana@example.com")
    assert (ben_row["name"], ben_row["owner"], ben_row["you"], ben_row["email"]) == ("Ben", False, False, "ben@example.com")
    assert [l["this_one"] for l in ana_row["laptops"]] == [True] and len(ben_row["laptops"]) == 1

    as_ben = c.get(f"/projects/{project}/people", headers=ben_laptop).json()
    assert as_ben["you_own_it"] is False
    assert [p["email"] for p in as_ben["people"]] == [None, None]  # emails are the owner's business
    assert as_ben["people"][0]["laptops"] == [] and as_ben["people"][1]["laptops"][0]["this_one"] is True


@real_db
def test_only_the_owner_removes_people_or_deletes_the_project(client):
    c = client
    project, code, _, ana_laptop, _, ben_laptop, _ = team(c)
    ana_id = c.get(f"/projects/{project}/people", headers=ana_laptop).json()["people"][0]["member_id"]
    assert c.delete(f"/projects/{project}/people/{ana_id}", headers=ben_laptop).status_code == 403
    assert c.post(f"/projects/{project}/delete", json={"code": code}, headers=ben_laptop).status_code == 403
    ana_laptop_id = c.get(f"/projects/{project}/people", headers=ana_laptop).json()["people"][0]["laptops"][0]["id"]
    assert c.delete(f"/projects/{project}/laptops/{ana_laptop_id}", headers=ben_laptop).status_code == 404
    # The owner can't remove herself or leave: she deletes the project instead.
    assert c.delete(f"/projects/{project}/people/{ana_id}", headers=ana_laptop).status_code == 409
    assert c.post(f"/projects/{project}/leave", headers=ana_laptop).status_code == 409
    assert c.get(f"/projects/{project}", headers=ana_laptop).status_code == 200  # nothing changed


@real_db
def test_a_removed_member_is_cut_off_at_once_and_has_to_ask_again(client):
    c = client
    project, code, ana, ana_laptop, ben, ben_laptop, old_request = team(c)
    session = c.post(f"/projects/{project}/sessions", json={"agent": "Claude Code"}, headers=ben_laptop)
    assert session.status_code == 201, session.text
    ben_id = c.get(f"/projects/{project}/people", headers=ana_laptop).json()["people"][1]["member_id"]
    before = c.get(f"/projects/{project}/board", headers=ana_laptop).json()["sessions"]
    assert [s["name"] for s in before] == ["Ben"]

    # Ben is connected for live updates when Ana removes him: the connection closes with "key unknown".
    with c.websocket_connect(f"/ws/projects/{project}", headers=ben_laptop) as live:
        removed = c.delete(f"/projects/{project}/people/{ben_id}", headers=ana_laptop)
        assert removed.status_code == 200 and "Ben was removed" in removed.json()["message"]
        assert "member_id" not in removed.json()
        with pytest.raises(WebSocketDisconnect) as closed:
            live.receive_text()
        assert closed.value.code == hub.UNKNOWN_TOKEN

    assert c.get(f"/projects/{project}", headers=ben_laptop).status_code == 401  # his key is gone
    names = [p["name"] for p in c.get(f"/projects/{project}/people", headers=ana_laptop).json()["people"]]
    assert names == ["Ana"]
    assert c.get(f"/projects/{project}", headers=ana_laptop).json()["members"] == [{"name": "Ana", "agent": None}]
    assert c.get(f"/projects/{project}/board", headers=ana_laptop).json()["sessions"] == []  # his agent's ended
    assert c.delete(f"/projects/{project}/people/{ben_id}", headers=ana_laptop).status_code == 404  # already out

    # His old "yes" doesn't bring him back, and his account no longer lists the project.
    assert c.get(f"/account/join/{old_request}", headers=ben).json()["status"] == "declined"
    assert c.get("/me", headers=ben).json()["projects"] == []
    # Asking again waits for the owner, like anyone new; let back in, he's the same member.
    back, _ = let_in(c, ana, ben, code, "Ben")
    again = c.get(f"/projects/{project}/people", headers=back).json()["people"]
    assert [p["member_id"] for p in again if p["you"]] == [ben_id]


@real_db
def test_revoking_a_laptop_and_leaving(client):
    c = client
    project, code, ana, ana_laptop, ben, ben_laptop, _ = team(c)
    # Ben's second laptop: already a member, so it joins at once.
    second = c.post("/account/join", json={"code": code, "your_name": "Ben"}, headers=ben).json()
    assert second["status"] == "joined"
    ben_second = bearer(second["joined"]["device_token"])
    mine = c.get(f"/projects/{project}/people", headers=ben_laptop).json()["people"][1]["laptops"]
    assert len(mine) == 2 and [l["this_one"] for l in mine] == [True, False]

    # The live connection records the computer's name and when it connected; revoking it cuts it off.
    with c.websocket_connect(f"/ws/projects/{project}", headers={**ben_second, "X-Relay-Laptop": "BEN-DESKTOP"}) as live:
        mine = c.get(f"/projects/{project}/people", headers=ben_laptop).json()["people"][1]["laptops"]
        assert mine[1]["name"] == "BEN-DESKTOP" and mine[1]["last_seen"] is not None
        revoked = c.delete(f"/projects/{project}/laptops/{mine[1]['id']}", headers=ben_laptop)
        assert revoked.status_code == 200 and "BEN-DESKTOP" in revoked.json()["message"]
        with pytest.raises(WebSocketDisconnect) as closed:
            live.receive_text()
        assert closed.value.code == hub.UNKNOWN_TOKEN
    assert c.get(f"/projects/{project}", headers=ben_second).status_code == 401
    assert c.get(f"/projects/{project}", headers=ben_laptop).status_code == 200  # his other laptop is fine

    # Leaving: Ben's keys stop working and he's no longer listed.
    left = c.post(f"/projects/{project}/leave", headers=ben_laptop)
    assert left.status_code == 200 and "You left" in left.json()["message"]
    assert c.get(f"/projects/{project}", headers=ben_laptop).status_code == 401
    assert [p["name"] for p in c.get(f"/projects/{project}/people", headers=ana_laptop).json()["people"]] == ["Ana"]


@real_db
def test_deleting_a_project_needs_its_code_and_takes_everything_with_it(client):
    c = client
    project, code, ana, ana_laptop, _, ben_laptop, _ = team(c)
    with c.websocket_connect(f"/ws/projects/{project}", headers=ben_laptop) as live:
        wrong = c.post(f"/projects/{project}/delete", json={"code": "WRONG1"}, headers=ana_laptop)
        assert wrong.status_code == 422 and code in wrong.json()["detail"]
        done = c.post(f"/projects/{project}/delete", json={"code": code.lower()}, headers=ana_laptop)
        assert done.status_code == 200 and "demo was deleted" in done.json()["message"]
        with pytest.raises(WebSocketDisconnect) as closed:
            live.receive_text()
        assert closed.value.code == hub.UNKNOWN_TOKEN
    for laptop in (ana_laptop, ben_laptop):
        assert c.get(f"/projects/{project}", headers=laptop).status_code == 401
    assert c.get("/me", headers=ana).json()["projects"] == []
