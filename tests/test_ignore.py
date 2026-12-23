"""Tests for relay_core/ignore.py. See planning/plan/tests/test_ignore.md."""

import pytest

from relay_core.ignore import ASK_LINE, HARD_MAX, MERGE_LIMIT, MB, Decision, classify, load_rules, off_limits

TEXT_HEAD = b"x = 1\n"
PNG_HEAD = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


def check(path, size=100, head=TEXT_HEAD, rules=None):
    return classify(path, size, head, rules or load_rules())


# --- Ignore list ---

@pytest.mark.parametrize("path", [
    "node_modules/react/index.js",
    ".venv/lib/site.py",
    "src/__pycache__/app.cpython-312.pyc",
    "dist/bundle.js",
    "server.log",
    "logs/today.txt",
    ".DS_Store",
])
def test_defaults_are_ignored(path):
    assert check(path) == Decision.IGNORE


def test_relayignore_adds_patterns():
    rules = load_rules("secret_notes/\n*.tmp\n")
    assert check("secret_notes/a.md", rules=rules) == Decision.IGNORE
    assert check("x.tmp", rules=rules) == Decision.IGNORE
    assert check("app.py", rules=rules) == Decision.TEXT


def test_relayignore_can_unignore_a_default():
    rules = load_rules("!important.log\n")
    assert check("important.log", rules=rules) == Decision.TEXT
    assert check("other.log", rules=rules) == Decision.IGNORE


# --- Safety rules: nothing can override them ---

@pytest.mark.parametrize("path", [".relay/state.json", ".git/HEAD", "sub/.git/config"])
def test_relay_and_git_folders_always_ignored(path):
    rules = load_rules("!.relay/\n!.git/\n!.relay/state.json\n!.git/HEAD\n")
    assert check(path, rules=rules) == Decision.IGNORE


@pytest.mark.parametrize("path", [".env", ".env.local", "backend/.env.production", ".ENV"])
def test_env_files_are_secret(path):
    assert check(path) == Decision.SECRET


@pytest.mark.parametrize("path", [".mcp.json", ".claude/settings.json", ".claude/settings.local.json",
                                  ".cursor/hooks.json", ".codex/config.toml",
                                  ".gemini/settings.json", ".github/hooks/relay.json", ".\\.agents\\hooks.json",
                                  ".grok/config.toml", ".grok/hooks/relay.json",
                                  ".MCP.json", ".claude/settings.json.", ".mcp.json ", ".Claude./Settings.json"])
def test_coding_agents_settings_are_personal_and_never_sync(path):
    rules = load_rules("!.mcp.json\n!.claude/settings.json\n")  # .relayignore can't make them sync
    assert check(path, rules=rules) == Decision.IGNORE


def test_only_the_agents_own_settings_files_are_personal():
    assert check("docs/.mcp.json") == Decision.TEXT  # not where an agent reads it
    assert check(".claude/agents/reviewer.md") == Decision.TEXT  # the team's shared agent prompts still sync
    assert check(".github/workflows/tests.yml") == Decision.TEXT


@pytest.mark.parametrize("path", [".git/config", ".GIT/config", ".git./hooks/x", "a/.git/x", "GIT~1/config",
                                  ".relay/x", ".mcp.json", ".claude/settings.json.", ".env", ".ENV.", "a/.env.local"])
def test_off_limits_however_its_spelled(path):
    assert off_limits(path)


@pytest.mark.parametrize("path", [".gitignore", ".github/workflows/ci.yml", ".env.example", "docs/.mcp.json",
                                  ".claude/agents/reviewer.md", "src/app.py", "my.git.notes/x"])
def test_ordinary_files_are_not_off_limits(path):
    assert not off_limits(path)


def test_relayignore_cannot_make_env_sync():
    assert check(".env", rules=load_rules("!.env\n")) == Decision.SECRET


@pytest.mark.parametrize("path", [".env.example", ".env.sample", "api/.env.template"])
def test_env_templates_sync_normally(path):
    assert check(path) == Decision.TEXT


def test_env_is_secret_even_if_huge():
    assert check(".env", size=HARD_MAX + 1) == Decision.SECRET


# --- Text or binary ---

def test_code_is_text():
    assert check("src/app.py") == Decision.TEXT


def test_null_byte_means_binary():
    assert check("logo.png", head=PNG_HEAD) == Decision.BINARY


def test_binary_check_ignores_the_extension():
    # A .txt with a null byte is binary; a .png name with plain text is text.
    assert check("weird.txt", head=b"abc\x00def") == Decision.BINARY
    assert check("not_really.png", head=b"hello\n") == Decision.TEXT


def test_text_over_merge_limit_is_sent_whole():
    assert check("data.csv", size=MERGE_LIMIT) == Decision.TEXT
    assert check("data.csv", size=MERGE_LIMIT + 1) == Decision.BINARY


def test_empty_file_is_text():
    assert check("empty.py", size=0, head=b"") == Decision.TEXT


# --- Big files ---

def test_big_file_asks():
    assert check("demo.mp4", size=40 * MB, head=b"\x00\x00\x00 ftyp") == Decision.ASK


def test_exactly_at_ask_line_does_not_ask():
    assert check("clip.mp3", size=ASK_LINE, head=b"ID3\x00") == Decision.BINARY


def test_sync_it_answer_lets_it_through():
    rules = load_rules(allowed_large=["data/*.csv"])
    assert check("data/train.csv", size=40 * MB, rules=rules) == Decision.BINARY


def test_never_answer_ignores_it():
    rules = load_rules(never=["demo.mp4"])
    assert check("demo.mp4", size=40 * MB, head=b"\x00", rules=rules) == Decision.IGNORE


def test_over_hard_max_is_too_big_even_if_allowed():
    rules = load_rules(allowed_large=["*.mp4"])
    assert check("film.mp4", size=HARD_MAX + 1, head=b"\x00", rules=rules) == Decision.TOO_BIG


def test_ignored_wins_over_too_big():
    # A huge log is just ignored. No "too big" warning for something nobody wants.
    assert check("huge.log", size=HARD_MAX * 10) == Decision.IGNORE


# --- Paths ---

def test_windows_backslashes_work():
    assert check("node_modules\\react\\index.js") == Decision.IGNORE
    assert check("backend\\.env") == Decision.SECRET


def test_leading_dot_slash_is_fine():
    assert check("./node_modules/x.js") == Decision.IGNORE
