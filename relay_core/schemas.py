"""Data shapes shared by the server and the daemon. See planning/plan/relay_core/schemas.md.

Every message between them is defined once, here, and imported on both sides,
so the two can't drift apart. No logic and no imports from the rest of Relay:
this file only describes data.

This is the first group, for the sync milestone: projects, publishing, catching
up, and the change events. Sessions, claims, the feed and .env sharing are
added as those features are built.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, model_validator


class Message(BaseModel):
    """The base for every schema.

    frozen: a message can't be changed after it's made (no accidental edits).
    bytes fields stay raw bytes in Python, and become base64 text only in JSON
    (JSON can't carry raw bytes). Unknown fields are ignored, so an older
    daemon still understands a newer server that added a field.
    """

    model_config = ConfigDict(frozen=True, ser_json_bytes="base64", val_json_bytes="base64")


Hash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]  # a hash_bytes() result
ChangeKind = Literal["write", "delete"]


# --- Shared building blocks ---

class Person(Message):
    name: str
    agent: str | None = None  # "Claude Code", "Cursor"; None for a person editing by hand


class FileEntry(Message):
    path: str
    hash: Hash
    size: int = Field(ge=0)


# --- Projects and joining (project codes for the MVP, no accounts) ---

class ProjectCreate(Message):
    """POST /projects"""

    name: str = Field(min_length=1, max_length=100)
    your_name: str = Field(min_length=1, max_length=50)


class JoinRequest(Message):
    """POST /join"""

    code: str = Field(min_length=4, max_length=12)
    your_name: str = Field(min_length=1, max_length=50)


class ProjectJoined(Message):
    """Reply to create and join. Keep device_token secret: it's this laptop's key."""

    project_id: UUID
    code: str
    device_token: str
    version: int = Field(ge=0)


class ProjectInfo(Message):
    """GET /projects/{id}"""

    id: UUID
    name: str
    code: str
    version: int = Field(ge=0)
    members: list[Person]


class FileList(Message):
    """GET /projects/{id}/files: every file at the current version."""

    version: int = Field(ge=0)
    files: list[FileEntry]


# --- Accounts: Google sign-in through Supabase, and asking to join ---

class SignInSetup(Message):
    """GET /sign-in: how this server signs people in. The anon key is public by design."""

    google: bool
    supabase_url: str | None = None
    anon_key: str | None = None


class SignIn(Message):
    """POST /sign-in: the access token Supabase gave after the Google sign-in."""

    access_token: str = Field(min_length=1, max_length=20000)


class Account(Message):
    email: str
    name: str


class SignedIn(Message):
    """Reply to POST /sign-in. Keep account_token secret: it's this computer's key to the account."""

    account_token: str
    account: Account


class AccountProject(Message):
    id: UUID
    name: str
    code: str
    owner: bool  # True: you made it, and you accept or decline who joins


class Asking(Message):
    """Someone waiting to join a project you own."""

    request_id: UUID
    project_id: UUID
    project_name: str
    name: str
    email: str


class Me(Message):
    """GET /me"""

    account: Account
    projects: list[AccountProject]
    asking: list[Asking]


class JoinAnswer(Message):
    """Reply to POST /account/join and GET /account/join/{id}.

    joined: here is this laptop's token. waiting: the owner hasn't decided. declined: they said no.
    """

    status: Literal["joined", "waiting", "declined"]
    request_id: UUID | None = None
    joined: ProjectJoined | None = None

    @model_validator(mode="after")
    def _token_only_when_joined(self) -> JoinAnswer:
        if (self.status == "joined") != (self.joined is not None):
            raise ValueError("only a joined answer carries the laptop's token")
        return self


class DecideRequest(Message):
    """POST /account/requests/{id}: the owner's answer."""

    approve: bool


class RequestDecided(Message):
    status: Literal["approved", "declined"]


# --- Publishing a change ---

class PublishChange(Message):
    """POST /projects/{id}/publish"""

    request_id: UUID  # new per publish; a retry reuses it, so the server never merges twice
    path: str  # "src/app.py", always "/". The server checks it (Failed: bad_path).
    kind: ChangeKind
    base_version: int | None = Field(ge=0)  # None for a brand-new file
    content: bytes | None  # text normalized to "\n"; None for a delete
    content_hash: Hash | None
    session_id: UUID | None = None

    @model_validator(mode="after")
    def _content_matches_kind(self) -> PublishChange:
        if self.kind == "write" and (self.content is None or self.content_hash is None):
            raise ValueError("a write needs content and content_hash")
        if self.kind == "delete" and (self.content is not None or self.content_hash is not None):
            raise ValueError("a delete has no content")
        if self.kind == "delete" and self.base_version is None:
            raise ValueError("can't delete a file that was never synced (no base_version)")
        return self


class Accepted(Message):
    """It's in main."""

    status: Literal["accepted"] = "accepted"
    version: int = Field(ge=1)  # the version your change became: your new base
    summary: str  # "No one else had changed it." / "Merged with Sam's change to lines 40-52 (login())."
    merged_content: bytes | None = None  # set only if the server merged in someone else's change


class ConflictRegion(Message):
    """One spot both sides changed differently (from merge.py's Conflict)."""

    start_line: int = Field(ge=1)
    regarding: str | None = None  # "login()", when we can tell
    base: str
    mine: str
    theirs: str


class Conflict(Message):
    """Both changed the same lines. Main is NOT changed: the first to arrive stays live."""

    status: Literal["conflict"] = "conflict"
    conflict_id: UUID
    live_version: int = Field(ge=1)
    other: Person  # who made the live change
    regions: list[ConflictRegion] = Field(min_length=1)
    summary: str  # "You and Sam both changed login() (lines 40-44)."


class FailReason(str, Enum):
    NOT_ALLOWED = "not_allowed"  # your role can't publish
    TOO_BIG = "too_big"
    BAD_PATH = "bad_path"  # outside the project, or inside .relay/
    BAD_CONTENT = "bad_content"  # content_hash didn't match the content
    UNKNOWN_BASE = "unknown_base"  # a base_version the server doesn't have
    FILE_HELD = "file_held"  # this file already has an open conflict
    SERVER_ERROR = "server_error"  # the only one worth retrying


class Failed(Message):
    """Not merged, and not because of a conflict."""

    status: Literal["failed"] = "failed"
    reason: FailReason
    retryable: bool
    message: str  # a sentence for the person

    @model_validator(mode="after")
    def _only_server_errors_retry(self) -> Failed:
        if self.retryable != (self.reason is FailReason.SERVER_ERROR):
            raise ValueError("only server_error is retryable")
        return self


# The reply to a publish is exactly one of the three, told apart by `status`.
PublishResult = Annotated[Accepted | Conflict | Failed, Field(discriminator="status")]


# --- Live pushes: WS /ws/projects/{id} (server -> daemon only) ---

class ChangePublished(Message):
    """A publish was accepted. Carries the hash, not the content: fetch /blobs/{hash} if needed."""

    type: Literal["change_published"] = "change_published"
    version: int = Field(ge=1)
    path: str
    kind: ChangeKind
    content_hash: Hash | None  # None for a delete
    author: Person
    summary: str

    @model_validator(mode="after")
    def _hash_matches_kind(self) -> ChangePublished:
        if (self.kind == "write") != (self.content_hash is not None):
            raise ValueError("a write has a content_hash and a delete doesn't")
        return self


class ConflictOpened(Message):
    type: Literal["conflict_opened"] = "conflict_opened"
    conflict_id: UUID
    path: str
    regions: list[ConflictRegion] = Field(min_length=1)
    between: list[Person] = Field(min_length=2, max_length=2)


class ConflictResolved(Message):
    type: Literal["conflict_resolved"] = "conflict_resolved"
    conflict_id: UUID
    path: str
    choice: Literal["mine", "theirs", "combined"]
    resolved_by: Person
    version: int = Field(ge=1)  # the version the decision became
    content_hash: Hash | None  # the decided content, to fetch; None if the decision deletes the file


class ResolveConflict(Message):
    """POST /projects/{id}/conflicts/{id}/resolve"""

    choice: Literal["mine", "theirs", "combined"]  # mine: the waiting file. theirs: the live one.
    content: bytes | None = None  # only for "combined"
    content_hash: Hash | None = None

    @model_validator(mode="after")
    def _content_only_for_combined(self) -> ResolveConflict:
        wanted = self.choice == "combined"
        if (self.content is not None) != wanted or (self.content_hash is not None) != wanted:
            raise ValueError("combined needs content and content_hash; mine and theirs have neither")
        return self


class ConflictState(Message):
    """GET /projects/{id}/conflicts/{id}: for a laptop that may have missed the decision."""

    resolved: ConflictResolved | None  # None while it's still open


# Anything the server pushes, told apart by `type`. More events are added with their features.
ServerEvent = Annotated[ChangePublished | ConflictOpened | ConflictResolved, Field(discriminator="type")]


# --- Catching up ---

class ChangesSince(Message):
    """GET /projects/{id}/changes?since=N. The same shape as the live push, so one code path handles both."""

    current_version: int = Field(ge=0)
    changes: list[ChangePublished]


# --- Agent sessions: who is working right now (relay mcp sends these) ---

class SessionStart(Message):
    """POST /projects/{id}/sessions"""

    agent: str = Field(min_length=1, max_length=50)  # "Claude Code"
    doing: str = Field(default="", max_length=200)  # what it's working on; can be filled in later


class SessionStarted(Message):
    """Reply to starting a session. Send a heartbeat every `heartbeat_every` seconds."""

    session_id: UUID
    heartbeat_every: int = Field(gt=0)


class SessionUpdate(Message):
    """PATCH /projects/{id}/sessions/{id}: a heartbeat. `doing` changes it; None leaves it as it was."""

    doing: str | None = Field(default=None, max_length=200)


class HeldClaim(Message):
    target: str  # a file path, or "project:structure"
    intent: str  # the agent's plan for it: its task's title and text
    task: int | None = None  # the task it's for (claims made before tasks were required have none)


class BoardEntry(Message):
    session_id: UUID
    name: str  # the member whose agent it is
    agent: str
    doing: str
    started_at: datetime
    last_seen: datetime
    online: bool  # heard from recently; False means it probably crashed or lost its connection
    claims: list[HeldClaim] = []  # what it's working on right now; an older server sends none


class Board(Message):
    """GET /projects/{id}/board: sessions that haven't ended, heard from in the last hour, newest first."""

    sessions: list[BoardEntry]


# --- Claims: "my agent is working on this file" (relay mcp sends these) ---

STRUCTURE = "project:structure"  # the project-wide claim for laying out folders and frameworks
PLAN_MIN = 20  # a task's plan, needed to claim files for it: at least a short sentence (tidied)...
PLAN_MAX = 500  # ...and the most of it shown with a claim
WHY_MIN = 20  # ideas and decisions must say why, in at least a short sentence (tidied)
SOURCE_MIN = 10  # a fact's source: how we know it (a file and function, a test, a person, docs)


class ClaimRequest(Message):
    """POST /projects/{id}/sessions/{session_id}/claims. All of them, or none."""

    targets: list[str] = Field(min_length=1, max_length=50)  # paths from the project folder, with "/"
    # What they're for, required: your plan, or the number of a task that already has one. The plan
    # is the task's text, shown to anyone who's refused.
    task: int | None = Field(default=None, ge=1)  # an existing task (with a plan too: its new plan)
    plan: str = Field(default="", max_length=4000)  # without a task: posts one with this plan, in the same step
    title: str | None = Field(default=None, max_length=300)  # that task's title; left out: from the plan
    # Refused: wait in line for what's taken (the agent has a hook that wakes it). The first in line
    # gets a file when it's free, and its task can't be taken from it meanwhile.
    wait: bool = False


class Holder(Message):
    """Who has a file someone else asked for, and what they plan to do with it."""

    target: str
    name: str
    agent: str
    intent: str  # their plan: the task's title and text
    doing: str
    since: datetime
    task: int | None = None  # the task they claimed it for
    queued: bool = False  # nobody holds it: this agent is ahead of you in line for it (since: when it got in line)


class RecentChange(Message):
    """A teammate's newest change to a file you just claimed: a copy you read before it is old."""

    path: str
    name: str
    version: int
    at: datetime
    deleted: bool = False


class ClaimReply(Message):
    granted: bool
    targets: list[str]  # granted: everything asked for, now yours. Refused: empty
    taken: list[Holder] = []  # refused: the targets someone else has
    task: int | None = None  # the task they were claimed for (refused: the task that keeps your plan)
    posted: bool = False  # this claim posted that task
    took_task: bool = False  # claiming took the task for you (it was open, and yours)
    context: str = ""  # granted: what the team knows about these files (empty if nothing new)
    changed: list[RecentChange] = []  # granted: claimed files a teammate changed last, minutes ago
    queued: bool = False  # refused, with wait: you're in line for what's taken


class ReleaseRequest(Message):
    """POST /projects/{id}/sessions/{session_id}/claims/release"""

    targets: list[str] | None = Field(default=None, max_length=50)  # None: everything this session holds


class Released(Message):
    targets: list[str]  # what was given back


# --- Shared notes: the blackboard and the team's memory (planning/plan/shared_context.md) ---

NoteKind = Literal["task", "question", "idea", "decision", "result", "fact"]
PostKind = Literal["task", "question", "idea", "decision", "fact"]  # results come from finishing a task
DecisionMode = Literal["free", "mixed", "strict"]
NoteAction = Literal[
    "take", "update", "finish", "drop",    # tasks (update: a new plan; the old one is kept)
    "confirm",                             # facts: a different person's agent checked the source
    "answer",                              # questions
    "agree", "reject", "bump",             # ideas (bump: "this is big"); reject and bump work on decisions too
    "approve", "pin", "unpin",             # only when the agent's person said so
    "agree_flag", "disagree_flag",         # the author, about a flag on their note
    "uphold_flag", "dismiss_flag",         # a person settles a flag
]


class PostNote(Message):
    """POST /projects/{id}/sessions/{session_id}/notes"""

    kind: PostKind
    title: str = Field(max_length=300)  # one line; checked after tidying spaces
    body: str = Field(default="", max_length=4000)  # a few sentences
    files: list[str] = Field(default=[], max_length=20)  # what it's about
    size: Literal["small", "big"] | None = None  # ideas and decisions: big ones need a person's OK in mixed mode
    to: str | None = Field(default=None, max_length=50)  # a question or a task for one person (their name)
    replaces: list[int] = Field(default=[], max_length=10)  # older decisions or facts this one takes over from
    source: str | None = Field(default=None, max_length=1000)  # how we know it: required for facts


class NoteAnswer(Message):
    """Reply to posting, responding and flagging."""

    number: int  # the note acted on
    status: str  # its status now
    message: str  # what happened, in a sentence
    created: int | None = None  # a note this made: the result of a task, or the decision an idea became


class RespondToNote(Message):
    """POST /projects/{id}/sessions/{session_id}/notes/{number}/respond"""

    action: NoteAction
    text: str = Field(default="", max_length=4000)  # the result, the answer, the new plan, or a reason
    files: list[str] = Field(default=[], max_length=20)  # finish: files the result is about; update: files added


class FlagNote(Message):
    """POST /projects/{id}/sessions/{session_id}/notes/{number}/flag"""

    reason: str = Field(max_length=1000)


class Recall(Message):
    """POST /projects/{id}/notes/recall: the short list, or (with `notes`) chosen notes in full."""

    files: list[str] = Field(default=[], max_length=50)
    kinds: list[NoteKind] = []
    since_days: int | None = Field(default=None, ge=1, le=3650)  # None: the project's setting
    search: str | None = Field(default=None, max_length=100)
    notes: list[int] = Field(default=[], max_length=20)


class FlagInfo(Message):
    by: str
    reason: str
    response: str | None  # the author's side, if they answered


class NoteLine(Message):
    """One line of the short list."""

    number: int
    kind: NoteKind
    status: str
    title: str
    author: str
    agent: str
    created_at: datetime
    updated_at: datetime
    size: str | None = None
    taken_by: str | None = None
    to: str | None = None  # a question aimed at this person
    files: list[str] = []
    pinned: bool = False
    mine: bool = False  # written by the asker's person
    for_me: bool = False  # a question aimed at the asker's person
    answer: str | None = None  # questions: the answer, shortened
    result_of: int | None = None  # results: their task
    confirmed_by: str | None = None  # facts: who confirmed it (None: unconfirmed)
    flags: list[FlagInfo] = []  # open flags only: settled ones are closed


class NoteList(Message):
    decisions: list[NoteLine]
    open: list[NoteLine]
    history: list[NoteLine]
    more: int  # left out to keep the list short
    since_days: int


class NoteFull(Message):
    line: NoteLine
    body: str
    answer: str | None = None  # in full
    answered_by: str | None = None
    approved_by: str | None = None
    closed_reason: str | None = None
    replaces: list[int] = []
    replaced_by: int | None = None
    became: int | None = None  # an idea: the decision it became
    results: list[int] = []  # a task: its results
    hidden: bool = False
    edits: int = 0  # a task: how many times its plan changed (the old versions are kept)
    claimed: list[str] = []  # a task: the files claimed for it right now
    source: str | None = None  # how we know it (facts always have one)
    confirm_note: str | None = None  # what the confirmer checked


class NotesFull(Message):
    notes: list[NoteFull]
    missing: list[int] = []  # numbers asked for that don't exist


RestoreApproval = Literal["everyone", "affected", "owner"]


class ProjectSettings(Message):
    """PATCH /projects/{id}/settings"""

    decision_mode: DecisionMode | None = None
    history_days: int | None = Field(default=None, ge=1, le=3650)
    restore_approval: RestoreApproval | None = None


class ProjectSettingsNow(Message):
    decision_mode: DecisionMode
    history_days: int
    restore_approval: RestoreApproval = "everyone"  # an older server sends none
    owner: str | None = None  # the owner's name; None: no owner (made with a plain code), so any member changes these
    you_can_change: bool = True  # the member asking may change these (the owner, or anyone when there's no owner)


# --- Prompts: every prompt a person sends their agent (planning/plan/shared_context.md, "Prompts") ---

PROMPT_MAX = 4000  # characters of a prompt kept (secrets removed on the laptop first)
SessionMatch = Literal["matched", "guessed", "none"]


class PromptIn(Message):
    """POST /projects/{id}/prompts: the hook, as the person sends a prompt. Sending it again is safe."""

    client_id: UUID  # made on the laptop, so a resent prompt (after being offline) is stored once
    agent: str = Field(min_length=1, max_length=50)  # "Claude Code", "Cursor"...
    session_id: UUID | None = None  # the hook's Relay session, if it could find it
    text: str = Field(max_length=PROMPT_MAX * 5)  # the server keeps the first PROMPT_MAX characters
    sent_at: datetime  # when the person sent it


class PromptSaved(Message):
    prompt_id: UUID
    number: int | None = None  # "prompt #52" in this project; an older server sends none
    session_id: UUID | None  # the session it's linked to: None rather than a wrong guess
    session_match: SessionMatch
    shared: bool  # False: this person doesn't share prompt text in this project, so it was left out
    briefing: str = ""  # what the agent should know before it starts: print it (empty: print nothing)


class PromptEdited(Message):
    """POST /projects/{id}/prompts/{client_id}/edited: the agent edited these files."""

    files: list[str] = Field(min_length=1, max_length=50)
    session_id: UUID | None = None  # the Relay session running the turn, as the hook finds it now


class PromptFinished(Message):
    """POST /projects/{id}/prompts/{client_id}/finished (the body is optional)."""

    session_id: UUID | None = None  # as in PromptEdited


class TurnEnd(Message):
    """POST /projects/{id}/prompts/{client_id}/turn-end: what waits for the agent before its turn ends."""

    text: str = ""  # empty: nothing, the turn can end


class PromptLinks(Message):
    """What a prompt has led to so far."""

    changed_files: bool
    edited: list[str] = []  # files the agent edited
    changes: list[int] = []  # synced versions
    tasks: list[int] = []  # tasks it worked on (note numbers)
    posted: list[int] = []  # notes posted during it
    note: str = ""  # edited: what the team knows about files edited for the first time this turn


class Briefing(Message):
    """GET /projects/{id}/sessions/{session_id}/briefing: for agents whose prompt hook can't add context."""

    text: str  # empty: nothing new that matters


class PromptSharing(Message):
    """GET/PATCH /projects/{id}/prompt-sharing: does this person share their prompts' text here?"""

    share: bool


# --- File history and restores (planning/plan/shared_context.md, "File history, snapshots and restores") ---

class Moment(Message):
    """A moment in the project's history: exactly one of these. Sent as query parameters or in a body."""

    version: int | None = Field(default=None, ge=0)  # the project as of this version
    time: datetime | None = None  # as of this date and time (with a time zone)
    before_prompt: int | None = Field(default=None, ge=1)  # just before prompt #N arrived
    before_task: int | None = Field(default=None, ge=1)  # just before task #N was posted

    @model_validator(mode="after")
    def _exactly_one(self):
        given = [v for v in (self.version, self.time, self.before_prompt, self.before_task) if v is not None]
        if len(given) != 1:
            raise ValueError("give exactly one of: version, time, before_prompt, before_task")
        if self.time is not None and self.time.tzinfo is None:
            raise ValueError("give the time with its time zone")
        return self


class FileVersion(Message):
    """One change to a file, in its history."""

    version: int
    kind: Literal["write", "delete"]
    hash: str | None  # the content (fetch it with GET /blobs/{hash}); None for a delete
    size: int | None
    author: str
    summary: str
    at: datetime
    prompt: int | None = None  # the prompt it came from, if known


class FileHistory(Message):
    """GET /projects/{id}/history?path=..."""

    path: str
    versions: list[FileVersion]  # newest first
    more: bool = False  # older versions left out


class SnapshotFile(Message):
    path: str
    hash: str
    size: int
    version: int  # the change it's from
    author: str
    at: datetime


class Snapshot(Message):
    """GET /projects/{id}/snapshot?<moment>: every file as it was then. Also one file, with ?path=."""

    moment: str  # in words: "version 120", "before task #14"
    at_version: int  # the project version that moment means
    files: list[SnapshotFile]  # files that existed then, by path


class RestoreScope(Message):
    """What to restore: exactly one of these."""

    files: list[str] = Field(default=[], max_length=200)  # these files, to the moment
    prompt: int | None = Field(default=None, ge=1)  # undo what prompt #N changed (each file to just before it)
    task: int | None = Field(default=None, ge=1)  # undo what task #N changed
    project: bool = False  # the whole project, to the moment

    @model_validator(mode="after")
    def _exactly_one(self):
        given = [bool(self.files), self.prompt is not None, self.task is not None, self.project]
        if sum(given) != 1:
            raise ValueError("give exactly one of: files, prompt, task, project")
        return self


class RestoreRequest(Message):
    """POST /projects/{id}/restores. Nothing changes until it's approved."""

    scope: RestoreScope
    moment: Moment | None = None  # needed for files and project; prompt and task have their own
    delete_new: bool = False  # files made since the moment: kept (default) or deleted
    reason: str = Field(default="", max_length=500)
    session_id: UUID | None = None  # the agent session asking, if an agent is
    preview_only: bool = False  # True: work out what it would do, store nothing


class RestoreFile(Message):
    path: str
    action: Literal["restore", "keep_new", "skip_claimed", "skip_conflict"]
    back_to: Literal["content", "no file"] | None = None  # restore: the old content, or deleted (no file then)
    to_version: int | None = None
    undoes: list[str] = []  # names of the people whose later changes to it would be undone
    note: str = ""


class RestoreVote(Message):
    name: str
    approve: bool | None  # None: hasn't answered yet
    for_others: bool = False


class RestoreState(Message):
    """A restore request: what it would do, who must approve, and where it's at."""

    number: int | None  # None in a preview
    status: Literal["preview", "waiting", "applied", "declined", "cancelled"]
    status_reason: str = ""
    requested_by: str
    scope: Literal["files", "prompt", "task", "project"]
    moment: str
    at_version: int
    reason: str = ""
    delete_new: bool
    approval: Literal["everyone", "affected", "owner", "none"]  # none: it only undoes the asker's own work
    files: list[RestoreFile]
    votes: list[RestoreVote] = []
    first_version: int | None = None  # applied: the new versions it became
    last_version: int | None = None
    created_at: datetime | None = None
    message: str = ""  # what happened, in a sentence
    for_you: bool = False  # waiting for an answer from the member who asked for this state


class RestoreList(Message):
    restores: list[RestoreState]


class RestoreAnswer(Message):
    """POST /projects/{id}/restores/{number}/answer: a person's decision."""

    approve: bool
    reason: str = Field(default="", max_length=500)  # declining: say why
    for_others: bool = False  # the owner, approving for everyone who hasn't answered (someone's away)


# --- Reading the unions from JSON ---
# A union isn't a class, so it has no .model_validate_json(). These do the same job.

publish_result = TypeAdapter(PublishResult)
server_event = TypeAdapter(ServerEvent)


class AdminStats(Message):
    """GET /admin/stats: the operator's dev page. Counts, names and times only: no contents, paths or prompts."""

    server: dict[str, Any]  # started, uptime_seconds, laptops_connected
    totals: dict[str, int]
    storage_limit_bytes: int
    syncs_by_hour: list[dict[str, Any]]  # the last 24 hours, oldest first: {hour, syncs}
    biggest_tables: list[dict[str, Any]]  # {name, bytes}
    projects: list[dict[str, Any]]
    recent: list[dict[str, Any]]  # {at, what, who, project}
    requests: list[dict[str, Any]]  # {route, count, errors, typical_ms, slow_ms}, busiest first
    errors: list[dict[str, Any]]  # the latest failed requests: {route, status, at}


# --- People and the owner's controls ---

class Laptop(Message):
    id: UUID
    name: str | None = None  # the computer's name, sent when it connects
    added: datetime
    last_seen: datetime | None = None  # the last time it connected for live updates
    this_one: bool = False  # the laptop asking


class PersonInProject(Message):
    member_id: UUID
    name: str
    email: str | None = None  # only shown to the owner
    owner: bool
    you: bool
    joined: datetime
    laptops: list[Laptop]  # yours; the owner sees everyone's


class People(Message):
    """GET /projects/{id}/people"""

    you_own_it: bool
    people: list[PersonInProject]


class DeleteProject(Message):
    """POST /projects/{id}/delete: the project's code, typed by the owner to confirm."""

    code: str = Field(max_length=20)


class Done(Message):
    """The reply to remove, revoke, leave and delete: what happened, in plain words."""

    message: str
    member_id: UUID | None = Field(None, exclude=True)  # for the server's own use: never sent
