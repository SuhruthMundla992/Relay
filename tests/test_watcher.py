"""Tests for relay_cli/watcher.py. See planning/plan/tests/test_watcher.md.

Most tests feed watchdog event objects straight into notice_event() and move a
fake clock, so no real file events (slow, different per OS) are needed. The
last test uses the real watchdog once.
"""

import asyncio
import time

from watchdog.events import (
    DirCreatedEvent,
    DirDeletedEvent,
    DirMovedEvent,
    EventsLostEvent,
    FileClosedNoWriteEvent,
    FileCreatedEvent,
    FileDeletedEvent,
    FileModifiedEvent,
    FileMovedEvent,
    FileOpenedEvent,
)

import relay_core.ignore as ignore
from relay_cli.base_tracker import BaseTracker
from relay_cli.loop_guard import LoopGuard
from relay_cli.watcher import MAX_RETRIES, MAX_WAIT, SETTLE, Changed, Gone, Watcher
from relay_core.hashing import hash_bytes
from relay_core.ignore import Decision


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Setup:
    """A project folder, a watcher on it, and the list of everything it reported."""

    def __init__(self, root):
        self.root = root
        self.clock = FakeClock()
        self.reports = []
        self.guard = LoopGuard(clock=self.clock)
        self.bases = BaseTracker(root)
        self.watcher = Watcher(root, self.reports.append, self.guard, self.bases, clock=self.clock)

    def write(self, rel, data=b"x = 1\n"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)

    def path(self, rel):
        return str(self.root / rel)

    def event(self, event):
        self.watcher.notice_event(event)

    def settle(self):
        self.clock.advance(SETTLE)
        self.watcher.flush()


def test_one_save_many_events_one_report(tmp_path):
    s = Setup(tmp_path)
    p = s.write("app.py")
    for _ in range(3):
        s.event(FileModifiedEvent(p))
    s.settle()
    assert s.reports == [Changed("app.py", Decision.TEXT, hash_bytes(b"x = 1\n"), b"x = 1\n")]


def test_nothing_reported_before_it_settles(tmp_path):
    s = Setup(tmp_path)
    s.event(FileModifiedEvent(s.write("app.py")))
    s.clock.advance(SETTLE / 2)
    s.watcher.flush()
    assert s.reports == []


def test_events_that_never_stop_are_looked_at_after_max_wait(tmp_path):
    s = Setup(tmp_path)
    p = s.write("server.py")
    for _ in range(int(MAX_WAIT / 0.1) + 1):  # an event every 0.1 s, so it's never quiet
        s.event(FileModifiedEvent(p))
        s.clock.advance(0.1)
        s.watcher.flush()
    assert len(s.reports) == 1


def test_editor_temp_file_dance(tmp_path):
    # VS Code style: write app.py.tmp, then move it onto app.py.
    s = Setup(tmp_path)
    tmp = s.write("app.py.tmp", b"new\n")
    s.event(FileCreatedEvent(tmp))
    s.event(FileModifiedEvent(tmp))
    (tmp_path / "app.py.tmp").replace(tmp_path / "app.py")
    s.event(FileMovedEvent(tmp, s.path("app.py")))
    s.event(FileModifiedEvent(s.path("app.py")))
    s.settle()
    assert s.reports == [Changed("app.py", Decision.TEXT, hash_bytes(b"new\n"), b"new\n")]


def test_events_that_dont_change_content_are_skipped(tmp_path):
    s = Setup(tmp_path)
    p = s.write("app.py")
    s.event(FileOpenedEvent(p))
    s.event(FileClosedNoWriteEvent(p))
    s.settle()
    assert s.reports == []


def test_ignored_paths_are_never_reported(tmp_path):
    s = Setup(tmp_path)
    for rel in ["node_modules/react/index.js", "app.log", ".relay/tmp/x.tmp", ".git/index"]:
        s.event(FileModifiedEvent(s.write(rel)))
    s.settle()
    assert s.reports == []


def test_paths_outside_the_project_are_skipped(tmp_path):
    s = Setup(tmp_path / "project")
    (tmp_path / "project").mkdir()
    s.event(FileModifiedEvent(str(tmp_path / "elsewhere.py")))
    s.settle()
    assert s.reports == []


def test_subfolder_paths_use_forward_slashes(tmp_path):
    s = Setup(tmp_path)
    s.event(FileModifiedEvent(s.write("src/app.py")))
    s.settle()
    assert [r.path for r in s.reports] == ["src/app.py"]


def test_file_kinds(tmp_path):
    s = Setup(tmp_path)
    for rel, data in [("app.py", b"x\n"), ("logo.png", b"\x89PNG\x00\x00"), (".env", b"KEY=1\n")]:
        s.event(FileModifiedEvent(s.write(rel, data)))
    s.settle()
    assert {r.path: r.decision for r in s.reports} == {
        ".env": Decision.SECRET,
        "app.py": Decision.TEXT,
        "logo.png": Decision.BINARY,
    }


def test_too_big_is_reported_without_reading_it(tmp_path, monkeypatch):
    monkeypatch.setattr(ignore, "HARD_MAX", 10)  # so "too big" is 11 bytes, not 50 MB
    s = Setup(tmp_path)
    s.event(FileModifiedEvent(s.write("video.mp4", b"x" * 11)))
    s.settle()
    assert s.reports == [Changed("video.mp4", Decision.TOO_BIG, None, None)]


# --- The loop guard ---

def test_our_own_write_is_skipped(tmp_path):
    s = Setup(tmp_path)
    s.guard.expect_write("app.py", hash_bytes(b"from sam\n"))
    s.event(FileModifiedEvent(s.write("app.py", b"from sam\n")))
    s.settle()
    assert s.reports == []


def test_your_edit_right_after_our_write_is_reported(tmp_path):
    s = Setup(tmp_path)
    s.guard.expect_write("app.py", hash_bytes(b"from sam\n"))
    s.write("app.py", b"from sam\n")
    s.event(FileModifiedEvent(s.write("app.py", b"from sam\nmine\n")))  # edited before we looked
    s.settle()
    assert [r.data for r in s.reports] == [b"from sam\nmine\n"]


# --- Deletes and renames ---

def test_deleting_a_synced_file_is_reported(tmp_path):
    s = Setup(tmp_path)
    s.bases.set("old.py", 1, b"x = 1\n")
    s.event(FileDeletedEvent(s.path("old.py")))
    s.settle()
    assert s.reports == [Gone("old.py")]


def test_a_file_that_came_and_went_is_not_reported(tmp_path):
    s = Setup(tmp_path)
    s.event(FileCreatedEvent(s.path("scratch.tmp")))
    s.event(FileDeletedEvent(s.path("scratch.tmp")))
    s.settle()
    assert s.reports == []


def test_our_own_delete_is_skipped(tmp_path):
    s = Setup(tmp_path)
    s.bases.set("old.py", 1, b"x = 1\n")
    s.guard.expect_write("old.py", None)
    s.event(FileDeletedEvent(s.path("old.py")))
    s.settle()
    assert s.reports == []


def test_rename_is_gone_plus_changed(tmp_path):
    s = Setup(tmp_path)
    s.bases.set("old.py", 1, b"x = 1\n")
    s.write("new.py")
    s.event(FileMovedEvent(s.path("old.py"), s.path("new.py")))
    s.settle()
    assert s.reports == [Changed("new.py", Decision.TEXT, hash_bytes(b"x = 1\n"), b"x = 1\n"), Gone("old.py")]


def test_deleted_folder_reports_every_synced_file_inside(tmp_path):
    s = Setup(tmp_path)
    s.bases.set("src/a.py", 1, b"a")
    s.bases.set("src/lib/b.py", 1, b"b")
    s.bases.set("srcfile.py", 1, b"c")  # starts with "src" but isn't inside src/
    s.event(DirDeletedEvent(s.path("src")))
    s.settle()
    assert s.reports == [Gone("src/a.py"), Gone("src/lib/b.py")]


def test_folder_moved_away_reports_its_files_gone(tmp_path):
    s = Setup(tmp_path)
    s.bases.set("src/a.py", 1, b"a")
    s.event(DirMovedEvent(s.path("src"), str(tmp_path.parent / "outside")))
    s.settle()
    assert s.reports == [Gone("src/a.py")]


def test_new_folder_full_of_files_reports_each(tmp_path):
    s = Setup(tmp_path)
    s.write("lib/a.py")
    s.write("lib/deep/b.py")
    s.write("lib/node_modules/skip.js")
    s.event(DirCreatedEvent(s.path("lib")))
    s.settle()
    assert [r.path for r in s.reports] == ["lib/a.py", "lib/deep/b.py"]


def test_ignored_folder_appearing_is_not_walked(tmp_path):
    s = Setup(tmp_path)
    s.write("node_modules/react/index.js")
    s.event(DirCreatedEvent(s.path("node_modules")))
    assert s.watcher._dirty == {}


# --- Odd situations ---

def test_locked_file_is_tried_again(tmp_path, monkeypatch):
    s = Setup(tmp_path)
    s.event(FileModifiedEvent(s.write("app.py")))
    real_check = s.watcher.check
    calls = []

    def locked_once(rel):
        calls.append(rel)
        if len(calls) == 1:
            raise PermissionError("in use by another program")
        return real_check(rel)

    monkeypatch.setattr(s.watcher, "check", locked_once)
    s.settle()
    assert s.reports == []
    s.settle()
    assert [r.path for r in s.reports] == ["app.py"]


def test_a_file_locked_forever_is_given_up_on(tmp_path, monkeypatch):
    s = Setup(tmp_path)
    s.event(FileModifiedEvent(s.write("app.py")))

    def always_locked(rel):
        raise PermissionError("in use")

    monkeypatch.setattr(s.watcher, "check", always_locked)
    for _ in range(MAX_RETRIES + 5):
        s.settle()
    assert s.watcher._dirty == {}


def test_one_failing_report_does_not_stop_the_rest(tmp_path):
    s = Setup(tmp_path)
    seen = []

    def report(r):
        if r.path == "a.py":
            raise RuntimeError("bug in sync_engine")
        seen.append(r.path)

    s.watcher._report = report
    s.event(FileModifiedEvent(s.write("a.py")))
    s.event(FileModifiedEvent(s.write("b.py")))
    s.settle()
    assert seen == ["b.py"]


def test_lost_events_recheck_everything(tmp_path):
    s = Setup(tmp_path)
    s.write("a.py")
    s.bases.set("deleted_meanwhile.py", 1, b"x")
    s.event(EventsLostEvent(str(tmp_path), is_directory=True))
    s.settle()
    assert [r.path for r in s.reports] == ["a.py", "deleted_meanwhile.py"]
    assert isinstance(s.reports[1], Gone)


def test_editing_relayignore_applies_the_new_rules(tmp_path):
    s = Setup(tmp_path)
    s.write("notes/todo.md")
    s.event(FileModifiedEvent(s.write(".relayignore", b"notes/\n")))
    s.settle()  # .relayignore itself is reported; the rules are reloaded
    s.reports.clear()
    s.event(FileModifiedEvent(s.write("notes/todo.md", b"edited\n")))
    s.settle()
    assert s.reports == []


def test_unignoring_a_folder_picks_up_its_files(tmp_path):
    (tmp_path / ".relayignore").write_text("notes/\n")
    s = Setup(tmp_path)
    s.write("notes/todo.md")
    s.event(FileModifiedEvent(s.write(".relayignore", b"")))
    s.settle()  # rules reloaded: every file is marked again
    s.settle()
    assert "notes/todo.md" in [r.path for r in s.reports]


# --- Startup snapshot ---

def test_snapshot(tmp_path, monkeypatch):
    s = Setup(tmp_path)
    s.write("app.py", b"a")
    s.write("src/b.py", b"b")
    s.write("node_modules/x.js")
    s.write(".relay/bases.json")
    s.write("debug.log")
    assert s.watcher.snapshot() == {"app.py": hash_bytes(b"a"), "src/b.py": hash_bytes(b"b")}


def test_snapshot_marks_too_big_with_no_hash(tmp_path, monkeypatch):
    monkeypatch.setattr(ignore, "HARD_MAX", 10)
    s = Setup(tmp_path)
    s.write("video.mp4", b"x" * 11)
    assert s.watcher.snapshot() == {"video.mp4": None}


def test_snapshot_feeds_the_startup_scan(tmp_path):
    s = Setup(tmp_path)
    s.write("same.py", b"same")
    s.write("edited.py", b"after")
    s.bases.set("same.py", 1, b"same")
    s.bases.set("edited.py", 1, b"before")
    s.bases.set("gone.py", 1, b"x")
    scan = s.bases.scan(s.watcher.snapshot())
    assert scan.changed == ["edited.py"] and scan.deleted == ["gone.py"] and scan.new == []


# --- The real watchdog, once ---

def test_real_file_events(tmp_path):
    reports = []
    watcher = Watcher(tmp_path, reports.append, LoopGuard(), BaseTracker(tmp_path))

    async def main():
        watcher.start()
        try:
            await asyncio.sleep(0.2)  # let watchdog start listening
            (tmp_path / "app.py").write_bytes(b"hello\n")
            deadline = time.monotonic() + 5
            while not reports and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
        finally:
            watcher.stop()

    asyncio.run(main())
    assert [(r.path, r.data) for r in reports] == [("app.py", b"hello\n")]
