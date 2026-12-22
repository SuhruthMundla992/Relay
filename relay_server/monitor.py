"""Counts the server's own requests for the operator's dev page: how many, how fast, which failed.
See planning/plan/relay_server/monitor.md.

Kept in memory only, since the server started: nothing about a request's contents, only its route
(like "GET /projects/{project_id}/changes", never the real id), its time and its status.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone

KEEP_TIMES = 500  # the latest durations kept per route, for the typical and slow (95th percentile) times
KEEP_ERRORS = 20  # the latest failed requests kept


@dataclass
class RouteTimes:
    count: int = 0
    errors: int = 0  # answered 500 or more: the server's fault
    times: deque = field(default_factory=lambda: deque(maxlen=KEEP_TIMES))  # milliseconds


class Monitor:
    def __init__(self) -> None:
        self.started = datetime.now(timezone.utc)
        self._started = time.monotonic()
        self.routes: dict[str, RouteTimes] = {}
        self.errors: deque = deque(maxlen=KEEP_ERRORS)

    def record(self, route: str, ms: float, status: int) -> None:
        times = self.routes.setdefault(route, RouteTimes())
        times.count += 1
        times.times.append(ms)
        if status >= 500:
            times.errors += 1
            self.errors.appendleft({"route": route, "status": status, "at": datetime.now(timezone.utc)})

    def uptime(self) -> float:
        return time.monotonic() - self._started

    def summary(self) -> list[dict]:
        """One row per route, busiest first."""
        rows = []
        for route, t in self.routes.items():
            ordered = sorted(t.times)
            rows.append({"route": route, "count": t.count, "errors": t.errors,
                         "typical_ms": round(ordered[len(ordered) // 2], 1) if ordered else 0.0,
                         "slow_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 1)
                         if ordered else 0.0})
        return sorted(rows, key=lambda r: r["count"], reverse=True)
