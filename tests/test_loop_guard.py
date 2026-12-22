"""Tests for relay_cli/loop_guard.py. See planning/plan/tests/test_loop_guard.md."""

from relay_cli.loop_guard import DEFAULT_TTL, LoopGuard
from relay_core.hashing import hash_bytes

A = hash_bytes(b"x = 1\n")
B = hash_bytes(b"x = 2\n")


class FakeClock:
    """A clock the test moves by hand, so nothing has to actually wait."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make():
    clock = FakeClock()
    return LoopGuard(clock=clock), clock


def test_daemons_own_write_is_skipped():
    guard, _ = make()
    guard.expect_write("app.py", A)
    assert guard.is_own_write("app.py", A)


def test_your_save_is_not_skipped():
    guard, _ = make()
    assert not guard.is_own_write("app.py", A)


def test_you_edit_before_the_watcher_fires():
    # The daemon wrote A, but you saved B in the gap. Your edit must sync.
    guard, _ = make()
    guard.expect_write("app.py", A)
    assert not guard.is_own_write("app.py", B)


def test_note_is_used_up():
    # One write, one skipped event. A second event with the same content counts as real.
    guard, _ = make()
    guard.expect_write("app.py", A)
    assert guard.is_own_write("app.py", A)
    assert not guard.is_own_write("app.py", A)


def test_same_content_written_twice_skips_both():
    guard, _ = make()
    guard.expect_write("app.py", A)
    guard.expect_write("app.py", A)
    assert guard.is_own_write("app.py", A)
    assert guard.is_own_write("app.py", A)
    assert not guard.is_own_write("app.py", A)


def test_two_quick_writes_with_different_content():
    # The daemon writes A then B before the watcher reports either.
    guard, _ = make()
    guard.expect_write("app.py", A)
    guard.expect_write("app.py", B)
    assert guard.is_own_write("app.py", B)
    assert guard.is_own_write("app.py", A)


def test_note_expires():
    guard, clock = make()
    guard.expect_write("app.py", A)
    clock.now += DEFAULT_TTL + 0.1
    # Much later, a real edit that happens to have the same content: not blocked.
    assert not guard.is_own_write("app.py", A)


def test_note_still_works_just_before_expiry():
    guard, clock = make()
    guard.expect_write("app.py", A)
    clock.now += DEFAULT_TTL - 0.1
    assert guard.is_own_write("app.py", A)


def test_other_files_are_not_affected():
    guard, _ = make()
    guard.expect_write("app.py", A)
    assert not guard.is_own_write("other.py", A)
    assert guard.is_own_write("app.py", A)


def test_daemons_own_delete_is_skipped():
    guard, _ = make()
    guard.expect_write("old.py", None)
    assert guard.is_own_write("old.py", None)


def test_your_delete_is_not_skipped():
    guard, _ = make()
    guard.expect_write("old.py", A)  # the daemon expected a write, but you deleted it
    assert not guard.is_own_write("old.py", None)


def test_windows_and_unix_paths_are_the_same_file():
    guard, _ = make()
    guard.expect_write("src\\app.py", A)
    assert guard.is_own_write("src/app.py", A)


def test_expired_notes_are_forgotten():
    # So the dict doesn't grow forever when the watcher never fires.
    guard, clock = make()
    for i in range(100):
        guard.expect_write(f"file{i}.py", A)
    clock.now += DEFAULT_TTL + 1
    guard.expect_write("new.py", A)
    assert list(guard._expected) == ["new.py"]


def test_full_flow_with_real_bytes():
    # What sync_engine will do: hash the bytes, leave the note, write; then the watcher fires.
    guard, _ = make()
    data = b"def hello():\r\n    return 1\r\n"
    guard.expect_write("hello.py", hash_bytes(data))
    on_disk = data  # what the watcher reads back
    assert guard.is_own_write("hello.py", hash_bytes(on_disk))
