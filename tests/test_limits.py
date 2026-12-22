"""Tests for relay_server/limits.py and the sign-in limit. See planning/plan/tests/test_limits.md. No database needed."""

import httpx
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from relay_server import limits, main
from relay_server.config import Settings

GOOD = "postgresql://user:pw@db.example:5432/postgres?sslmode=require"


def test_too_many_calls_from_one_address_wait():
    now = [0.0]
    limit = limits.Limit(3, 60, clock=lambda: now[0])
    for _ in range(3):
        limit.check("1.2.3.4")
    with pytest.raises(HTTPException) as refused:
        limit.check("1.2.3.4")
    assert refused.value.status_code == 429 and refused.value.headers["Retry-After"] == "61"
    limit.check("5.6.7.8")  # someone else isn't held up
    now[0] = 60.0
    limit.check("1.2.3.4")  # the window has passed


def test_memory_stays_small(monkeypatch):
    monkeypatch.setattr(limits, "KEEP_AT_MOST", 3)
    limit = limits.Limit(1, 60)
    for n in range(10):
        limit.check(f"10.0.0.{n}")
    assert len(limit._calls) <= 3


def request(fly_app, headers=None):
    app = main.create_app(Settings(_env_file=None, DATABASE_URL=GOOD, RELAY_DEV_MODE=True,
                                   **({"FLY_APP_NAME": fly_app} if fly_app else {})))
    scope = {"type": "http", "app": app, "client": ("9.9.9.9", 1234), "method": "GET", "path": "/",
             "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]}
    return Request(scope)


def test_the_fly_header_only_counts_on_fly():
    assert limits.address(request("relay-team", {"Fly-Client-IP": "1.2.3.4"})) == "1.2.3.4"
    assert limits.address(request(None, {"Fly-Client-IP": "1.2.3.4"})) == "9.9.9.9"  # made up elsewhere
    assert limits.address(request("relay-team")) == "9.9.9.9"


async def test_sign_in_is_limited_per_address():
    app = main.create_app(Settings(_env_file=None, DATABASE_URL=GOOD, RELAY_DEV_MODE=True,
                                   SUPABASE_URL="https://x.supabase.co", SUPABASE_ANON_KEY="k"))

    async def nobody(token):
        return None
    app.state.check_sign_in = nobody
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        codes = [(await http.post("/sign-in", json={"access_token": "x"})).status_code
                 for _ in range(main.SIGN_INS_PER_MINUTE + 1)]
    assert codes[:-1] == [401] * main.SIGN_INS_PER_MINUTE and codes[-1] == 429
