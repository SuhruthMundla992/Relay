"""Tests for relay_server/accounts.py: Google sign-in and asking to join. See planning/plan/tests/test_accounts.md.

Supabase is never called: each test swaps in its own check_sign_in. The database tests run with: pytest --db
"""

import uuid

import httpx
import pytest

from relay_server import main
from relay_server.accounts import Identity, identity_from
from relay_server.config import Settings

real_db = pytest.mark.real_db
GOOD = "postgresql://user:pw@db.example:5432/postgres?sslmode=require"

# Pretend Supabase: each access token below is "signed in" as one person.
PEOPLE = {
    "ana-token": Identity("auth-ana", "ana@example.com", "Ana"),
    "ben-token": Identity("auth-ben", "ben@example.com", "Ben"),
    "cy-token": Identity("auth-cy", "cy@example.com", "Cy"),
}


def settings(google=True, dev_mode=False, url=GOOD):
    extra = {"SUPABASE_URL": "https://abc.supabase.co", "SUPABASE_ANON_KEY": "public-anon-key"} if google else {}
    return Settings(_env_file=None, DATABASE_URL=url, RELAY_DEV_MODE=dev_mode, **extra)


# --- No database needed ---

def test_sign_in_is_off_until_supabase_is_set_up():
    assert settings(google=False).google_sign_in is False
    assert settings().google_sign_in is True
    assert Settings(_env_file=None, DATABASE_URL=GOOD, SUPABASE_URL=" ", SUPABASE_ANON_KEY="k").google_sign_in is False


def test_supabase_must_be_https():
    with pytest.raises(ValueError, match="https"):
        Settings(_env_file=None, DATABASE_URL=GOOD, SUPABASE_URL="http://abc.supabase.co", SUPABASE_ANON_KEY="k")


def test_only_google_accounts_with_an_email_count():
    google = {"id": "u1", "email": "a@b.c", "app_metadata": {"provider": "google", "providers": ["google"]},
              "user_metadata": {"full_name": "Ana Lee"}}
    assert identity_from(google) == Identity("u1", "a@b.c", "Ana Lee")
    assert identity_from({**google, "user_metadata": {}}).name == "a"
    assert identity_from({**google, "app_metadata": {"provider": "email", "providers": ["email"]}}) is None
    assert identity_from({**google, "email": ""}) is None


async def test_the_setup_says_whether_google_is_on():
    for google in (True, False):
        app = main.create_app(settings(google=google))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as http:
            setup = (await http.get("/sign-in")).json()
        assert setup["google"] is google
        assert (setup["supabase_url"] == "https://abc.supabase.co") is google


async def test_signing_in_without_google_set_up_is_refused():
    app = main.create_app(settings(google=False))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as http:
        reply = await http.post("/sign-in", json={"access_token": "ana-token"})
    assert reply.status_code == 404


async def test_supabase_answers_are_checked(monkeypatch):
    """A real Supabase call, against a pretend Supabase."""
    from relay_server import accounts

    def answer(request):
        assert request.headers["apikey"] == "public-anon-key"
        if request.headers["Authorization"] == "Bearer good":
            return httpx.Response(200, json={"id": "u1", "email": "a@b.c", "app_metadata": {"providers": ["google"]}})
        if request.headers["Authorization"] == "Bearer broken":
            return httpx.Response(500)
        return httpx.Response(401, json={"msg": "bad jwt"})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(accounts.httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(answer), **kw))
    assert (await accounts.supabase_user(settings(), "good")).auth_id == "u1"
    assert await accounts.supabase_user(settings(), "made-up") is None
    with pytest.raises(Exception) as e:
        await accounts.supabase_user(settings(), "broken")
    assert e.value.status_code == 503


# --- With a database ---

@pytest.fixture
async def http(db):
    app = main.create_app(settings())
    app.state.db = db  # the test's database, already connected
    # A fresh set of people for each test (the database is shared by the whole run).
    fresh = uuid.uuid4().hex

    async def check(access_token):
        who = PEOPLE.get(access_token)
        return who and Identity(f"{who.auth_id}-{fresh}", who.email, who.name)

    app.state.check_sign_in = check
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        yield client


async def sign_in(http, who):
    reply = await http.post("/sign-in", json={"access_token": f"{who}-token"})
    assert reply.status_code == 200, reply.text
    return {"Authorization": f"Bearer {reply.json()['account_token']}"}


@real_db
async def test_sign_in_me_and_sign_out(http):
    assert (await http.post("/sign-in", json={"access_token": "made-up"})).status_code == 401
    ana = await sign_in(http, "ana")
    me = (await http.get("/me", headers=ana)).json()
    assert me["account"] == {"email": "ana@example.com", "name": "Ana"} and me["projects"] == []
    assert (await http.get("/me")).status_code == 401
    assert (await http.post("/sign-out", headers=ana)).status_code == 200
    assert (await http.get("/me", headers=ana)).status_code == 401
    again = await sign_in(http, "ana")  # the same account, a fresh token
    assert (await http.get("/me", headers=again)).json()["account"]["email"] == "ana@example.com"


@real_db
async def test_a_code_only_asks_and_the_owner_decides(http):
    ana, ben, cy = await sign_in(http, "ana"), await sign_in(http, "ben"), await sign_in(http, "cy")
    made = (await http.post("/account/projects", json={"name": "demo", "your_name": "Ana"}, headers=ana)).json()
    code, project_id = made["code"], made["project_id"]
    assert (await http.get("/me", headers=ana)).json()["projects"][0]["owner"] is True

    asked = (await http.post("/account/join", json={"code": code.lower(), "your_name": "Ben"}, headers=ben)).json()
    assert asked["status"] == "waiting" and asked["joined"] is None
    again = (await http.post("/account/join", json={"code": code, "your_name": "Ben"}, headers=ben)).json()
    assert again["request_id"] == asked["request_id"]  # asking twice is the same request

    # Nothing in the project is readable yet: Ben has no device token at all.
    waiting = (await http.get(f"/account/join/{asked['request_id']}", headers=ben)).json()
    assert waiting["status"] == "waiting" and waiting["joined"] is None

    # Ana sees who's asking; Ben and Cy can't decide it.
    asking = (await http.get("/me", headers=ana)).json()["asking"]
    assert [(a["name"], a["email"], a["project_name"]) for a in asking] == [("Ben", "ben@example.com", "demo")]
    for not_owner in (ben, cy):
        reply = await http.post(f"/account/requests/{asked['request_id']}", json={"approve": True}, headers=not_owner)
        assert reply.status_code == 403
    # Cy can't see Ben's request either.
    assert (await http.get(f"/account/join/{asked['request_id']}", headers=cy)).status_code == 404

    decided = await http.post(f"/account/requests/{asked['request_id']}", json={"approve": True}, headers=ana)
    assert decided.json() == {"status": "approved"}
    assert (await http.get("/me", headers=ana)).json()["asking"] == []

    joined = (await http.get(f"/account/join/{asked['request_id']}", headers=ben)).json()
    assert joined["status"] == "joined" and joined["joined"]["project_id"] == project_id
    device = {"Authorization": f"Bearer {joined['joined']['device_token']}"}
    info = (await http.get(f"/projects/{project_id}", headers=device)).json()
    assert [m["name"] for m in info["members"]] == ["Ana", "Ben"]

    # A second laptop with the same account is the same member, straight away.
    second = (await http.post("/account/join", json={"code": code, "your_name": "Ben"}, headers=ben)).json()
    assert second["status"] == "joined"
    info = (await http.get(f"/projects/{project_id}", headers=device)).json()
    assert [m["name"] for m in info["members"]] == ["Ana", "Ben"]
    assert [p["owner"] for p in (await http.get("/me", headers=ben)).json()["projects"]] == [False]

    # Account tokens aren't project tokens, and the other way round.
    assert (await http.get(f"/projects/{project_id}", headers=ben)).status_code == 401
    assert (await http.get("/me", headers=device)).status_code == 401


@real_db
async def test_declined_people_stay_out_and_can_ask_again(http):
    ana, ben = await sign_in(http, "ana"), await sign_in(http, "ben")
    code = (await http.post("/account/projects", json={"name": "x", "your_name": "Ana"}, headers=ana)).json()["code"]
    asked = (await http.post("/account/join", json={"code": code, "your_name": "Ben"}, headers=ben)).json()
    assert (await http.post(f"/account/requests/{asked['request_id']}", json={"approve": False},
                            headers=ana)).json() == {"status": "declined"}
    # Deciding again doesn't change the first answer.
    assert (await http.post(f"/account/requests/{asked['request_id']}", json={"approve": True},
                            headers=ana)).json() == {"status": "declined"}
    assert (await http.get(f"/account/join/{asked['request_id']}", headers=ben)).json()["status"] == "declined"
    new = (await http.post("/account/join", json={"code": code, "your_name": "Ben"}, headers=ben)).json()
    assert new["status"] == "waiting" and new["request_id"] != asked["request_id"]


@real_db
async def test_wrong_codes_and_projects_without_an_owner(http, db):
    ben = await sign_in(http, "ben")
    assert (await http.post("/account/join", json={"code": "ZZZZZZ", "your_name": "Ben"}, headers=ben)).status_code == 404
    # A project made with a plain code (dev_mode) has nobody to accept anyone.
    async with db.connection() as conn:
        await conn.execute("INSERT INTO projects (name, code) VALUES ('old', 'QQQQQQ')")
    reply = await http.post("/account/join", json={"code": "QQQQQQ", "your_name": "Ben"}, headers=ben)
    assert reply.status_code == 409 and "without sign-in" in reply.json()["detail"]


@real_db
async def test_too_many_wrong_codes_only_stops_that_account(http):
    ben, cy = await sign_in(http, "ben"), await sign_in(http, "cy")
    for _ in range(8):
        await http.post("/account/join", json={"code": "ZZZZZZ", "your_name": "Ben"}, headers=ben)
    assert (await http.post("/account/join", json={"code": "ZZZZZZ", "your_name": "Ben"},
                            headers=ben)).status_code == 429
    assert (await http.post("/account/join", json={"code": "ZZZZZZ", "your_name": "Cy"},
                            headers=cy)).status_code == 404
