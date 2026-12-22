"""Skips the daemon's own writes so changes don't echo. See planning/plan/relay_cli/loop_guard.md.

The daemon leaves a note right before it writes a file: "this path is about to
have this hash". When the watcher reports a change, the loop guard hashes the
file and checks for a matching note. A match means it was the daemon's own
write, so the change is ignored. No match means a real edit, so it syncs.
"""

import time
from typing import Callable

DEFAULT_TTL = 10.0  # seconds a note lasts. Far longer than the watcher's ~0.3 s delay.


class LoopGuard:
    def __init__(self, ttl: float = DEFAULT_TTL, clock: Callable[[], float] = time.monotonic):
        # clock is passed in so tests can fake time instead of waiting.
        # time.monotonic never jumps backwards, unlike the wall clock.
        self._ttl = ttl
        self._clock = clock
        # path -> list of (hash, expires_at). A list, because the daemon can write
        # the same file twice before the watcher reports either write.
        # hash None means "the daemon is about to delete this file".
        self._expected: dict[str, list[tuple[str | None, float]]] = {}

    def expect_write(self, path: str, content_hash: str | None) -> None:
        """Call right BEFORE the daemon writes (or deletes, with None) a file."""
        self._drop_expired()
        expires_at = self._clock() + self._ttl
        self._expected.setdefault(_key(path), []).append((content_hash, expires_at))

    def is_own_write(self, path: str, current_hash: str | None) -> bool:
        """Call when the watcher reports a change. current_hash is None if the file is gone.

        True: it was the daemon's own write, so ignore it. The note is used up.
        False: a real edit (by you or your agent), so sync it.
        """
        self._drop_expired()
        notes = self._expected.get(_key(path), [])
        for i, (expected_hash, _) in enumerate(notes):
            if expected_hash == current_hash:
                del notes[i]  # one write, one skipped event
                if not notes:
                    del self._expected[_key(path)]
                return True
        return False

    def _drop_expired(self) -> None:
        """Forget notes whose time is up, e.g. when the watcher never fired."""
        now = self._clock()
        for path in list(self._expected):
            live = [note for note in self._expected[path] if note[1] > now]
            if live:
                self._expected[path] = live
            else:
                del self._expected[path]


def _key(path: str) -> str:
    """Same file, same key, whether the path came with \\ or /."""
    return path.replace("\\", "/")
