"""Sorts each file before it syncs: ignore, secret, text, binary, ask, too big. See planning/plan/relay_core/ignore.md."""

import re
from dataclasses import dataclass
from enum import Enum
from typing import Iterable

from pathspec import GitIgnoreSpec

KB = 1024
MB = 1024 * KB

MERGE_LIMIT = 1 * MB  # text bigger than this is sent whole, not merged
ASK_LINE = 10 * MB  # bigger than this: ask "Sync it?" once for the project
HARD_MAX = 50 * MB  # bigger than this: never syncs (the storage plan's per-file limit)
HEAD_SIZE = 8 * KB  # how much of the file the caller passes in as `head`


class Decision(str, Enum):
    IGNORE = "ignore"
    SECRET = "secret"
    TEXT = "text"
    BINARY = "binary"
    ASK = "ask"
    TOO_BIG = "too_big"


# Built-in .gitignore-style patterns. A project's .relayignore is added after these,
# so it can add more, or un-ignore one with "!" (except the safety rules below).
DEFAULT_PATTERNS = [
    "node_modules/",
    ".venv/",
    "venv/",
    "__pycache__/",
    "*.pyc",
    "dist/",
    "build/",
    "*.log",
    "logs/",
    ".DS_Store",
    "Thumbs.db",
]

# Folders that never sync, whatever .relayignore says.
ALWAYS_IGNORED_DIRS = {".relay", ".git"}

# Each coding agent's settings files, where Relay adds itself when you connect your agent
# (relay_cli/connect.py). They're personal: connecting your agent must never connect a
# teammate's, so they never sync, in either direction, whatever .relayignore says.
PERSONAL_FILES = frozenset({
    ".mcp.json", ".claude/settings.json",               # Claude Code (Copilot reads .mcp.json too)
    ".claude/settings.local.json",                      # Claude Code's own personal settings
    ".cursor/mcp.json", ".cursor/hooks.json",           # Cursor
    ".codex/config.toml", ".codex/hooks.json",          # Codex
    ".agents/mcp_config.json", ".agents/hooks.json",    # Antigravity
    ".gemini/settings.json",                            # Gemini CLI
    ".github/hooks/relay.json",                         # GitHub Copilot
    ".grok/config.toml", ".grok/hooks/relay.json",      # Grok Build
})

# .env files with no real values in them: these sync like any other file.
ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}


@dataclass(frozen=True)
class Rules:
    ignore: GitIgnoreSpec  # defaults + .relayignore
    allowed_large: GitIgnoreSpec  # big files the project said "Sync it" to
    never: GitIgnoreSpec  # big files the project said "Never" to


def load_rules(
    relayignore_text: str = "",
    allowed_large: Iterable[str] = (),
    never: Iterable[str] = (),
) -> Rules:
    """Build the rules from text the daemon already read. No disk access here."""
    return Rules(
        ignore=GitIgnoreSpec.from_lines(DEFAULT_PATTERNS + relayignore_text.splitlines()),
        allowed_large=GitIgnoreSpec.from_lines(list(allowed_large)),
        never=GitIgnoreSpec.from_lines(list(never)),
    )


def classify(rel_path: str, size: int, head: bytes, rules: Rules) -> Decision:
    """Decide what happens to one file.

    rel_path: path inside the project, like "src/app.py" (backslashes are fine).
    size: the file's size in bytes.
    head: the first HEAD_SIZE bytes of the file (or all of it, if it's smaller).
    """
    path = _normalize(rel_path)
    parts = path.split("/")

    # 1. Safety rules first. Nothing a user configures can change these.
    if any(disk_name(part) in ALWAYS_IGNORED_DIRS for part in parts[:-1]):
        return Decision.IGNORE
    if is_secret(parts[-1]):
        return Decision.SECRET
    if is_personal(path):
        return Decision.IGNORE

    # 2. The ignore list: defaults + .relayignore.
    if rules.ignore.match_file(path):
        return Decision.IGNORE

    # 3. Size.
    if size > HARD_MAX:
        return Decision.TOO_BIG
    if size > ASK_LINE:
        if rules.never.match_file(path):
            return Decision.IGNORE
        if not rules.allowed_large.match_file(path):
            return Decision.ASK

    # 4. Text or binary. A null byte never appears in normal text (git uses the same check).
    if b"\x00" in head[:HEAD_SIZE] or size > MERGE_LIMIT:
        return Decision.BINARY
    return Decision.TEXT


def is_text(data: bytes) -> bool:
    """Whole-content version of the TEXT rule: no null byte up front, not too big, valid UTF-8.

    Used where all the bytes are at hand: the daemon (what to normalize, how to
    write) and the server (what can be merged line by line).
    """
    if b"\x00" in data[:HEAD_SIZE] or len(data) > MERGE_LIMIT:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def is_secret(name: str) -> bool:
    """True for .env and .env.* files, except templates like .env.example."""
    name = disk_name(name)  # Windows doesn't care about case or trailing dots, so .ENV. is .env
    if name in ENV_TEMPLATES:
        return False
    return name == ".env" or name.startswith(".env.")


def is_personal(rel_path: str) -> bool:
    """One of the coding agents' settings files (PERSONAL_FILES): never synced."""
    return "/".join(disk_name(part) for part in _normalize(rel_path).split("/")) in PERSONAL_FILES


def disk_name(name: str) -> str:
    """The file or folder a name lands on, on any OS: Windows and macOS ignore case, and
    Windows drops trailing dots and spaces. So ".GIT." and ".git " both open .git."""
    return name.rstrip(". ").casefold()


def in_kept_folder(rel_path: str) -> bool:
    """True if the path reaches .git or .relay at any depth, however it's spelled.

    Also catches Windows' short names for them (".git" can also be opened as "GIT~1").
    """
    for part in _normalize(rel_path).split("/"):
        name = disk_name(part)
        if name in ALWAYS_IGNORED_DIRS or _SHORT_NAME.fullmatch(name):
            return True
    return False


def off_limits(rel_path: str) -> bool:
    """A path Relay never writes or sends, however it's spelled: inside .git or .relay, a
    coding agent's settings file, or a .env file. A teammate's change to one could run
    commands on your computer (a git hook, an agent hook), so it's refused on both ends."""
    return in_kept_folder(rel_path) or is_personal(rel_path) or is_secret(_normalize(rel_path).split("/")[-1])


_SHORT_NAME = re.compile(r"(git|relay)~\d+")


def _normalize(rel_path: str) -> str:
    """Use / on every OS and drop a leading "./"."""
    path = rel_path.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path
