"""The daemon's decision-maker. See planning/plan/relay_cli/sync_engine.md.

Everything that happens (your saves, teammates' changes, timer ticks) goes
into one queue, and one worker handles them strictly in order, so nothing
needs a lock.

The server is the judge: when your edits and a teammate's meet, the daemon
publishes yours and the server answers Accepted (maybe with a merged file to
swap in), Conflict (hold the file) or Failed. The daemon merges in only one
narrow case: you saved again while a publish was on its way.

Safety rules:
- Never overwrite a save the server hasn't seen.
- Every write: loop guard first, then write_atomic, and only then the base.
- `seen` only moves forward once a change is fully handled.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Protocol

from relay_cli import config, files
from relay_cli.base_tracker import BaseTracker
from relay_cli.loop_guard import LoopGuard
from relay_cli.watcher import Changed, Gone, Watcher
from relay_core.hashing import hash_bytes
from relay_core.ignore import Decision, is_personal, is_text, off_limits
from relay_core.merge import merge
from relay_core.schemas import (
    Accepted,
    ChangePublished,
    ChangesSince,
    Conflict,
    ConflictResolved,
    ConflictState,
    Failed,
    FailReason,
    PublishChange,
    PublishResult,
)

log = logging.getLogger(__name__)

PUBLISH_DELAY = 1.5  # publish once a file has been quiet this long
MAX_PUBLISH_WAIT = 10.0  # ...or this long after its first save, whatever happens
TIMEOUT = 10.0  # per server call; after this it counts as offline
TICK = 0.1
HELD_CHECK = 30.0  # while a file is held, ask this often whether it's been decided

HELD_FILE = "held.json"
UNSENT_FILE = "queue.json"
SYNC_FILE = "sync.json"
BACKUP_DIR = "backups"
SYNCABLE = (Decision.TEXT, Decision.BINARY)


class Offline(Exception):
    """The server couldn't be reached (or didn't answer in time)."""


class Server(Protocol):
    """What the engine needs from the server. api_client.py is the real one; tests use a fake."""

    async def publish(self, change: PublishChange) -> PublishResult: ...
    async def changes_since(self, version: int) -> ChangesSince: ...
    async def fetch(self, content_hash: str) -> bytes: ...
    async def conflict(self, conflict_id: uuid.UUID) -> ConflictState | None: ...  # None: no such conflict


# Events that aren't reports from the watcher or messages from the server.
@dataclass(frozen=True)
class Tick:
    """Time to check the publish timers."""


@dataclass(frozen=True)
class Reconnected:
    """The connection to the server is back."""


@dataclass(frozen=True)
class Stop:
    """Publish what's pending, then stop."""


Event = Changed | Gone | ChangePublished | ConflictResolved | Tick | Reconnected | Stop


class SyncEngine:
    def __init__(
        self,
        project_root: Path,
        server: Server,
        bases: BaseTracker,
        loop_guard: LoopGuard,
        watcher: Watcher,
        notify: Callable[[str], None] = print,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._root = Path(project_root)
        self._server = server
        self._bases = bases
        self._guard = loop_guard
        self._watcher = watcher
        self._notify = notify
        self._clock = clock
        self.queue: asyncio.Queue[Event] = asyncio.Queue()
        self._pending: dict[str, tuple[float, float]] = {}  # path -> (first_save, last_save)
        self._held: dict[str, dict] = config.load(self._root, HELD_FILE, {})
        self._unsent: dict[str, dict] = config.load(self._root, UNSENT_FILE, {})
        self._seen: int = config.load(self._root, SYNC_FILE, {"seen": 0}).get("seen", 0)
        self._held_checked = clock()
        self._told: set[tuple[str, str]] = set()  # (path, what) we've already told the person once

    # --- Putting events in ---

    def submit(self, event: Event) -> None:
        """Add an event to the queue. The watcher's `report` and ws_client call this."""
        self.queue.put_nowait(event)

    # --- The worker ---

    async def run(self) -> None:
        await self._guarded(self.startup())
        ticker = asyncio.create_task(self._tick())
        try:
            while True:
                event = await self.queue.get()
                await self.handle(event)
                if isinstance(event, Stop):
                    return
        finally:
            ticker.cancel()

    async def _tick(self) -> None:
        while True:
            await asyncio.sleep(TICK)
            self.submit(Tick())

    async def handle(self, event: Event) -> None:
        """Handle one event, fully. Never raises: one bad event must never stop syncing."""
        await self._guarded(self._dispatch(event))

    async def _guarded(self, work: Awaitable[None]) -> None:
        try:
            await work
        except Offline:
            log.info("Server unreachable; will catch up when it's back.")
        except Exception:
            log.exception("Sync engine failed on an event")

    async def _dispatch(self, event: Event) -> None:
        match event:
            case Changed() | Gone():
                self.on_save(event)
            case Tick():
                await self.publish_due()
                if self._held and self._clock() - self._held_checked >= HELD_CHECK:
                    await self.check_held()
            case ChangePublished():
                await self.on_incoming(event)
            case ConflictResolved():
                await self.on_resolved(event)
            case Reconnected():
                await self.check_held()
                await self.catch_up()
                await self.retry_unsent()
            case Stop():
                for path in sorted(self._pending):
                    await self.publish(path)
                self._pending.clear()

    # --- 1. Your save ---

    def on_save(self, report: Changed | Gone) -> None:
        path = report.path
        if is_personal(path):
            return  # an agent's own settings: never sent, not even a delete
        if path in self._held:
            return  # stays local until the conflict is decided
        if isinstance(report, Changed):
            if report.decision is Decision.SECRET:
                self._tell_once(path, "secret", f"{path} looks like a secrets file, so it isn't synced. "
                                                "Share it with `relay env share` if your team needs it.")
                return
            if report.decision is Decision.ASK:
                self._tell_once(path, "ask", f"{path} is large. Run `relay allow {path}` to sync it.")
                return
            if report.decision is Decision.TOO_BIG:
                self._tell_once(path, "too_big", f"{path} is over the size limit, so it won't sync.")
                return
            if self._same_as_base(path, report.data):
                self._pending.pop(path, None)  # Ctrl+S with no edits, or edited back to the base
                return
        elif self._bases.get(path) is None:
            return  # a never-synced file was deleted: nothing to tell anyone
        self._mark_pending(path)

    def _same_as_base(self, path: str, data: bytes) -> bool:
        base = self._bases.get(path)
        return base is not None and hash_bytes(stored_form(data)) == base.hash

    def _mark_pending(self, path: str) -> None:
        now = self._clock()
        first = self._pending[path][0] if path in self._pending else now
        self._pending[path] = (first, now)

    async def publish_due(self) -> None:
        now = self._clock()
        due = sorted(
            (first, path)
            for path, (first, last) in self._pending.items()
            if now - last >= PUBLISH_DELAY or now - first >= MAX_PUBLISH_WAIT
        )
        for _, path in due:
            self._pending.pop(path, None)
            await self.publish(path)

    # --- 2. Publishing ---

    async def publish(self, path: str) -> None:
        """Send what's on disk NOW for this path. Never raises Offline: it remembers the file instead."""
        if is_personal(path):
            self._pending.pop(path, None)
            if self._unsent.pop(path, None) is not None:  # queued by an older Relay: never send it now
                self._save_unsent()
            return
        if path in self._held:
            return
        try:
            now = self._look(path)
        except OSError:
            self._mark_pending(path)  # locked: try again after the next quiet period
            return
        base = self._bases.get(path)

        if isinstance(now, Gone):
            change = PublishChange(request_id=uuid.uuid4(), path=path, kind="delete",
                                   base_version=base.version, content=None, content_hash=None)
        elif isinstance(now, Changed) and now.decision in SYNCABLE:
            content = stored_form(now.data)
            if base is not None and hash_bytes(content) == base.hash:
                return  # edited back to the base: nothing to send
            if has_conflict_markers(content):
                self._tell_once(path, "markers", f"{path} contains conflict markers (<<<<<<<), so it wasn't published. "
                                                 "Remove them and save again.")
                return
            change = PublishChange(request_id=uuid.uuid4(), path=path, kind="write",
                                   base_version=base.version if base else None,
                                   content=content, content_hash=hash_bytes(content))
        else:
            if isinstance(now, Changed):
                self.on_save(now)  # it became a secret, too big, etc.: say so once
            return

        retry = self._unsent.get(path)
        if retry and retry["content_hash"] == change.content_hash:
            change = change.model_copy(update={"request_id": uuid.UUID(retry["request_id"])})

        try:
            reply = await self._call(self._server.publish(change))
        except Offline:
            self._unsent[path] = {"request_id": str(change.request_id), "content_hash": change.content_hash}
            self._save_unsent()
            return
        if self._unsent.pop(path, None) is not None:
            self._save_unsent()

        match reply:
            case Accepted():
                self._accepted(path, change, reply)
            case Conflict():
                self._hold(path, reply.conflict_id, reply.summary)
            case Failed():
                self._failed(path, change, reply)

    def _accepted(self, path: str, change: PublishChange, reply: Accepted) -> None:
        self._told.discard((path, "failed"))
        self._told.discard((path, "held"))
        if change.kind == "delete":
            self._bases.remove(path)
            return
        if reply.merged_content is None:
            self._bases.set(path, reply.version, change.content, keep_content=False)
            return
        # The server merged in someone else's change. Swap it in, unless you saved again
        # while the publish was on its way: never overwrite a save the server hasn't seen.
        if self._disk_hash(path) == change.content_hash:
            self._write(path, reply.merged_content)
            self._bases.set(path, reply.version, reply.merged_content, keep_content=False)
            self._notify(reply.summary)
            return
        # The one place the daemon merges: your newest edits (what you sent -> your file now)
        # on top of the server's merged file. Base = what you sent, so your own edits can't
        # clash with themselves (publishing again from the old base would: your first edit
        # is in main now, and your next one is usually right next to it).
        combined = self._merge_in_flight(path, change.content, reply.merged_content)
        if combined is not None:
            self._write(path, combined)
            self._bases.set(path, reply.version, reply.merged_content, keep_content=False)
            self._notify(reply.summary)
        self._mark_pending(path)  # your newest edits still need publishing

    def _merge_in_flight(self, path: str, sent: bytes, merged: bytes) -> bytes | None:
        """merge(base=sent, mine=your file now, theirs=merged). None if it can't be done cleanly.

        If None, nothing is written and the base stays: the next publish goes from the old
        base, and the server merges or opens a conflict. Either way no edit is lost.
        """
        file = self._root / path
        if not file.is_file():
            return None
        now = stored_form(file.read_bytes())
        if not (is_text(now) and is_text(sent) and is_text(merged)):
            return None
        result = merge(sent.decode("utf-8"), now.decode("utf-8"), merged.decode("utf-8"))
        return result.text.encode("utf-8") if result.clean else None

    def _failed(self, path: str, change: PublishChange, reply: Failed) -> None:
        if reply.retryable:
            self._unsent[path] = {"request_id": str(change.request_id), "content_hash": change.content_hash}
            self._save_unsent()
        elif reply.reason is FailReason.FILE_HELD:
            # Someone else's conflict, or an earlier one of yours. The server hasn't taken these edits.
            self._hold(path, None)
            self._tell_once(path, "held", f"{path} has an open conflict; your edits stay on your laptop "
                                          "until it's decided.")
        else:
            self._tell_once(path, "failed", reply.message)  # your next save of it tries again

    # --- 3. A teammate's change ---

    async def on_incoming(self, event: ChangePublished) -> None:
        base = self._bases.get(event.path)
        if off_limits(event.path):
            # .git, .relay, agent settings or .env, however it's spelled: never written, never read
            # back (reading ".GIT/config" would send your real git config on). Older servers allowed some.
            log.warning("Skipped a teammate's change to %r: Relay never writes that path.", event.path)
        elif base is not None and event.version <= base.version:
            pass  # already have it (e.g. our own change, pushed back to us)
        elif event.path in self._held:
            pass  # the conflict decides; ConflictResolved brings the result
        elif self._you_have_edits(event.path):
            # Your edits and theirs meet: let the server judge. Publish yours now, from your base.
            self._pending.pop(event.path, None)
            await self.publish(event.path)
        else:
            await self._apply(event)  # may raise Offline: then `seen` doesn't move, and catch-up retries
        self._set_seen(event.version)

    def _you_have_edits(self, path: str) -> bool:
        now = self._look(path)
        base = self._bases.get(path)
        if base is None:
            return isinstance(now, Changed)  # you made a file with the same name
        if isinstance(now, Gone):
            return True  # you deleted it, and that isn't published yet
        if not isinstance(now, Changed) or now.decision not in SYNCABLE:
            return False
        return hash_bytes(stored_form(now.data)) != base.hash

    async def _apply(self, event: ChangePublished) -> None:
        """No edits of yours: just take theirs."""
        if event.kind == "delete":
            self._delete(event.path)
            self._bases.remove(event.path)
            return
        data = await self._fetch(event.content_hash)
        self._write(event.path, data)
        self._bases.set(event.path, event.version, data, keep_content=False)

    # --- 4. Conflicts ---

    def _hold(self, path: str, conflict_id: uuid.UUID | None, summary: str | None = None) -> None:
        self._pending.pop(path, None)
        self._held[path] = {
            "conflict_id": str(conflict_id) if conflict_id else None,
            "held_hash": self._disk_hash(path),
            "summary": summary,
        }
        self._save_held()
        if summary:
            self._notify(summary)

    async def on_resolved(self, event: ConflictResolved) -> None:
        path = event.path
        held = self._held.get(path)
        if held is None:
            return  # not one of ours; the matching ChangePublished brings the result
        if held["conflict_id"] is None:
            await self._retry_held(path)
            return
        if held["conflict_id"] != str(event.conflict_id):
            return  # late news about an older conflict
        decided = None if event.content_hash is None else await self._fetch(event.content_hash)

        if event.choice == "mine":
            # Your held version is main now. Edits you made since are ordinary unpublished edits.
            self._set_base(path, event.version, decided)
        else:
            if self._disk_hash(path) not in (held["held_hash"], event.content_hash, None):
                # You kept editing a file someone decided against: never lose that work.
                backup = self._backup(path)
                self._notify(f"{event.resolved_by.name}'s choice for {path} was applied. "
                             f"Your edits while it was held are saved in {backup}.")
            if decided is None:
                self._delete(path)
            else:
                self._write(path, decided)
            self._set_base(path, event.version, decided)
        self._forget_seen_after(event.version)  # before releasing, so a crash here loses nothing
        self._release(path)
        if event.choice == "mine" and self._you_have_edits(path):
            self._mark_pending(path)
        await self.catch_up()  # changes to this file after the decision were skipped while it was held

    async def _retry_held(self, path: str) -> None:
        """Held without a conflict of its own: send your edits again, from the base you made them on.

        The server merges them, opens a conflict, or says it's still held. Nothing is overwritten.
        """
        base = self._bases.get(path)
        self._forget_seen_after(base.version if base else 0)
        self._release(path)
        try:
            await self.publish(path)
        except Exception:
            self._mark_pending(path)  # it isn't held any more, so make sure it's sent later
            raise
        await self.catch_up()

    async def check_held(self) -> None:
        """Ask about every held file: the announcement may never have reached this laptop."""
        self._held_checked = self._clock()
        for path, held in sorted(self._held.items()):
            try:
                if held["conflict_id"] is None:
                    await self._retry_held(path)
                    continue
                found = await self._call(self._server.conflict(uuid.UUID(held["conflict_id"])))
                if found is None:
                    log.warning("The server doesn't know the conflict in %s; it stays held.", path)
                elif found.resolved is not None:
                    await self.on_resolved(found.resolved)
            except Offline:
                raise
            except Exception:
                log.exception("Couldn't check the conflict in %s", path)  # still check the others

    def _release(self, path: str) -> None:
        self._held.pop(path, None)
        self._save_held()

    def _forget_seen_after(self, version: int) -> None:
        """Let catch_up bring changes after `version` again. Ones already applied are skipped by their base."""
        if version < self._seen:
            self._seen = version
            config.save(self._root, SYNC_FILE, {"seen": self._seen})

    def _set_base(self, path: str, version: int, content: bytes | None) -> None:
        if content is None:
            self._bases.remove(path)
        else:
            self._bases.set(path, version, content, keep_content=False)

    def _backup(self, path: str) -> str:
        source = self._root / path
        name = f"{path.replace('/', '__')}.{int(time.time())}"
        target = self._root / files.STATE_DIR / BACKUP_DIR / name
        files.write_atomic(self._root, target, source.read_bytes())
        return target.relative_to(self._root).as_posix()

    # --- 5. Startup and reconnecting ---

    async def startup(self) -> None:
        await self._guarded(self.check_held())  # 0. conflicts decided while you were away
        await self._guarded(self.catch_up())  # 1. teammates' changes while you were away
        for path in [p for p in self._bases.paths() if is_personal(p)]:
            self._bases.remove(path)  # synced by an older Relay: now personal, so forget it (the file stays)
        scan = self._bases.scan(self._watcher.snapshot())  # 2. your changes while the daemon was off
        for path in scan.new + scan.changed + scan.deleted:
            report = self._look(path)
            if report is not None:
                self.on_save(report)
        await self.retry_unsent()  # 3. anything that couldn't be sent last time

    async def catch_up(self) -> None:
        while True:  # a reply holds only so many changes, so keep asking until there are no more
            reply = await self._call(self._server.changes_since(self._seen))
            for event in reply.changes:
                await self.on_incoming(event)
            if not reply.changes or self._seen >= reply.current_version:
                return

    async def retry_unsent(self) -> None:
        for path in sorted(self._unsent):
            await self.publish(path)

    # --- Reading and writing your files ---

    def _look(self, path: str) -> Changed | Gone | None:
        """A plain look at the disk, leaving the loop guard's notes alone."""
        return self._watcher.check(path, skip_own_writes=False)

    def _disk_hash(self, path: str) -> str | None:
        """Hash of the file's stored form, or None if it's missing."""
        file = self._root / path
        if not file.is_file():
            return None
        return hash_bytes(stored_form(file.read_bytes()))

    def _write(self, path: str, stored: bytes) -> None:
        """The ONLY way the engine writes your files. The caller moves the base after this."""
        target = files.project_path(self._root, path)
        disk = files.encode_for_disk(target, stored.decode("utf-8")) if is_text(stored) else stored
        self._guard.expect_write(path, hash_bytes(disk))  # 1. "this next write is mine"
        files.write_atomic(self._root, target, disk)  # 2. swap it in

    def _delete(self, path: str) -> None:
        target = files.project_path(self._root, path)
        self._guard.expect_write(path, None)
        target.unlink(missing_ok=True)

    async def _fetch(self, content_hash: str) -> bytes:
        data = await self._call(self._server.fetch(content_hash))
        if hash_bytes(data) != content_hash:
            raise ValueError("the server sent the wrong content")
        return data

    async def _call(self, request: Awaitable):
        try:
            return await asyncio.wait_for(request, TIMEOUT)
        except (asyncio.TimeoutError, ConnectionError, OSError) as e:
            raise Offline() from e

    # --- Saving state ---

    def _save_held(self) -> None:
        config.save(self._root, HELD_FILE, self._held)

    def _save_unsent(self) -> None:
        config.save(self._root, UNSENT_FILE, self._unsent)

    def _set_seen(self, version: int) -> None:
        if version > self._seen:
            self._seen = version
            config.save(self._root, SYNC_FILE, {"seen": self._seen})

    def _tell_once(self, path: str, what: str, text: str) -> None:
        if (path, what) not in self._told:
            self._told.add((path, what))
            self._notify(text)

    # For tests and `relay status`.
    @property
    def pending(self) -> list[str]:
        return sorted(self._pending)

    @property
    def held(self) -> list[str]:
        return sorted(self._held)

    @property
    def unsent(self) -> list[str]:
        return sorted(self._unsent)


# --- What the server stores ---

def stored_form(data: bytes) -> bytes:
    """What gets published and hashed: text with "\\n" line endings; anything else as-is."""
    return data.replace(b"\r\n", b"\n") if is_text(data) else data


def has_conflict_markers(content: bytes) -> bool:
    if not is_text(content):
        return False
    lines = content.decode("utf-8").split("\n")
    return (any(line.startswith("<<<<<<< ") for line in lines)
            and any(line == "=======" for line in lines)
            and any(line.startswith(">>>>>>> ") for line in lines))
