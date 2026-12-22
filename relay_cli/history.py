"""File history, snapshots and restores, on the laptop. See planning/plan/relay_cli/history.md.

The server does the work (relay_server/history.py). This file is what `relay mcp`'s
file_history and restore tools and the terminal commands (relay history, relay copy,
relay restore) share:

- reading a moment the way a person or a model gives it ("version 120", "2026-12-17 15:00",
  before prompt #52, before task #14);
- turning the server's answers into plain words;
- "open as a copy": writing the project, as it was at a moment, into a separate folder
  OUTSIDE the project. That folder isn't linked to Relay, so nothing in it syncs: a person
  can run or compare an old version without touching anyone's copy, and without a restore.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from relay_cli.files import project_path
from relay_core.hashing import hash_bytes
from relay_core.schemas import FileHistory, Moment, RestoreFile, RestoreList, RestoreState, Snapshot, SnapshotFile

TEXT_LIMIT = 20_000  # characters of an old version shown to a model at once
LIST_LIMIT = 200  # files listed from a snapshot


class BadMoment(ValueError):
    """A moment that can't be used. The message says why, for the person or model."""


class CantCopy(Exception):
    """An "open as a copy" that can't be done. The message says why."""


# --- Moments ---

def moment(version: int | None = None, time: str | datetime | None = None, before_prompt: int | None = None,
           before_task: int | None = None) -> Moment | None:
    """The moment given, or None if none was. A time without a time zone is this computer's time."""
    given = [x for x in (version, time, before_prompt, before_task) if x not in (None, "")]
    if not given:
        return None
    if len(given) > 1:
        raise BadMoment("Give one moment only: a version, a time, before a prompt, or before a task.")
    try:
        return Moment(version=version, time=parse_time(time) if time not in (None, "") else None,
                      before_prompt=before_prompt, before_task=before_task)
    except ValidationError as e:
        raise BadMoment(f"That moment can't be used: {e.errors()[0]['msg']}.") from None


def parse_time(text: str | datetime) -> datetime:
    if isinstance(text, datetime):
        when = text
    else:
        try:
            when = datetime.fromisoformat(text.strip())
        except ValueError:
            raise BadMoment(f"{text!r} isn't a date and time like 2026-12-17 15:00.") from None
    return when if when.tzinfo is not None else when.astimezone()  # this computer's time zone


# --- Plain words ---

def describe_history(found: FileHistory, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    lines = [f"History of {found.path}, newest first:"]
    for v in found.versions:
        what = "deleted" if v.kind == "delete" else f"{v.size if v.size is not None else '?'} bytes"
        line = f"- version {v.version}, {ago(now, v.at)}, {v.author}: {what}"
        if v.prompt:
            line += f" (from prompt #{v.prompt})"
        if v.summary:
            line += f": {v.summary}"
        lines.append(line)
    if found.more:
        lines.append("Older versions aren't shown.")
    return "\n".join(lines)


def describe_snapshot(snap: Snapshot, now: datetime | None = None, limit: int = LIST_LIMIT) -> str:
    now = now or datetime.now(timezone.utc)
    count = len(snap.files)
    lines = [f"The project as of {snap.moment} (version {snap.at_version}): {count} file{'' if count == 1 else 's'}."]
    for f in snap.files[:limit]:
        lines.append(f"- {f.path} (version {f.version}, {f.author}, {ago(now, f.at)}, {f.size} bytes)")
    if count > limit:
        lines.append(f"{count - limit} more not shown.")
    return "\n".join(lines)


SCOPES = {"files": "Files", "project": "The whole project", "prompt": "What a prompt changed",
          "task": "What a task changed"}
APPROVALS = {"everyone": "every other member approves", "affected": "the people whose work it undoes approve",
             "owner": "the project's owner approves", "none": "it only undoes the asker's own work, so nobody else's "
                                                              "OK is needed"}


def describe_restore(state: RestoreState) -> str:
    """A restore (or its preview): what goes back, what's left alone, and who must approve."""
    lines = [_status(state)]
    if state.scope in ("prompt", "task"):
        lines.append(f"Asked by {state.requested_by}: undo everything {state.moment.removeprefix('before ')} changed.")
    else:
        lines.append(f"Asked by {state.requested_by}: {SCOPES[state.scope].lower()}, back to {state.moment} "
                     f"(version {state.at_version}).")
    if state.reason:
        lines.append(f"Why: {state.reason}")
    if state.files:
        lines.append("Files:")
        lines += ["- " + _file_line(f) for f in state.files]
    lines.append(f"Approval: {APPROVALS[state.approval]}.")
    if state.votes:
        lines.append("Votes: " + "; ".join(f"{v.name}: {_vote(v.approve, v.for_others)}" for v in state.votes))
    if state.message:
        lines.append(state.message)
    return "\n".join(lines)


def describe_restores(found: RestoreList) -> str:
    if not found.restores:
        return "No restores in this project yet."
    lines = []
    for r in found.restores:
        line = f"#{r.number} {r.status}: {r.requested_by} asked to {restore_what(r)}"
        if r.status == "waiting":
            line += f" (waiting for {_names([v.name for v in r.votes if v.approve is None])})"
        elif r.status_reason:
            line += f" ({r.status_reason})"
        lines.append(line)
    return "\n".join(lines)


def restore_what(r: RestoreState) -> str:
    """What a restore does, in a few words: "undo everything prompt #52 changed"."""
    if r.scope in ("prompt", "task"):
        return f"undo everything {r.moment.removeprefix('before ')} changed"
    return f"{SCOPES[r.scope].lower()} back to {r.moment}"


def _status(state: RestoreState) -> str:
    if state.status == "preview":
        return "Preview of a restore (nothing was stored or changed):"
    head = f"Restore #{state.number}: "
    if state.status == "waiting":
        return head + f"waiting for {_names([v.name for v in state.votes if v.approve is None])}."
    if state.status == "applied":
        span = (f"version {state.first_version}" if state.first_version == state.last_version
                else f"versions {state.first_version} to {state.last_version}")
        return head + f"done, as {span}."
    return head + f"{state.status}. {state.status_reason}".rstrip()


def _file_line(f: RestoreFile) -> str:
    if f.action == "restore":
        text = (f"{f.path}: back to version {f.to_version}" if f.back_to == "content"
                else f"{f.path}: deleted (it didn't exist then)")
        if f.undoes:
            text += f", undoing later changes by {_names(f.undoes)}"
        return text
    if f.action == "keep_new":
        return f"{f.path}: kept ({f.note or 'made since then'})"
    return f"{f.path}: left alone ({f.note})"


def _vote(approve: bool | None, for_others: bool) -> str:
    if approve is None:
        return "not answered yet"
    if not approve:
        return "declined"
    return "approved by the owner for them" if for_others else "approved"


def _names(names: list[str]) -> str:
    if not names:
        return "nobody"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def ago(now: datetime, then: datetime) -> str:
    minutes = max(0, int((now - then).total_seconds() // 60))
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // (24 * 60)} d ago"


# --- Old content ---

async def read_version(api, file: SnapshotFile) -> bytes:
    """One file's content as it was, checked against its hash."""
    data = await api.fetch(file.hash)
    if hash_bytes(data) != file.hash:
        raise CantCopy(f"The server sent the wrong content for {file.path}. Try again.")
    return data


def as_text(data: bytes, limit: int = TEXT_LIMIT) -> str:
    """Old content for a model to read: text, or a sentence saying it isn't."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return f"(Not a text file: {len(data)} bytes. Your person can open it with `relay copy`.)"
    if len(text) > limit:
        return text[:limit] + f"\n... ({len(text) - limit} more characters not shown)"
    return text


def copy_folder(project: Path, at_version: int) -> Path:
    """Where a copy goes by default: next to the project, never inside it."""
    project = project.resolve()
    base = project.parent / f"{project.name} (version {at_version})"
    folder, n = base, 2
    while folder.exists():
        folder = base.with_name(f"{base.name} {n}")
        n += 1
    return folder


async def open_copy(api, project: Path, moment: Moment, to: Path | None = None,
                    path: str | None = None) -> tuple[Snapshot, Path]:
    """Write the project (or one file) as it was at the moment into a separate folder outside
    the project. Returns the snapshot and the folder. Nothing in it syncs."""
    project = project.resolve()
    if to is not None:
        to = to.resolve()
        if to == project or to.is_relative_to(project):
            raise CantCopy("The copy can't go inside the project folder: everything there syncs to your team. "
                           "Pick a folder outside it.")
        if project.is_relative_to(to):
            raise CantCopy("The copy can't go in a folder that holds the project. Pick another folder.")
        if to.exists() and any(to.iterdir()):
            raise CantCopy(f"{to} isn't empty. Pick a new or empty folder, so nothing is overwritten.")
    snap = await api.snapshot(moment, path)
    if not snap.files:
        raise CantCopy(f"The project had no files then ({snap.moment})." if path is None
                       else f"{path} didn't exist then ({snap.moment}).")
    folder = to or copy_folder(project, snap.at_version)
    folder.mkdir(parents=True, exist_ok=True)
    for f in snap.files:
        data = await read_version(api, f)
        try:
            target = project_path(folder, f.path)  # never outside the copy's folder
        except ValueError:
            continue  # a path that can't be written safely (the server never sends one)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return snap, folder
