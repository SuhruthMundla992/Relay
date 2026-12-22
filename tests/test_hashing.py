"""Tests for relay_core/hashing.py. See planning/plan/tests/test_hashing.md."""

import pytest

from relay_core.hashing import hash_bytes


def test_same_bytes_give_the_same_marker():
    assert hash_bytes(b"x = 1\n") == hash_bytes(b"x = 1\n")


def test_one_character_changes_the_whole_marker():
    a, b = hash_bytes(b"x = 1\n"), hash_bytes(b"x = 2\n")
    assert a != b
    # Not just one character different: most of the 64 characters change.
    assert sum(ca != cb for ca, cb in zip(a, b)) > 40


def test_changing_back_gives_the_old_marker_again():
    first = hash_bytes(b"x = 1\n")
    hash_bytes(b"x = 2\n")
    assert hash_bytes(b"x = 1\n") == first


def test_marker_is_64_hex_characters():
    marker = hash_bytes(b"any file contents")
    assert len(marker) == 64
    assert all(c in "0123456789abcdef" for c in marker)


def test_matches_the_published_sha256_values():
    # Official SHA-256 test values, so we know it's the real algorithm.
    assert hash_bytes(b"") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert hash_bytes(b"abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_line_endings_count():
    # Raw bytes are hashed as-is, so \r\n and \n give different markers.
    # The loop guard relies on this: it must match exactly what was written to disk.
    assert hash_bytes(b"a\r\nb\r\n") != hash_bytes(b"a\nb\n")


def test_text_must_be_turned_into_bytes_first():
    with pytest.raises(TypeError):
        hash_bytes("x = 1\n")
