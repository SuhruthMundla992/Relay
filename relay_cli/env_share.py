"""Sharing .env on purpose: with its values, or as a blank copy. See planning/plan/relay_cli/env_share.md.

These helpers are pure (no disk, no network). The daemon reads the .env bytes,
calls build_share() after the person picks an option, and sends the result.
"""

import re
from dataclasses import dataclass

# "KEY=value", "export KEY=value", "KEY = value". Keys never contain "=".
_ASSIGN = re.compile(r"^\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_.\-]*\s*=")


@dataclass
class _Entry:
    kind: str  # "assign", "commented_assign", "comment", "blank" or "other"
    key: str | None  # the variable name, for assign / commented_assign
    lines: list[str]  # the raw lines; more than one for a multi-line quoted value


def build_share(env_bytes: bytes, include_values: bool) -> bytes:
    """The exact bytes to send when the person shares their .env.

    include_values=True: the file exactly as it is, byte for byte.
    include_values=False: a blank copy, with every value removed.
    "Don't share" means this is never called.
    """
    if include_values:
        return env_bytes
    return blank_env(env_bytes.decode("utf-8")).encode("utf-8")


def blank_env(text: str) -> str:
    """The same .env with every value removed. Keys, comments and order stay.

    "OPENAI_API_KEY=sk-abc" becomes "OPENAI_API_KEY=".
    A commented-out "# OLD_KEY=sk-old" becomes "# OLD_KEY=" (old keys are still secrets).
    Lines it can't understand are dropped, in case they hold a value.
    """
    out = []
    for entry in _entries(text):
        if entry.kind in ("assign", "commented_assign"):
            first = entry.lines[0]
            out.append(first[: first.index("=") + 1])  # everything up to and including "="
        elif entry.kind in ("comment", "blank"):
            out.extend(entry.lines)
        # "other": dropped
    return "\n".join(out) + "\n" if out else ""


def add_missing(mine: str, theirs: str) -> str:
    """Your .env, plus the variables only `theirs` has, added at the end.

    Every value you already have is kept, even if theirs is different.
    """
    have = {e.key for e in _entries(mine) if e.kind == "assign"}
    extra = []
    for entry in _entries(theirs):
        if entry.kind == "assign" and entry.key not in have:
            extra.extend(entry.lines)
            have.add(entry.key)  # only the first copy of a repeated key
    if not extra:
        return mine
    if mine and not mine.endswith("\n"):
        mine += "\n"
    return mine + "\n".join(extra) + "\n"


def _entries(text: str) -> list[_Entry]:
    """Split a .env into entries. A quoted value that spans lines is one entry."""
    entries: list[_Entry] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            entries.append(_Entry("blank", None, [line]))
        elif stripped.startswith("#"):
            rest = stripped[1:]
            if _ASSIGN.match(rest):
                entries.append(_Entry("commented_assign", _key(rest), [line]))
            else:
                entries.append(_Entry("comment", None, [line]))
        elif _ASSIGN.match(line):
            block = [line]
            quote = _open_quote(line[line.index("=") + 1 :])
            while quote and i + 1 < len(lines):  # value continues until the closing quote
                i += 1
                block.append(lines[i])
                if quote in lines[i]:
                    break
            entries.append(_Entry("assign", _key(line), block))
        else:
            entries.append(_Entry("other", None, [line]))
        i += 1
    return entries


def _key(assignment: str) -> str:
    name = assignment.split("=", 1)[0].strip()
    if name.startswith("export "):
        name = name[len("export ") :].strip()
    return name


def _open_quote(value: str) -> str | None:
    """If the value opens a quote it doesn't close on this line, return that quote."""
    value = value.strip()
    if value[:1] in ('"', "'") and value[0] not in value[1:]:
        return value[0]
    return None
