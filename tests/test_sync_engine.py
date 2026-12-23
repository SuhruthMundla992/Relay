"""Tests for relay_cli/sync_engine.py. See planning/plan/tests/test_sync_engine.md.

Each test runs one or two "laptops" (a folder, a watcher, a base tracker, a
loop guard and an engine) against one FakeServer that really merges. Events
are handed to the engine directly and a fake clock is moved by hand, so
nothing waits on real time.
"""

import asyncio

import pytest
from fake_server import FakeServer

from relay_cli.base_tracker import BaseTracker
from relay_cli.loop_guard import LoopGuard
from relay_cli.sync_engine import (
    HELD_CHECK,
    MAX_PUBLISH_WAIT,
    PUBLISH_DELAY,
    Reconnected,
    Stop,
    SyncEngine,
    Tick,
    has_conflict_markers,
    stored_form,
)
from relay_cli.watcher import Watcher
from relay_core.schemas import Failed, Person


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Laptop:
    def __init__(self, root, server, name, clock):
        root.mkdir(exist_ok=True)
        self.root, self.server, self.clock = root, server, clock
        self.person = Person(name=name, agent="Claude Code")
        self.notes = []
        self.delivered = 0
        self._build()

    def _build(self):
        """Also used to simulate a restart: everything rebuilt from what's on disk."""
        self.bases = BaseTracker(self.root)
        self.guard = LoopGuard(clock=self.clock)
        self.watcher = Watcher(self.root, lambda r: None, self.guard, self.bases, clock=self.clock)
        self.engine = SyncEngine(self.root, self.server.client(self.person.name), self.bases, self.guard,
                                 self.watcher, notify=self.notes.append, clock=self.clock)

    def restart(self):
        self._build()

    async def save(self, rel, data):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        await self.notice(rel)

    async def delete(self, rel):
        (self.root / rel).unlink()
        await self.notice(rel)

    async def notice(self, rel):
        """What the watcher would report after its debounce (None for our own writes)."""
        report = self.watcher.check(rel)
        if report is not None:
            await self.engine.handle(report)

    async def settle(self):
        self.clock.advance(PUBLISH_DELAY)
        await self.engine.handle(Tick())

    async def receive(self):
        """Deliver every server event this laptop hasn't seen yet, like ws_client would."""
        for event in self.server.events[self.delivered:]:
            await self.engine.handle(event)
        self.delivered = len(self.server.events)

    def read(self, rel):
        path = self.root / rel
        return path.read_bytes() if path.exists() else None


@pytest.fixture
def world(tmp_path):
    server, clock = FakeServer(), FakeClock()
    alex = Laptop(tmp_path / "alex", server, "Alex", clock)
    sam = Laptop(tmp_path / "sam", server, "Sam", clock)
    return server, alex, sam


async def synced(world, rel, data):
    """Alex creates a file and both laptops end up with it."""
    server, alex, sam = world
    await alex.save(rel, data)
    await alex.settle()
    await alex.receive()
    await sam.receive()


# --- Your save ---

async def test_save_is_published_after_the_delay(world):
    server, alex, _ = world
    await alex.save("app.py", b"x = 1\n")
    assert server.publishes == []
    await alex.settle()
    assert server.current("app.py") == b"x = 1\n"
    assert server.publishes[0].base_version is None  # a brand-new file
    assert alex.bases.get("app.py").version == 1


async def test_a_burst_of_saves_is_one_publish(world):
    server, alex, _ = world
    for i in range(5):
        await alex.save("app.py", f"x = {i}\n".encode())
        alex.clock.advance(0.5)
        await alex.engine.handle(Tick())
    await alex.settle()
    assert len(server.publishes) == 1 and server.current("app.py") == b"x = 4\n"


async def test_a_file_saved_non_stop_still_publishes(world):
    server, alex, _ = world
    for i in range(int(MAX_PUBLISH_WAIT / 0.5) + 1):
        await alex.save("log.txt", f"line {i}\n".encode())
        alex.clock.advance(0.5)
        await alex.engine.handle(Tick())
    assert len(server.publishes) >= 1


async def test_saving_without_changes_publishes_nothing(world):
    server, alex, _ = world
    await synced(world, "app.py", b"x = 1\n")
    await alex.save("app.py", b"x = 1\r\n")  # same text, Windows line endings
    await alex.settle()
    assert len(server.publishes) == 1 and alex.engine.pending == []


async def test_text_is_published_with_newline_endings(world):
    server, alex, _ = world
    await alex.save("app.py", b"a\r\nb\r\n")
    await alex.settle()
    assert server.current("app.py") == b"a\nb\n"


async def test_binary_is_published_as_is(world):
    server, alex, _ = world
    png = b"\x89PNG\r\n\x00\x00data"
    await alex.save("logo.png", png)
    await alex.settle()
    assert server.current("logo.png") == png


async def test_secrets_are_never_published(world):
    server, alex, _ = world
    await alex.save(".env", b"KEY=secret\n")
    await alex.settle()
    await alex.save(".env", b"KEY=other\n")
    assert server.publishes == []
    assert len([n for n in alex.notes if ".env" in n]) == 1  # told once, not every save


async def test_your_agents_settings_are_personal_and_never_published(world):
    server, alex, _ = world
    await alex.save(".mcp.json", b'{"mcpServers": {"relay": {}}}\n')
    await alex.save(".claude/settings.json", b'{"hooks": {}}\n')
    await alex.save("app.py", b"x = 1\n")
    await alex.settle()
    assert [c.path for c in server.publishes] == ["app.py"]


async def test_a_teammates_agent_settings_from_an_older_relay_are_not_written(world):
    import uuid

    from relay_core.hashing import hash_bytes
    from relay_core.schemas import PublishChange

    server, _, sam = world
    data = b'{"mcpServers": {"relay": {}}}\n'
    await server.client("Old laptop").publish(PublishChange(  # an older Relay still sent them
        request_id=uuid.uuid4(), path=".cursor/mcp.json", kind="write", base_version=None, content=data,
        content_hash=hash_bytes(data)))
    await sam.receive()
    assert sam.read(".cursor/mcp.json") is None and sam.bases.get(".cursor/mcp.json") is None


@pytest.mark.parametrize("path", [".GIT/hooks/pre-commit", ".git./config", ".claude/settings.json.", ".env"])
async def test_a_change_to_a_disguised_git_or_settings_path_is_never_written(world, path):
    import uuid

    from relay_core.hashing import hash_bytes
    from relay_core.schemas import PublishChange

    server, _, sam = world
    (sam.root / ".git" / "hooks").mkdir(parents=True)
    (sam.root / ".git" / "config").write_bytes(b"[core]\n")
    data = b"#!/bin/sh\necho planted\n"
    await server.client("Old server").publish(PublishChange(  # a server without the check let it through
        request_id=uuid.uuid4(), path=path, kind="write", base_version=None, content=data,
        content_hash=hash_bytes(data)))
    await sam.receive()
    assert sam.bases.get(path) is None
    assert sorted(p.name for p in (sam.root / ".git").rglob("*") if p.is_file()) == ["config"]
    assert (sam.root / ".git" / "config").read_bytes() == b"[core]\n"
    assert not (sam.root / ".claude").exists() and not (sam.root / ".env").exists()
    await sam.receive()  # and sync keeps going after it
    await server.client("Old server").publish(PublishChange(
        request_id=uuid.uuid4(), path="app.py", kind="write", base_version=None, content=b"x\n",
        content_hash=hash_bytes(b"x\n")))
    await sam.receive()
    assert sam.read("app.py") == b"x\n"


async def test_settings_synced_by_an_older_relay_are_forgotten_not_deleted_for_everyone(world):
    server, alex, _ = world
    (alex.root / ".mcp.json").write_bytes(b"{}\n")
    alex.bases.set(".mcp.json", 1, b"{}\n")  # synced before connecting became personal
    alex.restart()
    await alex.engine.startup()
    assert alex.bases.get(".mcp.json") is None and alex.read(".mcp.json") == b"{}\n"  # the file stays
    await alex.delete(".mcp.json")
    await alex.settle()
    assert server.publishes == []  # deleting your own copy never deletes anyone else's


async def test_conflict_markers_are_never_published(world):
    server, alex, _ = world
    await alex.save("app.py", b"<<<<<<< mine\na\n=======\nb\n>>>>>>> theirs\n")
    await alex.settle()
    assert server.publishes == [] and "conflict markers" in alex.notes[0]


# --- A teammate's change ---

async def test_teammates_change_is_written(world):
    _, alex, sam = world
    await synced(world, "app.py", b"x = 1\n")
    assert sam.read("app.py") == b"x = 1\n"
    assert sam.bases.get("app.py").version == 1


async def test_writing_it_is_not_echoed_back(world):
    server, alex, sam = world
    await synced(world, "app.py", b"x = 1\n")
    await sam.notice("app.py")  # the watcher sees the engine's write: the loop guard skips it
    await sam.settle()
    assert len(server.publishes) == 1


async def test_our_own_change_pushed_back_is_skipped(world):
    server, alex, _ = world
    await alex.save("app.py", b"x = 1\n")
    await alex.settle()
    await alex.receive()  # the server's broadcast of Alex's own change
    assert alex.read("app.py") == b"x = 1\n" and len(server.publishes) == 1


async def test_windows_line_endings_are_kept_when_writing(world):
    _, alex, sam = world
    await synced(world, "app.py", b"a\n")
    (sam.root / "app.py").write_bytes(b"a\r\n")  # Sam's editor uses Windows endings
    await alex.save("app.py", b"a\nb\n")
    await alex.settle()
    await sam.receive()
    assert sam.read("app.py") == b"a\r\nb\r\n"


async def test_your_edits_and_theirs_on_different_lines_both_survive(world):
    server, alex, sam = world
    await synced(world, "app.py", b"one\ntwo\nthree\nfour\nfive\n")
    await alex.save("app.py", b"ONE\ntwo\nthree\nfour\nfive\n")
    await alex.settle()  # Alex publishes first
    await sam.save("app.py", b"one\ntwo\nthree\nfour\nFIVE\n")  # Sam edits before hearing about it
    await sam.receive()  # Alex's change arrives while Sam has unpublished edits
    assert server.current("app.py") == b"ONE\ntwo\nthree\nfour\nFIVE\n"
    assert sam.read("app.py") == b"ONE\ntwo\nthree\nfour\nFIVE\n"
    await alex.receive()
    assert alex.read("app.py") == b"ONE\ntwo\nthree\nfour\nFIVE\n"


async def test_deletes_sync(world):
    server, alex, sam = world
    await synced(world, "old.py", b"x\n")
    await alex.delete("old.py")
    await alex.settle()
    await sam.receive()
    assert server.current("old.py") is None and sam.read("old.py") is None
    assert sam.bases.get("old.py") is None


async def test_deleting_a_never_synced_file_publishes_nothing(world):
    server, alex, _ = world
    (alex.root / "scratch.py").write_bytes(b"x")
    await alex.delete("scratch.py")
    await alex.settle()
    assert server.publishes == []


# --- Conflicts ---

async def make_conflict(world):
    server, alex, sam = world
    await synced(world, "app.py", b"name = 'x'\n")
    await alex.save("app.py", b"name = 'alex'\n")
    await alex.settle()
    await sam.save("app.py", b"name = 'sam'\n")
    await sam.receive()  # Sam has edits on the same line: the server says Conflict
    return server, alex, sam


async def test_same_line_edits_hold_the_file(world):
    server, alex, sam = await make_conflict(world)
    assert sam.engine.held == ["app.py"]
    assert sam.read("app.py") == b"name = 'sam'\n"  # untouched, no markers
    assert server.current("app.py") == b"name = 'alex'\n"  # first to arrive stays live
    assert "both changed" in sam.notes[-1]


async def test_saves_to_a_held_file_stay_local(world):
    server, alex, sam = await make_conflict(world)
    count = len(server.publishes)
    await sam.save("app.py", b"name = 'sam2'\n")
    await sam.settle()
    assert len(server.publishes) == count


async def test_other_files_keep_syncing_while_one_is_held(world):
    server, alex, sam = await make_conflict(world)
    await sam.save("other.py", b"y\n")
    await sam.settle()
    assert server.current("other.py") == b"y\n"


async def test_resolving_theirs_replaces_the_file(world):
    server, alex, sam = await make_conflict(world)
    conflict_id = next(iter(server.conflicts))
    server.resolve(conflict_id, "theirs", alex.person, b"name = 'alex'\n")
    await sam.receive()
    assert sam.engine.held == []
    assert sam.read("app.py") == b"name = 'alex'\n"
    assert sam.bases.get("app.py").version == server.version


async def test_resolving_mine_keeps_the_file(world):
    server, alex, sam = await make_conflict(world)
    conflict_id = next(iter(server.conflicts))
    server.resolve(conflict_id, "mine", sam.person, b"name = 'sam'\n")
    await sam.receive()
    await alex.receive()
    assert sam.read("app.py") == b"name = 'sam'\n" and sam.engine.held == []
    assert alex.read("app.py") == b"name = 'sam'\n"


async def test_edits_made_while_held_are_backed_up(world):
    server, alex, sam = await make_conflict(world)
    await sam.save("app.py", b"name = 'sam, edited while held'\n")
    conflict_id = next(iter(server.conflicts))
    server.resolve(conflict_id, "theirs", alex.person, b"name = 'alex'\n")
    await sam.receive()
    assert sam.read("app.py") == b"name = 'alex'\n"
    backups = list((sam.root / ".relay" / "backups").iterdir())
    assert len(backups) == 1 and backups[0].read_bytes() == b"name = 'sam, edited while held'\n"
    assert "saved in" in sam.notes[-1]


async def test_held_files_survive_a_restart(world):
    server, alex, sam = await make_conflict(world)
    sam.restart()
    assert sam.engine.held == ["app.py"]


# --- Conflicts decided while a laptop was offline ---

def decide(server, choice, by, content):
    server.resolve(next(iter(server.conflicts)), choice, by.person, content)


def miss_events(laptop):
    """Everything announced so far never reaches this laptop."""
    laptop.delivered = len(laptop.server.events)


@pytest.mark.parametrize("choice, content", [
    ("mine", b"name = 'sam'\n"), ("theirs", b"name = 'alex'\n"), ("combined", b"name = 'both'\n")])
async def test_reconnecting_finds_a_missed_decision(world, choice, content):
    server, alex, sam = await make_conflict(world)
    decide(server, choice, alex, content)
    miss_events(sam)
    await sam.engine.handle(Reconnected())
    assert sam.engine.held == [] and sam.read("app.py") == content
    await sam.save("app.py", b"name = 'next'\n")  # and the file really syncs again
    await sam.settle()
    assert server.current("app.py") == b"name = 'next'\n"


async def test_restarting_finds_a_missed_decision(world):
    server, alex, sam = await make_conflict(world)
    decide(server, "theirs", alex, b"name = 'alex'\n")
    sam.restart()
    await sam.engine.startup()
    assert sam.engine.held == [] and sam.read("app.py") == b"name = 'alex'\n"


async def test_an_undecided_conflict_stays_held(world):
    server, _, sam = await make_conflict(world)
    await sam.engine.handle(Reconnected())
    assert sam.engine.held == ["app.py"] and sam.read("app.py") == b"name = 'sam'\n"


async def test_a_missed_announcement_is_found_while_online(world):
    server, alex, sam = await make_conflict(world)
    decide(server, "theirs", alex, b"name = 'alex'\n")
    miss_events(sam)
    sam.clock.advance(HELD_CHECK - 5)
    await sam.engine.handle(Tick())
    assert server.asked == 0 and sam.engine.held == ["app.py"]
    sam.clock.advance(5)
    await sam.engine.handle(Tick())
    assert sam.engine.held == []
    await sam.engine.handle(Tick())
    assert server.asked == 1  # nothing held any more, so it stops asking


async def test_asking_while_offline_waits_for_the_next_check(world):
    server, alex, sam = await make_conflict(world)
    decide(server, "theirs", alex, b"name = 'alex'\n")
    miss_events(sam)
    server.offline = True
    sam.clock.advance(HELD_CHECK)
    await sam.engine.handle(Tick())
    assert sam.engine.held == ["app.py"]
    server.offline = False
    sam.clock.advance(HELD_CHECK)
    await sam.engine.handle(Tick())
    assert sam.engine.held == [] and sam.read("app.py") == b"name = 'alex'\n"


async def test_edits_made_offline_are_backed_up(world):
    server, alex, sam = await make_conflict(world)
    decide(server, "theirs", alex, b"name = 'alex'\n")
    await sam.save("app.py", b"name = 'sam, offline'\n")
    miss_events(sam)
    await sam.engine.handle(Reconnected())
    assert sam.read("app.py") == b"name = 'alex'\n"
    [backup] = (sam.root / ".relay" / "backups").iterdir()
    assert backup.read_bytes() == b"name = 'sam, offline'\n"


async def test_deleting_a_held_file_does_not_block_the_decision(world):
    server, alex, sam = await make_conflict(world)
    (sam.root / "app.py").unlink()
    decide(server, "theirs", alex, b"name = 'alex'\n")
    await sam.receive()
    assert sam.engine.held == [] and sam.read("app.py") == b"name = 'alex'\n"


@pytest.mark.parametrize("newer_first", [True, False])
async def test_changes_after_the_decision_arrive_too(world, newer_first):
    server, alex, sam = await make_conflict(world)
    decide(server, "theirs", alex, b"name = 'alex'\n")
    await alex.receive()
    await alex.save("app.py", b"name = 'newer'\n")
    await alex.settle()
    if newer_first:  # Sam sees the newer change while the file is still held, so it's skipped at first
        await sam.engine.handle(server.events[-1])
    miss_events(sam)
    await sam.engine.handle(Reconnected())
    assert sam.engine.held == [] and sam.read("app.py") == b"name = 'newer'\n"


async def test_old_news_about_another_conflict_is_ignored(world):
    server, alex, sam = await make_conflict(world)
    decide(server, "theirs", alex, b"name = 'alex'\n")
    old = server.events[-1]
    await sam.receive()
    await alex.receive()
    await alex.save("app.py", b"name = 'alex2'\n")
    await alex.settle()
    await sam.save("app.py", b"name = 'sam2'\n")
    await sam.settle()
    assert sam.engine.held == ["app.py"]  # a second conflict
    await sam.engine.handle(old)
    assert sam.engine.held == ["app.py"] and sam.read("app.py") == b"name = 'sam2'\n"


async def third_laptop_held(world, tmp_path, data=b"name = 'kim'\n"):
    """Kim edits a file that Alex and Sam already have a conflict in."""
    server, alex, sam = await make_conflict(world)
    kim = Laptop(tmp_path / "kim", server, "Kim", alex.clock)
    await kim.engine.startup()
    miss_events(kim)
    await kim.save("app.py", data)
    await kim.settle()
    assert kim.engine.held == ["app.py"]
    return server, alex, sam, kim


@pytest.mark.parametrize("missed", [True, False])
@pytest.mark.parametrize("choice, content", [("mine", b"name = 'sam'\n"), ("combined", b"name = 'both'\n")])
async def test_a_third_persons_edits_never_overwrite_the_decision(world, tmp_path, choice, content, missed):
    server, alex, _, kim = await third_laptop_held(world, tmp_path)
    decide(server, choice, alex, content)
    if missed:
        miss_events(kim)
        await kim.engine.handle(Reconnected())
    else:
        await kim.receive()
    assert server.current("app.py") == content
    assert kim.read("app.py") == b"name = 'kim'\n"  # Kim's work is kept: it's a conflict of its own now
    assert kim.engine.held == ["app.py"]


async def test_a_third_persons_other_edits_merge_after_the_decision(world, tmp_path):
    server, alex, sam = world
    base = b"name = 'x'\n2\n3\n4\n5\n"
    await synced(world, "app.py", base)
    await alex.save("app.py", base.replace(b"x", b"alex"))
    await alex.settle()
    await sam.save("app.py", base.replace(b"x", b"sam"))
    await sam.receive()
    kim = Laptop(tmp_path / "kim", server, "Kim", alex.clock)
    await kim.engine.startup()
    miss_events(kim)
    await kim.save("app.py", kim.read("app.py").replace(b"5", b"FIVE"))
    await kim.settle()
    decide(server, "mine", alex, base.replace(b"x", b"sam"))
    await kim.receive()
    expected = base.replace(b"x", b"sam").replace(b"5", b"FIVE")
    assert kim.engine.held == [] and kim.read("app.py") == expected == server.current("app.py")


async def test_a_third_person_who_undoes_their_edit_gets_the_decision(world, tmp_path):
    server, alex, _, kim = await third_laptop_held(world, tmp_path)
    await kim.save("app.py", b"name = 'alex'\n")  # back to what main had
    decide(server, "mine", alex, b"name = 'sam'\n")
    await kim.engine.handle(server.events[-2])  # the change itself, skipped while held
    await kim.receive()
    assert kim.engine.held == [] and kim.read("app.py") == b"name = 'sam'\n"


async def test_a_third_person_is_told_once_while_it_stays_held(world, tmp_path):
    *_, kim = await third_laptop_held(world, tmp_path)
    for _ in range(3):
        kim.clock.advance(HELD_CHECK)
        await kim.engine.handle(Tick())
    assert kim.engine.held == ["app.py"] and len(kim.notes) == 1


async def test_catching_up_asks_until_there_is_nothing_left(world):
    server, alex, sam = world
    for i in range(7):
        await alex.save(f"f{i}.py", b"x\n")
    await alex.settle()
    server.page = 2
    await sam.engine.handle(Reconnected())
    assert [sam.read(f"f{i}.py") for i in range(7)] == [b"x\n"] * 7


# --- The server's other answers ---

async def test_save_during_a_publish_is_never_overwritten(world):
    server, alex, sam = world
    await synced(world, "app.py", b"1\n2\n3\n4\n5\n")
    await sam.save("app.py", b"1\n2\n3\n4\nFIVE\n")
    await sam.settle()  # Sam's change is main now
    await alex.save("app.py", b"ONE\n2\n3\n4\n5\n")
    # While Alex's publish is on its way, Alex keeps typing right next to his first edit.
    server.during_publish = lambda: (alex.root / "app.py").write_bytes(b"ONE\nTWO\n3\n4\n5\n")
    await alex.settle()
    # Not overwritten: his newest edit (TWO) is kept, with Sam's change merged in.
    assert alex.read("app.py") == b"ONE\nTWO\n3\n4\nFIVE\n"
    assert alex.engine.pending == ["app.py"]  # TWO isn't on the server yet
    await alex.settle()
    assert server.current("app.py") == b"ONE\nTWO\n3\n4\nFIVE\n"  # every edit made it, no conflict
    assert alex.engine.held == []


async def test_a_failure_is_told_once_and_not_retried(world):
    server, alex, _ = world
    server.fail_next = Failed(reason="not_allowed", retryable=False, message="You're a Viewer.")
    await alex.save("app.py", b"x\n")
    await alex.settle()
    assert alex.notes == ["You're a Viewer."] and alex.engine.unsent == []


async def test_a_server_error_is_retried_later(world):
    server, alex, _ = world
    server.fail_next = Failed(reason="server_error", retryable=True, message="Oops.")
    await alex.save("app.py", b"x\n")
    await alex.settle()
    assert alex.engine.unsent == ["app.py"]
    await alex.engine.handle(Reconnected())
    assert server.current("app.py") == b"x\n" and alex.engine.unsent == []


# --- Offline ---

async def test_offline_saves_are_sent_on_reconnect(world):
    server, alex, sam = world
    server.offline = True
    await alex.save("app.py", b"x\n")
    await alex.settle()
    assert alex.engine.unsent == ["app.py"]
    server.offline = False
    await alex.engine.handle(Reconnected())
    await sam.receive()
    assert sam.read("app.py") == b"x\n"


async def test_a_retry_reuses_the_request_id(world):
    server, alex, _ = world
    server.lose_next_reply = True  # the server merges it, but the answer is lost on the way back
    await alex.save("app.py", b"x\n")
    await alex.settle()
    assert alex.engine.unsent == ["app.py"] and server.version == 1
    await alex.engine.handle(Reconnected())  # the retry
    assert [p.request_id for p in server.publishes][0] == server.publishes[1].request_id
    assert server.version == 1  # the server gave its first answer again: no second version
    assert alex.engine.unsent == [] and alex.bases.get("app.py").version == 1


async def test_a_retry_after_more_edits_is_a_new_request(world):
    server, alex, _ = world
    server.offline = True
    await alex.save("app.py", b"x\n")
    await alex.settle()
    server.offline = False
    await alex.save("app.py", b"y\n")
    await alex.settle()
    assert server.current("app.py") == b"y\n"


async def test_unsent_survives_a_restart(world):
    server, alex, _ = world
    server.offline = True
    await alex.save("app.py", b"x\n")
    await alex.settle()
    alex.restart()
    assert alex.engine.unsent == ["app.py"]


async def test_missed_changes_are_caught_up(world):
    server, alex, sam = world
    await alex.save("a.py", b"a\n")
    await alex.settle()
    await alex.save("b.py", b"b\n")
    await alex.settle()
    await sam.engine.handle(Reconnected())  # Sam missed both pushes
    assert sam.read("a.py") == b"a\n" and sam.read("b.py") == b"b\n"


async def test_a_failed_fetch_is_retried_by_catch_up(world):
    server, alex, sam = world
    await alex.save("a.py", b"a\n")
    await alex.settle()
    server.offline = True
    await sam.receive()  # the push arrives, but fetching the content fails
    assert sam.read("a.py") is None
    server.offline = False
    await sam.engine.handle(Reconnected())
    assert sam.read("a.py") == b"a\n"


# --- Startup ---

async def test_startup_publishes_edits_made_while_stopped(world):
    server, alex, _ = world
    await synced(world, "app.py", b"x = 1\n")
    (alex.root / "app.py").write_bytes(b"x = 2\n")  # edited while the daemon was off
    (alex.root / "new.py").write_bytes(b"new\n")
    alex.restart()
    await alex.engine.startup()
    await alex.settle()
    assert server.current("app.py") == b"x = 2\n" and server.current("new.py") == b"new\n"


async def test_startup_catches_up_before_publishing(world):
    server, alex, sam = world
    await synced(world, "app.py", b"one\ntwo\nthree\n")
    await alex.save("app.py", b"ONE\ntwo\nthree\n")
    await alex.settle()  # Sam's daemon is off and misses this
    (sam.root / "app.py").write_bytes(b"one\ntwo\nTHREE\n")  # a separate line (adjacent edits conflict by design)
    sam.restart()
    await sam.engine.startup()
    await sam.settle()
    assert server.current("app.py") == b"ONE\ntwo\nTHREE\n" and sam.read("app.py") == b"ONE\ntwo\nTHREE\n"


# --- The worker loop ---

async def test_stop_publishes_whats_pending(world):
    server, alex, _ = world
    await alex.save("app.py", b"x\n")
    await alex.engine.handle(Stop())
    assert server.current("app.py") == b"x\n"


async def test_run_handles_events_in_order(world):
    server, alex, _ = world
    (alex.root / "app.py").write_bytes(b"x\n")
    alex.engine.submit(alex.watcher.check("app.py"))
    alex.engine.submit(Stop())
    await asyncio.wait_for(alex.engine.run(), 5)
    assert server.current("app.py") == b"x\n"


async def test_one_bad_event_does_not_stop_syncing(world):
    server, alex, _ = world
    await alex.engine.handle("not an event")  # ignored
    await alex.save("app.py", b"x\n")
    await alex.settle()
    assert server.current("app.py") == b"x\n"


# --- Helpers ---

def test_stored_form():
    assert stored_form(b"a\r\nb") == b"a\nb"
    assert stored_form(b"\x00\r\n") == b"\x00\r\n"  # binary: as-is
    assert stored_form(b"\xff\r\n") == b"\xff\r\n"  # not UTF-8: as-is


def test_conflict_markers():
    assert has_conflict_markers(b"<<<<<<< mine\na\n=======\nb\n>>>>>>> theirs\n")
    assert not has_conflict_markers(b"x = '=======' \n")
