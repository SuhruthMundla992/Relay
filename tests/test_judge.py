"""Tests for judge() and valid_path() in relay_server/sync.py. No database. See planning/plan/tests/test_judge.md."""

import pytest

from relay_server.sync import Accept, Clash, judge, valid_path

BASE = b"one\ntwo\nthree\nfour\nfive\n"


def test_edits_to_different_lines_merge():
    mine = BASE.replace(b"one", b"ONE")
    theirs = BASE.replace(b"five", b"FIVE")
    assert judge(BASE, mine, theirs) == Accept(b"ONE\ntwo\nthree\nfour\nFIVE\n", merged=True)


def test_edits_to_the_same_line_clash():
    verdict = judge(BASE, BASE.replace(b"three", b"mine"), BASE.replace(b"three", b"theirs"))
    assert isinstance(verdict, Clash) and len(verdict.regions) == 1
    assert "mine" in verdict.regions[0].mine and "theirs" in verdict.regions[0].theirs


@pytest.mark.parametrize("base, both", [(BASE, b"same\n"), (BASE, None), (None, b"new\n"), (None, None)])
def test_the_same_result_is_accepted(base, both):
    assert judge(base, both, both) == Accept(both, merged=False)


def test_a_new_file_is_accepted():
    assert judge(None, b"new\n", None) == Accept(b"new\n", merged=False)


@pytest.mark.parametrize("base, mine, theirs", [
    (BASE, None, b"edited\n"),  # you deleted it, they edited it
    (BASE, b"edited\n", None),  # you edited it, they deleted it
    (None, b"mine\n", b"theirs\n"),  # both made a new file
    (b"\x00a", b"\x00b", b"\x00c"),  # binary
    (b"\xff", b"\xfea", b"\xfeb"),  # not UTF-8
])
def test_what_cannot_be_merged_clashes(base, mine, theirs):
    verdict = judge(base, mine, theirs)
    assert isinstance(verdict, Clash) and len(verdict.regions) == 1


def test_a_late_null_byte_never_reaches_the_conflict_record():
    # Postgres can't store \x00 in text, so a region must not contain it.
    late = b"".join(b"line %d\n" % i for i in range(5_000))
    verdict = judge(late + b"x\x00\n", late + b"y\x00\n", late + b"z\x00\n")
    assert isinstance(verdict, Clash)
    for r in verdict.regions:
        assert "\x00" not in r.base + r.mine + r.theirs


@pytest.mark.parametrize("path", ["a.py", "src/app.py", "a b/c.txt", "é.md", ".env.example", ".gitignore",
                                  ".github/workflows/ci.yml", "a.git/x", "git/x"])
def test_good_paths(path):
    assert valid_path(path)


@pytest.mark.parametrize("path", [
    "", "/etc/passwd", "../x", "a/../b", "a//b", "./a", "a/", "a\\b", "C:/x", ".relay/x", ".git/config",
    "a\x00b", "a\nb", "a" * 1025,
    # Windows reads these as .git or .relay: a hook planted there runs on a teammate's computer
    ".GIT/hooks/pre-commit", ".git./hooks/pre-commit", ".git /config", ".Relay/x", "src/.git/config",
    "GIT~1/config", ".git",
])
def test_bad_paths(path):
    assert not valid_path(path)
