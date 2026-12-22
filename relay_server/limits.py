"""Caps how often one address may call a route. See planning/plan/relay_server/limits.md."""

from __future__ import annotations

import time
from collections import deque
from typing import Callable

from fastapi import HTTPException, Request

KEEP_AT_MOST = 10_000  # addresses remembered; past this the counts start over, so memory stays small


class Limit:
    """At most `times` calls per `window` seconds from one address. Counts live in memory: one server."""

    def __init__(self, times: int, window: float, clock: Callable[[], float] = time.monotonic):
        self.times, self.window, self._clock = times, window, clock
        self._calls: dict[str, deque[float]] = {}

    def check(self, address: str) -> None:
        now = self._clock()
        if len(self._calls) >= KEEP_AT_MOST and address not in self._calls:
            self._calls.clear()
        calls = self._calls.setdefault(address, deque())
        while calls and now - calls[0] >= self.window:
            calls.popleft()
        if len(calls) >= self.times:
            wait = int(self.window - (now - calls[0])) + 1
            raise HTTPException(429, f"Too many tries. Try again in {wait} seconds.",
                                headers={"Retry-After": str(wait)})
        calls.append(now)


def address(request: Request) -> str:
    """Who's calling. On Fly.io every request comes through its proxy, which names the visitor in a header
    it sets itself; anywhere else that header could be made up, so the connection's own address is used."""
    if request.app.state.settings.fly_app:
        named = request.headers.get("fly-client-ip", "").strip()
        if named:
            return named
    return request.client.host if request.client else "unknown"
