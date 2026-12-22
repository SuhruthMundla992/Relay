"""Tests for relay_cli/env_share.py. See planning/plan/tests/test_env_share.md."""

from relay_cli.env_share import add_missing, blank_env, build_share

ENV = """\
# OpenAI
OPENAI_API_KEY=sk-abc123
DEBUG=1

export STRIPE_KEY = "sk_test_999"
"""


# --- Sharing with values ---

def test_with_values_sends_the_exact_bytes():
    raw = b"KEY=secret\r\nOTHER=x\r\n"  # Windows line endings stay too
    assert build_share(raw, include_values=True) == raw


# --- Sharing a blank copy ---

def test_blank_removes_every_value():
    out = blank_env(ENV)
    for secret in ("sk-abc123", "1", "sk_test_999"):
        assert secret not in out.replace("# OpenAI", "")


def test_blank_keeps_keys_comments_and_order():
    assert blank_env(ENV) == (
        "# OpenAI\n"
        "OPENAI_API_KEY=\n"
        "DEBUG=\n"
        "\n"
        'export STRIPE_KEY =\n'
    )


def test_blank_share_returns_bytes_with_no_values():
    out = build_share(ENV.encode("utf-8"), include_values=False)
    assert isinstance(out, bytes)
    assert b"sk-abc123" not in out
    assert b"OPENAI_API_KEY=" in out


def test_commented_out_old_keys_are_blanked_too():
    assert blank_env("# OLD_KEY=sk-old-but-still-real\n") == "# OLD_KEY=\n"


def test_multi_line_quoted_value_is_removed_entirely():
    text = 'PRIVATE_KEY="-----BEGIN KEY-----\nabc123\n-----END KEY-----"\nNEXT=2\n'
    assert blank_env(text) == "PRIVATE_KEY=\nNEXT=\n"


def test_lines_it_cant_understand_are_dropped():
    # Could be a value someone pasted on its own line, so don't send it.
    assert blank_env("KEY=1\nsk-stray-secret\n") == "KEY=\n"


def test_value_containing_equals_sign():
    assert blank_env("URL=postgres://u:p@h/db?a=b\n") == "URL=\n"


def test_windows_line_endings():
    assert blank_env("A=1\r\nB=2\r\n") == "A=\nB=\n"


def test_empty_file():
    assert blank_env("") == ""


# --- Receiving: add missing keys ---

def test_add_missing_keeps_my_values():
    mine = "OPENAI_API_KEY=mine\n"
    theirs = "OPENAI_API_KEY=theirs\nSTRIPE_KEY=sk_test\n"
    assert add_missing(mine, theirs) == "OPENAI_API_KEY=mine\nSTRIPE_KEY=sk_test\n"


def test_add_missing_with_nothing_new_changes_nothing():
    mine = "A=1\n# note\n"
    assert add_missing(mine, "A=2\n") == mine


def test_add_missing_from_a_blank_share():
    assert add_missing("A=1\n", "A=\nB=\n") == "A=1\nB=\n"


def test_add_missing_when_mine_has_no_final_newline():
    assert add_missing("A=1", "B=2\n") == "A=1\nB=2\n"


def test_add_missing_to_an_empty_env():
    assert add_missing("", "A=1\n") == "A=1\n"


def test_add_missing_carries_a_multi_line_value_whole():
    theirs = 'PRIVATE_KEY="line1\nline2"\n'
    assert add_missing("A=1\n", theirs) == 'A=1\nPRIVATE_KEY="line1\nline2"\n'


def test_add_missing_ignores_their_comments_and_commented_keys():
    assert add_missing("A=1\n", "# hello\n# B=old\n") == "A=1\n"
