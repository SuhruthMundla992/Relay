"""Tests for relay_cli/files.py. See planning/plan/tests/test_files.md.

`tmp_path` is a pytest feature: a fresh empty folder for each test, deleted afterwards.
`monkeypatch` temporarily swaps out a function (here, os.replace) to fake a failure.
"""

import os

import pytest

from relay_cli import files
from relay_cli.files import encode_for_disk, project_path, write_atomic


def save(root, rel, text):
    target = project_path(root, rel)
    write_atomic(root, target, encode_for_disk(target, text))
    return target


def test_creates_a_new_file_and_its_folders(tmp_path):
    target = save(tmp_path, "src/api/app.py", "x = 1\n")
    assert target.read_bytes() == b"x = 1\n"


def test_replaces_the_whole_file(tmp_path):
    save(tmp_path, "app.py", "old line 1\nold line 2\n")
    target = save(tmp_path, "app.py", "new\n")
    assert target.read_bytes() == b"new\n"


def test_keeps_windows_line_endings(tmp_path):
    (tmp_path / "app.py").write_bytes(b"a\r\nb\r\n")
    target = save(tmp_path, "app.py", "a\nB\n")
    assert target.read_bytes() == b"a\r\nB\r\n"


def test_keeps_unix_line_endings_even_on_windows(tmp_path):
    (tmp_path / "app.py").write_bytes(b"a\nb\n")
    target = save(tmp_path, "app.py", "a\nB\n")
    assert target.read_bytes() == b"a\nB\n"  # no sneaky \r\n added


def test_new_files_use_unix_line_endings(tmp_path):
    target = save(tmp_path, "new.py", "a\r\nb\r\n")
    assert target.read_bytes() == b"a\nb\n"


def test_non_english_text_round_trips(tmp_path):
    target = save(tmp_path, "msg.py", 'greeting = "héllo 👋"\n')
    assert target.read_text(encoding="utf-8") == 'greeting = "héllo 👋"\n'


def test_no_temp_files_left_behind(tmp_path):
    save(tmp_path, "app.py", "x\n")
    assert list((tmp_path / ".relay" / "tmp").iterdir()) == []


@pytest.mark.parametrize("bad", ["../outside.py", "src/../../outside.py", ".relay/state.json", ".",
                                 ".git/hooks/pre-commit", ".GIT/hooks/pre-commit", ".git./hooks/pre-commit",
                                 ".claude/settings.json.", ".mcp.json ", ".Cursor/hooks.json", ".env", ".ENV."])
def test_refuses_paths_outside_the_project(tmp_path, bad):
    with pytest.raises(ValueError):
        project_path(tmp_path, bad)


def test_refuses_absolute_paths(tmp_path):
    elsewhere = tmp_path.parent / "elsewhere.py"
    with pytest.raises(ValueError):
        project_path(tmp_path / "project", str(elsewhere))


def test_retries_when_the_file_is_briefly_locked(tmp_path, monkeypatch):
    real_replace = os.replace
    calls = {"n": 0}

    def locked_twice(src, dst):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError("file is in use")
        real_replace(src, dst)

    monkeypatch.setattr(files.os, "replace", locked_twice)
    target = save(tmp_path, "app.py", "x\n")
    assert target.read_bytes() == b"x\n"
    assert calls["n"] == 3


def test_gives_up_if_always_locked_and_keeps_the_old_file(tmp_path, monkeypatch):
    target = save(tmp_path, "app.py", "old\n")

    def always_locked(src, dst):
        raise PermissionError("file is in use")

    monkeypatch.setattr(files.os, "replace", always_locked)
    monkeypatch.setattr(files.time, "sleep", lambda s: None)  # don't actually wait
    with pytest.raises(PermissionError):
        save(tmp_path, "app.py", "new\n")
    assert target.read_bytes() == b"old\n"  # untouched
    assert list((tmp_path / ".relay" / "tmp").iterdir()) == []  # temp cleaned up
