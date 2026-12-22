"""Notices every file save in the project folder. See planning/plan/relay_cli/watcher.md.

Events are hints; the disk is the truth. An OS event only means "this path
might have changed". The watcher marks the path, waits until it's been quiet
for SETTLE seconds, then looks at the disk and reports what's true now:

    Changed(path, decision, hash, data)   the file exists and is worth syncing
    Gone(path)                            a synced file was deleted

It never talks to the network and never writes files: sync_engine decides.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from relay_cli.base_tracker import BaseTracker
from relay_cli.loop_guard import LoopGuard
from relay_core.hashing import hash_bytes
from relay_core.ignore import (
    ALWAYS_IGNORED_DIRS,
    HEAD_SIZE,
    Decision,
    Rules,
    classify,
    is_personal,
    is_secret,
    load_rules,
)

log = logging.getLogger(__name__)

SETTLE = 0.2  # seconds of quiet before we look at a path
MAX_WAIT = 2.0  # look anyway if events never stop (a log being written, a big copy)
TICK = 0.05  # how often flush() runs
MAX_RETRIES = 10  # a file still locked after this many looks is skipped until its next event
RELAYIGNORE = ".relayignore"

# Events that never mean the content changed.
_NO_CHANGE = {"opened", "closed_no_write", "attrib"}


@dataclass(frozen=True)
class Changed:
    path: str
    decision: Decision  # TEXT, BINARY, ASK, SECRET or TOO_BIG
    hash: str | None  # None for TOO_BIG (it's never read)
    data: bytes | None  # the file's bytes; None for TOO_BIG


@dataclass(frozen=True)
class Gone:
    path: str


Report = Changed | Gone


def rules_from_folder(project_root: Path) -> Rules:
    """The defaults plus the project's .relayignore, if it has one."""
    try:
        text = (project_root / RELAYIGNORE).read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    except (OSError, UnicodeDecodeError):
        log.warning("Couldn't read %s; using the default ignore rules.", RELAYIGNORE)
        text = ""
    return load_rules(text)


class Watcher:
    def __init__(
        self,
        project_root: Path,
        report: Callable[[Report], None],
        loop_guard: LoopGuard,
        bases: BaseTracker,
        rules: Callable[[], Rules] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        """report(Changed | Gone) is called on the daemon's thread, once per settled path.

        bases answers "was this file synced before?" (Gone vs nothing).
        rules() is called at start and whenever .relayignore changes. sync_engine
        passes its own, which adds the "Sync it?" answers from settings.json.
        """
        self._root = Path(project_root).absolute()
        self._report = report
        self._loop_guard = loop_guard
        self._bases = bases
        self._load_rules = rules or (lambda: rules_from_folder(self._root))
        self._rules = self._load_rules()
        self._clock = clock
        self._dirty: dict[str, tuple[float, float]] = {}  # path -> (first_seen, last_seen)
        self._retries: dict[str, int] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._observer = None
        self._ticker: asyncio.Task | None = None

    # --- Start and stop (call from inside the daemon's asyncio loop) ---

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._observer = Observer()
        self._observer.schedule(_Handler(self._from_thread), str(self._root), recursive=True)
        self._observer.start()  # watchdog's own thread
        self._ticker = self._loop.create_task(self._tick())

    def stop(self) -> None:
        if self._observer is not None:
            self._observer.stop()
            self._observer.join()
            self._observer = None
        if self._ticker is not None:
            self._ticker.cancel()
            self._ticker = None

    # --- 1. watchdog's thread ---

    def _from_thread(self, event: FileSystemEvent) -> None:
        """Runs on watchdog's thread. Hand the event to the daemon's thread; nothing else."""
        try:
            self._loop.call_soon_threadsafe(self.notice_event, event)
        except RuntimeError:
            pass  # the loop already closed: the daemon is shutting down

    # --- 2. The daemon's thread: mark ---

    def notice_event(self, event: FileSystemEvent) -> None:
        kind = event.event_type
        if kind in _NO_CHANGE:
            return
        if kind == "events_lost":  # the OS dropped events (too many at once): check everything
            log.warning("Missed some file events; re-checking the whole project.")
            self._mark_everything()
            return

        paths = [event.src_path] + ([event.dest_path] if kind == "moved" else [])
        for i, raw in enumerate(paths):
            rel = self._relative(raw)
            if rel is None or _always_ignored(rel) or is_personal(rel) or self._ignored_by_pattern(rel):
                continue  # outside the project, our own .relay/ (temp files), .git/, an agent's own settings
                #           (personal), or node_modules/ etc.
            if not event.is_directory:
                self._mark(rel)
            elif kind == "deleted" or (kind == "moved" and i == 0):
                for path in self._bases_under(rel):  # some systems send one event for the folder only
                    self._mark(path)
            elif kind in ("created", "moved"):
                for path in self._walk(rel):  # a folder appeared, maybe already full of files
                    self._mark(path)
            # A folder's "modified" just means its contents changed; their own events cover that.

    def _mark(self, rel: str) -> None:
        now = self._clock()
        first = self._dirty[rel][0] if rel in self._dirty else now
        self._dirty[rel] = (first, now)

    def _mark_everything(self) -> None:
        for path in self._walk(""):
            self._mark(path)
        for path in self._bases.paths():  # catches files deleted while events were lost
            self._mark(path)

    # --- 3. The daemon's thread: settle, look, report ---

    async def _tick(self) -> None:
        while True:
            await asyncio.sleep(TICK)
            self.flush()

    def flush(self) -> None:
        """Look at every path that has settled."""
        now = self._clock()
        ready = sorted(
            path
            for path, (first, last) in self._dirty.items()
            if now - last >= SETTLE or now - first >= MAX_WAIT
        )
        for path in ready:
            del self._dirty[path]
            try:
                self._look(path)
            except Exception:  # one bad file must never stop the watcher
                log.exception("Watcher failed on %s", path)

    def _look(self, rel: str) -> None:
        try:
            result = self.check(rel)
        except OSError:  # locked (Windows: an editor, antivirus or OneDrive has it open) or vanished mid-read
            tries = self._retries.get(rel, 0) + 1
            if tries < MAX_RETRIES:
                self._retries[rel] = tries
                self._mark(rel)  # try again after the next quiet period
            else:
                self._retries.pop(rel, None)
                log.warning("Couldn't read %s; it will sync on its next save.", rel)
            return
        self._retries.pop(rel, None)

        if rel == RELAYIGNORE:  # the rules changed: re-check every file under the new rules
            self._rules = self._load_rules()
            for path in self._walk(""):
                if path != RELAYIGNORE:
                    self._mark(path)

        if result is not None:
            self._report(result)

    def check(self, rel: str, skip_own_writes: bool = True) -> Report | None:
        """What's true on disk for this path right now, or None if there's nothing to report.

        Also used by sync_engine, with skip_own_writes=False: a plain look that
        leaves the loop guard's notes alone. Raises OSError if the file can't
        be read (locked).
        """
        file = self._root / rel
        if file.is_symlink():
            return None  # links could point outside the project: never followed
        if not file.is_file():
            if skip_own_writes and self._loop_guard.is_own_write(rel, None):
                return None  # we deleted it ourselves
            return Gone(rel) if self._bases.get(rel) is not None else None  # else: a temp file came and went

        size = file.stat().st_size
        with open(file, "rb") as f:
            head = f.read(HEAD_SIZE)
            decision = classify(rel, size, head, self._rules)
            if decision is Decision.IGNORE:
                return None
            if decision is Decision.TOO_BIG:
                return Changed(rel, decision, None, None)  # never read 50 MB+ into memory
            data = head + f.read()

        content_hash = hash_bytes(data)
        if skip_own_writes and self._loop_guard.is_own_write(rel, content_hash):
            return None  # the echo of a write we made
        return Changed(rel, decision, content_hash, data)

    # --- Startup ---

    def snapshot(self) -> dict[str, str | None]:
        """{path: hash} of every file worth syncing, for base_tracker.scan. TOO_BIG has no hash."""
        result: dict[str, str | None] = {}
        for rel in self._walk(""):
            file = self._root / rel
            try:
                size = file.stat().st_size
                with open(file, "rb") as f:
                    head = f.read(HEAD_SIZE)
                    decision = classify(rel, size, head, self._rules)
                    if decision is Decision.IGNORE:
                        continue
                    result[rel] = None if decision is Decision.TOO_BIG else hash_bytes(head + f.read())
            except OSError:
                log.warning("Couldn't read %s at startup; it will sync on its next save.", rel)
        return result

    # --- Helpers ---

    def _relative(self, raw: bytes | str) -> str | None:
        try:
            rel = Path(os.fsdecode(raw)).absolute().relative_to(self._root).as_posix()
        except ValueError:
            return None  # outside the project
        return None if rel in ("", ".") else rel

    def _ignored_by_pattern(self, rel: str) -> bool:
        """A cheap early skip, so `npm install` doesn't make us open 30,000 files.

        Only the name-based rules: size rules need the file. Secrets are never
        skipped here, matching classify(), where the secret check comes first.
        """
        return not is_secret(rel.rsplit("/", 1)[-1]) and self._rules.ignore.match_file(rel)

    def _bases_under(self, folder: str) -> list[str]:
        prefix = folder.rstrip("/") + "/"
        return [p for p in self._bases.paths() if p.startswith(prefix)]

    def _walk(self, folder: str) -> Iterator[str]:
        """Every file under folder ("" for the whole project), never entering ignored folders."""
        if folder and (_always_ignored(folder) or self._rules.ignore.match_file(folder.rstrip("/") + "/")):
            return
        start = self._root / folder
        for dirpath, dirnames, filenames in os.walk(start):
            here = Path(dirpath).relative_to(self._root).as_posix()
            here = "" if here == "." else here + "/"
            # Prune in place, so os.walk never goes into node_modules/, .venv/, .relay/ ...
            dirnames[:] = [
                d for d in dirnames
                if d not in ALWAYS_IGNORED_DIRS and not self._rules.ignore.match_file(here + d + "/")
            ]
            for name in filenames:
                yield here + name


class _Handler(FileSystemEventHandler):
    def __init__(self, forward: Callable[[FileSystemEvent], None]):
        self._forward = forward

    def on_any_event(self, event: FileSystemEvent) -> None:
        self._forward(event)


def _always_ignored(rel: str) -> bool:
    return any(part in ALWAYS_IGNORED_DIRS for part in rel.split("/"))
