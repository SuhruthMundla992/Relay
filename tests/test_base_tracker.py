"""Tests for relay_cli/base_tracker.py. See planning/plan/tests/test_base_tracker.md."""

import pytest

from relay_cli.base_tracker import BaseTracker
from relay_core.hashing import hash_bytes

V1 = b"x = 1\n"
V2 = b"x = 2\n"


class FakeServer:
    """Stands in for fetching content by hash, and counts the calls."""

    def __init__(self, *blobs, wrong=False):
        self.blobs = {hash_bytes(b): b for b in blobs}
        self.calls = 0
        self.wrong = wrong

    def __call__(self, content_hash):
        self.calls += 1
        return b"something else" if self.wrong else self.blobs[content_hash]


def cache_dir(root):
    return root / ".relay" / "bases"


# --- get / set ---

def test_never_synced_file_has_no_base(tmp_path):
    assert BaseTracker(tmp_path).get("app.py") is None


def test_set_then_get(tmp_path):
    tracker = BaseTracker(tmp_path)
    returned = tracker.set("app.py", 17, V1)
    base = tracker.get("app.py")
    assert base.version == 17 and base.hash == hash_bytes(V1) == returned


def test_survives_a_restart(tmp_path):
    BaseTracker(tmp_path).set("app.py", 17, V1)
    again = BaseTracker(tmp_path)  # a new daemon reading .relay/bases.json
    assert again.get("app.py").version == 17
    assert again.content("app.py") == V1


def test_set_overwrites_state_not_history(tmp_path):
    tracker = BaseTracker(tmp_path)
    tracker.set("app.py", 17, V1)
    tracker.set("app.py", 18, V2)
    assert tracker.get("app.py").version == 18
    assert tracker.paths() == ["app.py"]


def test_windows_paths(tmp_path):
    tracker = BaseTracker(tmp_path)
    tracker.set("src\\app.py", 1, V1)
    assert tracker.get("src/app.py").version == 1


# --- content and the cache ---

def test_content_comes_from_the_cache(tmp_path):
    server = FakeServer(V1)
    tracker = BaseTracker(tmp_path, fetch=server)
    tracker.set("app.py", 1, V1)
    assert tracker.content("app.py") == V1
    assert server.calls == 0


def test_missing_cache_is_fetched_once_then_cached(tmp_path):
    server = FakeServer(V1)
    tracker = BaseTracker(tmp_path, fetch=server)
    tracker.set("logo.png", 1, V1, keep_content=False)  # binary: only the hash kept
    assert tracker.content("logo.png") == V1
    assert tracker.content("logo.png") == V1
    assert server.calls == 1


def test_wrong_content_from_the_server_is_refused(tmp_path):
    tracker = BaseTracker(tmp_path, fetch=FakeServer(V1, wrong=True))
    tracker.set("app.py", 1, V1, keep_content=False)
    with pytest.raises(ValueError):
        tracker.content("app.py")


def test_damaged_cache_is_fetched_again(tmp_path):
    server = FakeServer(V1)
    tracker = BaseTracker(tmp_path, fetch=server)
    tracker.set("app.py", 1, V1)
    (cache_dir(tmp_path) / hash_bytes(V1)).write_bytes(b"garbage")
    assert tracker.content("app.py") == V1
    assert server.calls == 1


def test_no_cache_and_no_server(tmp_path):
    tracker = BaseTracker(tmp_path)
    tracker.set("app.py", 1, V1, keep_content=False)
    with pytest.raises(LookupError):
        tracker.content("app.py")


def test_content_of_a_file_with_no_base(tmp_path):
    with pytest.raises(KeyError):
        BaseTracker(tmp_path).content("app.py")


def test_old_content_is_pruned(tmp_path):
    tracker = BaseTracker(tmp_path)
    tracker.set("app.py", 1, V1)
    tracker.set("app.py", 2, V2)
    assert [p.name for p in cache_dir(tmp_path).iterdir()] == [hash_bytes(V2)]


def test_identical_files_share_one_cached_copy(tmp_path):
    tracker = BaseTracker(tmp_path)
    tracker.set("a.py", 1, V1)
    tracker.set("b.py", 1, V1)
    tracker.set("a.py", 2, V2)  # b.py still needs V1, so it stays
    assert {p.name for p in cache_dir(tmp_path).iterdir()} == {hash_bytes(V1), hash_bytes(V2)}


def test_remove(tmp_path):
    tracker = BaseTracker(tmp_path)
    tracker.set("old.py", 1, V1)
    tracker.remove("old.py")
    assert tracker.get("old.py") is None
    assert list(cache_dir(tmp_path).iterdir()) == []
    assert BaseTracker(tmp_path).get("old.py") is None  # saved, too
    tracker.remove("old.py")  # removing twice is fine


# --- startup scan ---

def test_scan_finds_new_changed_and_deleted(tmp_path):
    tracker = BaseTracker(tmp_path)
    tracker.set("same.py", 1, V1)
    tracker.set("edited.py", 1, V1)
    tracker.set("gone.py", 1, V1)
    result = tracker.scan({
        "same.py": hash_bytes(V1),
        "edited.py": hash_bytes(V2),
        "brand_new.py": hash_bytes(V1),
    })
    assert result.new == ["brand_new.py"]
    assert result.changed == ["edited.py"]
    assert result.deleted == ["gone.py"]


def test_scan_after_state_was_lost(tmp_path):
    # bases.json damaged and started fresh: every file looks new, nothing is lost.
    result = BaseTracker(tmp_path).scan({"a.py": "h1", "b.py": "h2"})
    assert result.new == ["a.py", "b.py"] and result.changed == [] and result.deleted == []


def test_scan_handles_windows_paths(tmp_path):
    tracker = BaseTracker(tmp_path)
    tracker.set("src/app.py", 1, V1)
    assert tracker.scan({"src\\app.py": hash_bytes(V1)}).changed == []
