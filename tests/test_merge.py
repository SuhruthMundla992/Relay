"""Tests for relay_core/merge.py. See test_merge.md."""

from relay_core.merge import merge

BASE = "a\nb\nc\nd\ne\n"


def test_nobody_changed_anything():
    r = merge(BASE, BASE, BASE)
    assert r.clean and r.text == BASE


def test_only_i_changed_it():
    mine = "a\nB\nc\nd\ne\n"
    assert merge(BASE, mine, BASE).text == mine


def test_only_they_changed_it():
    theirs = "a\nb\nc\nD\ne\n"
    assert merge(BASE, BASE, theirs).text == theirs


def test_same_change_on_both_sides():
    both = "a\nB\nc\nd\ne\n"
    r = merge(BASE, both, both)
    assert r.clean and r.text == both


def test_different_lines_merge_cleanly():
    mine = "a\nB\nc\nd\ne\n"
    theirs = "a\nb\nc\nD\ne\n"
    r = merge(BASE, mine, theirs)
    assert r.clean
    assert r.text == "a\nB\nc\nD\ne\n"


def test_same_line_changed_differently_is_a_conflict():
    mine = "a\nb\nMINE\nd\ne\n"
    theirs = "a\nb\nTHEIRS\nd\ne\n"
    r = merge(BASE, mine, theirs)
    assert not r.clean
    [c] = r.conflicts
    assert (c.base, c.mine, c.theirs) == ("c\n", "MINE\n", "THEIRS\n")
    assert c.line == 3
    assert r.text == (
        "a\nb\n"
        "<<<<<<< mine\nMINE\n"
        "||||||| base\nc\n"
        "=======\nTHEIRS\n"
        ">>>>>>> theirs\n"
        "d\ne\n"
    )


def test_neighbouring_lines_are_a_conflict():
    # Like git: edits on touching lines may depend on each other.
    mine = "a\nB\nc\nd\ne\n"
    theirs = "a\nb\nC\nd\ne\n"
    assert not merge(BASE, mine, theirs).clean


def test_edits_at_start_and_end():
    mine = "A\nb\nc\nd\ne\n"
    theirs = "a\nb\nc\nd\nE\n"
    r = merge(BASE, mine, theirs)
    assert r.clean and r.text == "A\nb\nc\nd\nE\n"


def test_both_append_at_end_is_a_conflict():
    # Order is ambiguous, so the merge won't guess. See merge.md.
    r = merge(BASE, BASE + "mine()\n", BASE + "theirs()\n")
    assert not r.clean


def test_both_append_the_same_thing():
    r = merge(BASE, BASE + "x\n", BASE + "x\n")
    assert r.clean and r.text == BASE + "x\n"


def test_delete_vs_edit_is_a_conflict():
    mine = "a\nb\nd\ne\n"  # deleted c
    theirs = "a\nb\nC\nd\ne\n"  # edited c
    assert not merge(BASE, mine, theirs).clean


def test_both_delete_the_same_line():
    gone = "a\nb\nd\ne\n"
    r = merge(BASE, gone, gone)
    assert r.clean and r.text == gone


def test_windows_line_endings_are_not_a_change():
    mine_windows = BASE.replace("\n", "\r\n")
    theirs = "a\nb\nc\nD\ne\n"
    r = merge(BASE, mine_windows, theirs)
    assert r.clean and r.text == theirs


def test_empty_base_both_create_differently():
    assert not merge("", "x = 1\n", "y = 2\n").clean


def test_empty_files():
    assert merge("", "", "").text == ""


def test_no_newline_at_end_of_file():
    base = "a\nb\nc"
    mine = "A\nb\nc"
    theirs = "a\nb\nc\n"  # they added the final newline
    r = merge(base, mine, theirs)
    assert r.clean and r.text == "A\nb\nc\n"


def test_conflict_markers_never_glue_onto_a_line():
    r = merge("a", "mine", "theirs")
    assert not r.clean
    assert "mine\n||||||| base\na\n=======\ntheirs\n>>>>>>> theirs\n" in r.text


def test_many_separate_edits_in_a_longer_file():
    base = "".join(f"line {i}\n" for i in range(300))
    mine = base.replace("line 10\n", "MINE 10\n").replace("line 200\n", "MINE 200\n")
    theirs = base.replace("line 100\n", "THEIRS 100\n").replace("line 299\n", "THEIRS 299\n")
    r = merge(base, mine, theirs)
    assert r.clean
    for s in ("MINE 10", "MINE 200", "THEIRS 100", "THEIRS 299"):
        assert s in r.text
    assert r.text.count("\n") == 300
