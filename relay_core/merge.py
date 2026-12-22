"""Three-way merge engine. See planning/plan/relay_core/merge.md.

merge(base, mine, theirs) combines two sets of edits made to the same starting
file (base) without losing either one. It is a pure function: no disk, no
network, so the server and the daemon can both call it.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher

# The cap on searching between one person's first and last edit, so one odd file
# can't hold everyone up. Over it, that whole stretch counts as one big edit.
MAX_LINES = 10_000
MAX_PAIRS = 1_000_000  # pairs of identical lines; huge only when a file repeats itself

# diff3-style conflict markers: mine, then the original, then theirs.
MARK_MINE = "<<<<<<< mine\n"
MARK_BASE = "||||||| base\n"
MARK_SPLIT = "=======\n"
MARK_THEIRS = ">>>>>>> theirs\n"


@dataclass(frozen=True)
class Conflict:
    """One region that both sides changed in different ways."""

    line: int  # 1-based line in the merged text where the "<<<<<<<" marker is
    base: str
    mine: str
    theirs: str


@dataclass(frozen=True)
class MergeResult:
    text: str  # always uses "\n" line endings
    conflicts: tuple[Conflict, ...] = ()

    @property
    def clean(self) -> bool:
        return not self.conflicts


@dataclass(frozen=True)
class _Hunk:
    """One block of changed lines, positioned in base line numbers."""

    start: int  # first base line replaced
    end: int  # one past the last base line replaced (start == end: an insertion)
    lines: tuple[str, ...]  # what those base lines became
    side: str  # "mine" or "theirs"


def merge(base: str, mine: str, theirs: str) -> MergeResult:
    base, mine, theirs = _normalize(base), _normalize(mine), _normalize(theirs)

    # Shortcuts. Most real saves end here.
    if mine == theirs or theirs == base:
        return MergeResult(mine)
    if mine == base:
        return MergeResult(theirs)

    b, m, t = _lines(base), _lines(mine), _lines(theirs)
    hunks = sorted(
        _hunks(b, m, "mine") + _hunks(b, t, "theirs"),
        key=lambda h: (h.start, h.end),
    )

    out: list[str] = []
    conflicts: list[Conflict] = []
    cursor = 0  # next base line not yet copied to out
    for group in _group(hunks):
        start = min(h.start for h in group)
        end = max(h.end for h in group)
        out += b[cursor:start]  # untouched lines before this group

        base_part = b[start:end]
        mine_part = _apply(b, start, end, [h for h in group if h.side == "mine"])
        theirs_part = _apply(b, start, end, [h for h in group if h.side == "theirs"])

        if mine_part == theirs_part or theirs_part == base_part:
            out += mine_part
        elif mine_part == base_part:
            out += theirs_part
        else:
            conflicts.append(
                Conflict(
                    line=len(out) + 1,
                    base="".join(base_part),
                    mine="".join(mine_part),
                    theirs="".join(theirs_part),
                )
            )
            out += _markers(base_part, mine_part, theirs_part)
        cursor = end

    out += b[cursor:]  # untouched lines after the last group
    return MergeResult("".join(out), tuple(conflicts))


def _normalize(text: str) -> str:
    """Windows "\\r\\n" -> "\\n", so a Windows save doesn't look like every line changed."""
    return text.replace("\r\n", "\n")


def _lines(text: str) -> list[str]:
    """Split on "\\n" only, keeping it on each line.

    A last line with no "\\n" stays as-is, so "missing newline at end of file"
    is just an ordinary line difference. (str.splitlines also splits on rarer
    characters like form feeds, which would change the file on rejoin.)
    """
    parts = text.split("\n")
    lines = [p + "\n" for p in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def _hunks(base: list[str], other: list[str], side: str) -> list[_Hunk]:
    """The blocks of base that `other` changed."""
    # Skip the matching start and end first. The search below gets very slow when
    # many lines are the same, and most edits leave nearly all of a file alone.
    start, shortest = 0, min(len(base), len(other))
    while start < shortest and base[start] == other[start]:
        start += 1
    end = 0
    while end < shortest - start and base[-1 - end] == other[-1 - end]:
        end += 1
    old, new = base[start : len(base) - end], other[start : len(other) - end]

    if _too_much(old, new):
        return [_Hunk(start, start + len(old), tuple(new), side)]

    # autojunk=False: by default difflib ignores very common lines (like blank
    # lines in files over 200 lines), which produces strange diffs for code.
    matcher = SequenceMatcher(None, old, new, autojunk=False)
    return [
        _Hunk(start + i1, start + i2, tuple(new[j1:j2]), side)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
        if tag != "equal"
    ]


def _too_much(old: list[str], new: list[str]) -> bool:
    """Would searching these lines take too long?"""
    if not old or not new:
        return False  # nothing to search
    if max(len(old), len(new)) > MAX_LINES:
        return True
    counts = Counter(new)
    return sum(n * counts[line] for line, n in Counter(old).items()) > MAX_PAIRS


def _group(hunks: list[_Hunk]) -> list[list[_Hunk]]:
    """Group hunks that overlap or touch. Input must be sorted by start.

    Touching counts (like git): edits on neighbouring lines may depend on each
    other, so if both sides did that, it's safer to call it a conflict.
    """
    groups: list[list[_Hunk]] = []
    group_end = -1
    for h in hunks:
        if groups and h.start <= group_end:
            groups[-1].append(h)
            group_end = max(group_end, h.end)
        else:
            groups.append([h])
            group_end = h.end
    return groups


def _apply(base: list[str], start: int, end: int, hunks: list[_Hunk]) -> list[str]:
    """base[start:end] with one side's hunks applied."""
    out: list[str] = []
    pos = start
    for h in hunks:
        out += base[pos : h.start]
        out += h.lines
        pos = h.end
    out += base[pos:end]
    return out


def _markers(base_part: list[str], mine_part: list[str], theirs_part: list[str]) -> list[str]:
    return [
        MARK_MINE,
        *_ended(mine_part),
        MARK_BASE,
        *_ended(base_part),
        MARK_SPLIT,
        *_ended(theirs_part),
        MARK_THEIRS,
    ]


def _ended(lines: list[str]) -> list[str]:
    """Make sure the last line ends with "\\n" so a marker can't glue onto it."""
    if lines and not lines[-1].endswith("\n"):
        return lines[:-1] + [lines[-1] + "\n"]
    return lines
