"""Deep tests for relay_server/limits.py and the sign-in limit."""

import asyncio

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from conftest import client, make_app
from relay_server import limits, main


def fake_clock(start=0.0):
    now = [start]
    return now, (lambda: now[0])


def test_retry_after_is_never_zero_or_negative():
    now, clock = fake_clock()
    limit = limits.Limit(1, 60, clock=clock)
    limit.check("a")
    for t in (0.0, 0.5, 30.0, 59.0, 59.999):
        now[0] = t
        with pytest.raises(HTTPException) as refused:
            limit.check("a")
        assert int(refused.value.headers["Retry-After"]) >= 1


def test_exactly_at_the_window_edge_is_allowed():
    now, clock = fake_clock()
    limit = limits.Limit(2, 10, clock=clock)
    limit.check("a")
    now[0] = 5
    limit.check("a")
    now[0] = 10  # the first one has just left the window
    limit.check("a")
    with pytest.raises(HTTPException):
        limit.check("a")


def test_refused_tries_dont_extend_the_wait():
    now, clock = fake_clock()
    limit = limits.Limit(1, 10, clock=clock)
    limit.check("a")
    for t in range(1, 10):
        now[0] = t
        with pytest.raises(HTTPException):
            limit.check("a")
    now[0] = 10
    limit.check("a")  # hammering while refused didn't push it back


def test_fractional_windows():
    now, clock = fake_clock()
    limit = limits.Limit(1, 0.5, clock=clock)
    limit.check("a")
    with pytest.raises(HTTPException) as refused:
        limit.check("a")
    assert refused.value.headers["Retry-After"] == "1"
    now[0] = 0.5
    limit.check("a")


def test_addresses_are_counted_apart():
    limit = limits.Limit(1, 60)
    for a in ("1.2.3.4", "1.2.3.5", "::1", "2001:db8::1", "2001:DB8::1", "unknown"):
        limit.check(a)


def test_memory_cap_with_many_addresses(monkeypatch):
    monkeypatch.setattr(limits, "KEEP_AT_MOST", 100)
    limit = limits.Limit(5, 60)
    for n in range(5000):
        limit.check(f"10.0.{n // 256}.{n % 256}")
        assert len(limit._calls) <= 100


def test_known_address_still_counted_when_full(monkeypatch):
    monkeypatch.setattr(limits, "KEEP_AT_MOST", 2)
    limit = limits.Limit(1, 60)
    limit.check("a")
    limit.check("b")
    with pytest.raises(HTTPException):
        limit.check("a")  # a known address isn't forgiven because the table is full


def request(app, client_addr=("9.9.9.9", 1), headers=None):
    scope = {"type": "http", "app": app, "client": client_addr, "method": "GET", "path": "/",
             "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]}
    return Request(scope)


@pytest.mark.parametrize("header,expected", [("1.2.3.4", "1.2.3.4"), ("  1.2.3.4  ", "1.2.3.4"), ("", "9.9.9.9"),
                                             ("   ", "9.9.9.9"), ("2001:db8::1", "2001:db8::1")])
def test_fly_header_forms(header, expected):
    app = make_app(FLY_APP_NAME="relay-team")
    assert limits.address(request(app, headers={"Fly-Client-IP": header})) == expected


def test_no_client_at_all():
    app = make_app()
    assert limits.address(request(app, client_addr=None)) == "unknown"


def test_other_proxy_headers_are_never_trusted():
    for fly in (None, "relay-team"):
        app = make_app(FLY_APP_NAME=fly)
        r = request(app, headers={"X-Forwarded-For": "1.2.3.4", "X-Real-IP": "1.2.3.4"})
        assert limits.address(r) == "9.9.9.9"


def google_app(**env):
    app = make_app(SUPABASE_URL="https://x.supabase.co", SUPABASE_ANON_KEY="k", **env)

    async def nobody(token):
        return None
    app.state.check_sign_in = nobody
    return app


async def test_many_sign_ins_at_once_are_counted_exactly():
    async with client(google_app()) as http:
        replies = await asyncio.gather(*[http.post("/sign-in", json={"access_token": "x"}) for _ in range(100)])
    codes = [r.status_code for r in replies]
    assert codes.count(401) == main.SIGN_INS_PER_MINUTE and codes.count(429) == 100 - main.SIGN_INS_PER_MINUTE


async def test_limited_reply_is_plain_and_has_retry_after():
    async with client(google_app()) as http:
        for _ in range(main.SIGN_INS_PER_MINUTE):
            await http.post("/sign-in", json={"access_token": "x"})
        reply = await http.post("/sign-in", json={"access_token": "x"})
    assert reply.status_code == 429 and "Try again in" in reply.json()["detail"]
    assert int(reply.headers["retry-after"]) >= 1


async def test_on_fly_each_visitor_has_their_own_count():
    async with client(google_app(FLY_APP_NAME="relay-team")) as http:
        for _ in range(main.SIGN_INS_PER_MINUTE):
            await http.post("/sign-in", json={"access_token": "x"}, headers={"Fly-Client-IP": "1.1.1.1"})
        assert (await http.post("/sign-in", json={"access_token": "x"},
                                headers={"Fly-Client-IP": "1.1.1.1"})).status_code == 429
        assert (await http.post("/sign-in", json={"access_token": "x"},
                                headers={"Fly-Client-IP": "2.2.2.2"})).status_code == 401


async def test_off_fly_a_made_up_header_cant_dodge_the_limit():
    async with client(google_app()) as http:
        codes = [(await http.post("/sign-in", json={"access_token": "x"},
                                  headers={"Fly-Client-IP": f"1.1.1.{n}"})).status_code for n in range(30)]
    assert 429 in codes


async def test_bad_bodies_still_count_or_are_refused_cheaply():
    # A flood of broken requests must not reach Supabase; they're refused before it's asked.
    asked = []
    app = google_app()

    async def check(token):
        asked.append(token)
        return None
    app.state.check_sign_in = check
    async with client(app) as http:
        for body in ({}, {"access_token": 5}, None, {"access_token": ""}):
            await http.post("/sign-in", json=body)
    assert len(asked) <= 1  # only the empty-string token could even get through validation


async def test_reading_sign_in_setup_isnt_limited():
    async with client(google_app()) as http:
        codes = {(await http.get("/sign-in")).status_code for _ in range(60)}
    assert codes == {200}


async def test_two_servers_count_apart():
    a, b = google_app(), google_app()
    async with client(a) as ha, client(b) as hb:
        for _ in range(main.SIGN_INS_PER_MINUTE):
            await ha.post("/sign-in", json={"access_token": "x"})
        assert (await hb.post("/sign-in", json={"access_token": "x"})).status_code == 401


async def test_without_google_sign_in_is_404_not_limited_forever():
    async with client(make_app()) as http:
        codes = [(await http.post("/sign-in", json={"access_token": "x"})).status_code for _ in range(25)]
    assert codes[0] == 404
