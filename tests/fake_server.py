"""An in-memory stand-in for the Relay server, for daemon tests. See planning/plan/tests/fake_server.md.

It follows the publish contract in planning/plan/relay_core/schemas.md and really merges
(with relay_core/merge.py), so tests can run several laptops against it.
The real server (relay_server/sync.py) must behave the same way.
"""

from __future__ import annotations

import uuid

from relay_cli.sync_engine import Offline
from relay_core.hashing import hash_bytes
from relay_core.merge import merge
from relay_core.schemas import (
    Accepted,
    ChangePublished,
    ChangesSince,
    Conflict,
    ConflictRegion,
    ConflictResolved,
    ConflictState,
    Failed,
    Person,
    PublishChange,
)


class FakeServer:
    def __init__(self):
        self.version = 0
        self.history: dict[str, list[tuple[int, bytes | None]]] = {}  # path -> [(version, content or None)]
        self.blobs: dict[str, bytes] = {}
        self.events: list[ChangePublished | ConflictResolved] = []
        self.replies: dict[uuid.UUID, object] = {}  # request_id -> the answer given
        self.publishes: list[PublishChange] = []
        self.conflicts: dict[uuid.UUID, dict] = {}
        self.offline = False
        self.fail_next: Failed | None = None
        self.during_publish = None  # a callback run mid-publish, to test timing
        self.lose_next_reply = False
        self.asked = 0  # how often a laptop asked about a conflict
        self.page = 1000  # changes per catch-up reply

    def client(self, name: str) -> "Client":
        return Client(self, Person(name=name, agent="Claude Code"))

    # --- What's in main ---

    def current(self, path: str) -> bytes | None:
        versions = self.history.get(path)
        return versions[-1][1] if versions else None

    def content_at(self, path: str, version: int | None) -> bytes | None:
        if version is None:
            return None
        found = None
        for v, content in self.history.get(path, []):
            if v <= version:
                found = content
        return found

    def _latest_version(self, path: str) -> int | None:
        versions = self.history.get(path)
        return versions[-1][0] if versions else None

    # --- The contract ---

    async def publish(self, change: PublishChange, author: Person):
        if self.offline:
            raise Offline()
        if self.during_publish:
            callback, self.during_publish = self.during_publish, None
            callback()
        self.publishes.append(change)
        if change.request_id in self.replies:  # a retry: same answer, no second merge
            return self.replies[change.request_id]
        reply = self._publish(change, author)
        if not (isinstance(reply, Failed) and reply.retryable):  # a server error means nothing happened
            self.replies[change.request_id] = reply
        if self.lose_next_reply:  # it was done, but the answer never got back to the laptop
            self.lose_next_reply = False
            raise Offline()
        return reply

    def _publish(self, change: PublishChange, author: Person):
        if self.fail_next:
            reply, self.fail_next = self.fail_next, None
            return reply
        path = change.path
        if any(c["path"] == path and c["open"] for c in self.conflicts.values()):
            return Failed(reason="file_held", retryable=False, message=f"{path} has an open conflict.")
        mine = change.content
        if change.base_version == self._latest_version(path) or (
            change.base_version is None and self.current(path) is None
        ):
            return self._accept(path, mine, author, merged=False, summary="No one else had changed it.")

        base = self.content_at(path, change.base_version)
        theirs = self.current(path)
        if mine == theirs:
            return self._accept(path, mine, author, merged=False, summary="Same as main already.")
        if None in (base, mine, theirs):  # a delete or two new files: nothing to merge line by line
            return self._conflict(path, base, mine, theirs, author)
        result = merge(base.decode(), mine.decode(), theirs.decode())
        if not result.clean:
            return self._conflict(path, base, mine, theirs, author, result.conflicts)
        merged = result.text.encode()
        return self._accept(path, merged, author, merged=merged != mine,
                            summary="Merged with someone else's change.")

    def _accept(self, path, content, author, merged, summary):
        self.version += 1
        self.history.setdefault(path, []).append((self.version, content))
        content_hash = None
        if content is not None:
            content_hash = hash_bytes(content)
            self.blobs[content_hash] = content
        self.events.append(ChangePublished(
            version=self.version, path=path, kind="write" if content is not None else "delete",
            content_hash=content_hash, author=author, summary=summary))
        return Accepted(version=self.version, summary=summary, merged_content=content if merged else None)

    def _conflict(self, path, base, mine, theirs, author, regions=()):
        conflict_id = uuid.uuid4()
        live = next((e.author for e in reversed(self.events)
                     if isinstance(e, ChangePublished) and e.path == path), author)
        self.conflicts[conflict_id] = {"path": path, "open": True, "held_by": author}
        text = lambda b: "" if b is None else b.decode(errors="replace")  # noqa: E731
        found = [ConflictRegion(start_line=r.line, base=r.base, mine=r.mine, theirs=r.theirs) for r in regions]
        return Conflict(
            conflict_id=conflict_id, live_version=self._latest_version(path) or self.version, other=live,
            regions=found or [ConflictRegion(start_line=1, base=text(base), mine=text(mine), theirs=text(theirs))],
            summary=f"You and {live.name} both changed {path}.")

    def resolve(self, conflict_id: uuid.UUID, choice: str, by: Person, content: bytes | None) -> None:
        """Someone decided. `content` is the chosen version (mine = the held person's file)."""
        conflict = self.conflicts[conflict_id]
        conflict["open"] = False
        path = conflict["path"]
        self._accept(path, content, by, merged=False, summary=f"{by.name} decided the conflict in {path}.")
        conflict["resolved"] = ConflictResolved(
            conflict_id=conflict_id, path=path, choice=choice, resolved_by=by, version=self.version,
            content_hash=None if content is None else hash_bytes(content))
        self.events.append(conflict["resolved"])

    async def conflict(self, conflict_id: uuid.UUID) -> ConflictState | None:
        if self.offline:
            raise Offline()
        self.asked += 1
        found = self.conflicts.get(conflict_id)
        return ConflictState(resolved=found.get("resolved")) if found else None

    async def changes_since(self, version: int) -> ChangesSince:
        if self.offline:
            raise Offline()
        changes = [e for e in self.events if isinstance(e, ChangePublished) and e.version > version]
        changes = changes[: self.page]
        return ChangesSince(current_version=self.version, changes=changes)

    async def fetch(self, content_hash: str) -> bytes:
        if self.offline:
            raise Offline()
        return self.blobs[content_hash]


class Client:
    """One laptop's connection: the server's methods, with that person as the author."""

    def __init__(self, server: FakeServer, me: Person):
        self.server = server
        self.me = me

    async def publish(self, change):
        return await self.server.publish(change, self.me)

    async def conflict(self, conflict_id):
        return await self.server.conflict(conflict_id)

    async def changes_since(self, version):
        return await self.server.changes_since(version)

    async def fetch(self, content_hash):
        return await self.server.fetch(content_hash)
