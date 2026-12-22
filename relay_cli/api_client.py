"""The laptop's requests to the server. See planning/plan/relay_cli/api_client.md.

One method per server route, each sending this laptop's token. It's the real
`Server` that sync_engine.py talks to (tests use tests/fake_server.py).

What a failure becomes:
- can't connect, timed out, or a server-side error (5xx) -> Offline: keep it and retry later.
  Retrying a publish is safe: it reuses its request_id, so the server never applies it twice.
- 401 -> NotLoggedIn (join again)      - 403 -> NotAllowed
- 429 -> TooManyTries (wait)           - anything else -> Refused, with the server's reason
"""

from __future__ import annotations

from uuid import UUID

import httpx

from relay_cli import tls
from relay_cli.config import check_server_url
from relay_cli.sync_engine import Offline
from relay_core.schemas import (
    AdminStats,
    Board,
    DeleteProject,
    Done,
    People,
    Briefing,
    FlagNote,
    NoteAnswer,
    NoteList,
    NotesFull,
    PostNote,
    ProjectSettings,
    PromptEdited,
    PromptIn,
    PromptLinks,
    PromptSaved,
    PromptSharing,
    ProjectSettingsNow,
    Recall,
    RespondToNote,
    ChangesSince,
    ClaimReply,
    ClaimRequest,
    Released,
    ReleaseRequest,
    SessionStart,
    SessionStarted,
    SessionUpdate,
    DecideRequest,
    JoinAnswer,
    Me,
    RequestDecided,
    SignedIn,
    SignIn,
    SignInSetup,
    ConflictResolved,
    ConflictState,
    FileHistory,
    FileList,
    JoinRequest,
    Moment,
    RestoreAnswer,
    RestoreList,
    RestoreRequest,
    RestoreState,
    Snapshot,
    ProjectCreate,
    ProjectInfo,
    ProjectJoined,
    PublishChange,
    PublishResult,
    ResolveConflict,
    publish_result,
)

TIMEOUT = httpx.Timeout(30.0, connect=10.0)  # a big file can take a while; connecting shouldn't


class Refused(Exception):
    """The server said no. The message is its reason, for the person."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class NotLoggedIn(Refused):
    """The server doesn't know this laptop's token."""


class NotAllowed(Refused):
    """This laptop isn't a member of that project."""


class TooManyTries(Refused):
    def __init__(self, status: int, message: str, wait: int):
        super().__init__(status, message)
        self.wait = wait  # seconds


class ApiClient:
    def __init__(self, server_url: str, token: str | None = None, project_id: UUID | None = None,
                 transport: httpx.AsyncBaseTransport | None = None, timeout: httpx.Timeout = TIMEOUT):
        self.server_url = check_server_url(server_url)  # never send a token unencrypted
        self.project_id = project_id
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        # Redirects aren't followed: a redirect could send the token somewhere else.
        self._http = httpx.AsyncClient(base_url=self.server_url, headers=headers, timeout=timeout,
                                       follow_redirects=False, transport=transport,
                                       verify=tls.context(self.server_url))

    async def close(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> ApiClient:
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    # --- Joining (no token yet) ---

    async def create_project(self, name: str, your_name: str) -> ProjectJoined:
        body = ProjectCreate(name=name, your_name=your_name)
        return ProjectJoined.model_validate_json(await self._send("POST", "/projects", body))

    async def join(self, code: str, your_name: str) -> ProjectJoined:
        body = JoinRequest(code=code, your_name=your_name)
        return ProjectJoined.model_validate_json(await self._send("POST", "/join", body))

    # --- Accounts: Google sign-in. Made with the account token, not a project's device token ---

    async def sign_in_setup(self) -> SignInSetup:
        return SignInSetup.model_validate_json(await self._send("GET", "/sign-in"))

    async def sign_in(self, access_token: str) -> SignedIn:
        return SignedIn.model_validate_json(await self._send("POST", "/sign-in", SignIn(access_token=access_token)))

    async def sign_out(self) -> None:
        await self._send("POST", "/sign-out")

    async def me(self) -> Me:
        return Me.model_validate_json(await self._send("GET", "/me"))

    async def create_owned_project(self, name: str, your_name: str) -> ProjectJoined:
        body = ProjectCreate(name=name, your_name=your_name)
        return ProjectJoined.model_validate_json(await self._send("POST", "/account/projects", body))

    async def ask_to_join(self, code: str, your_name: str) -> JoinAnswer:
        body = JoinRequest(code=code, your_name=your_name)
        return JoinAnswer.model_validate_json(await self._send("POST", "/account/join", body))

    async def join_status(self, request_id: UUID) -> JoinAnswer:
        return JoinAnswer.model_validate_json(await self._send("GET", f"/account/join/{request_id}"))

    async def admin_stats(self) -> AdminStats:
        """The operator's dev page. Anyone else gets 404 (Refused)."""
        return AdminStats.model_validate_json(await self._send("GET", "/admin/stats"))

    async def decide_request(self, request_id: UUID, approve: bool) -> RequestDecided:
        reply = await self._send("POST", f"/account/requests/{request_id}", DecideRequest(approve=approve))
        return RequestDecided.model_validate_json(reply)

    # --- The project (sync_engine's Server, plus a few for the commands) ---

    # --- People, and the owner's controls ---

    async def people(self) -> People:
        return People.model_validate_json(await self._send("GET", f"{self._project()}/people"))

    async def remove_member(self, member_id: UUID) -> Done:
        return Done.model_validate_json(await self._send("DELETE", f"{self._project()}/people/{member_id}"))

    async def revoke_laptop(self, device_id: UUID) -> Done:
        return Done.model_validate_json(await self._send("DELETE", f"{self._project()}/laptops/{device_id}"))

    async def leave(self) -> Done:
        return Done.model_validate_json(await self._send("POST", f"{self._project()}/leave"))

    async def delete_project(self, code: str) -> Done:
        return Done.model_validate_json(
            await self._send("POST", f"{self._project()}/delete", DeleteProject(code=code)))

    async def info(self) -> ProjectInfo:
        return ProjectInfo.model_validate_json(await self._send("GET", self._project()))

    async def files(self) -> FileList:
        return FileList.model_validate_json(await self._send("GET", f"{self._project()}/files"))

    async def publish(self, change: PublishChange) -> PublishResult:
        return publish_result.validate_json(await self._send("POST", f"{self._project()}/publish", change))

    async def changes_since(self, version: int) -> ChangesSince:
        reply = await self._send("GET", f"{self._project()}/changes", params={"since": version})
        return ChangesSince.model_validate_json(reply)

    async def fetch(self, content_hash: str) -> bytes:
        return await self._send("GET", f"{self._project()}/blobs/{content_hash}")

    async def conflict(self, conflict_id: UUID) -> ConflictState | None:
        try:
            reply = await self._send("GET", f"{self._project()}/conflicts/{conflict_id}")
        except Refused as e:
            if e.status == 404:
                return None  # the engine keeps the file held and logs it
            raise
        return ConflictState.model_validate_json(reply)

    async def resolve(self, conflict_id: UUID, decision: ResolveConflict) -> ConflictResolved:
        reply = await self._send("POST", f"{self._project()}/conflicts/{conflict_id}/resolve", decision)
        return ConflictResolved.model_validate_json(reply)

    # --- Agent sessions (relay mcp) ---

    async def start_session(self, agent: str, doing: str = "") -> SessionStarted:
        reply = await self._send("POST", f"{self._project()}/sessions", SessionStart(agent=agent, doing=doing))
        return SessionStarted.model_validate_json(reply)

    async def heartbeat(self, session_id: UUID, doing: str | None = None) -> None:
        """Refused with status 410 means the session ended: start a new one."""
        await self._send("PATCH", f"{self._project()}/sessions/{session_id}", SessionUpdate(doing=doing))

    async def end_session(self, session_id: UUID) -> None:
        await self._send("DELETE", f"{self._project()}/sessions/{session_id}")

    async def board(self) -> Board:
        return Board.model_validate_json(await self._send("GET", f"{self._project()}/board"))

    async def claim(self, session_id: UUID, targets: list[str], task: int | None = None,
                    plan: str = "", title: str | None = None, wait: bool = False) -> ClaimReply:
        """All or nothing, for a plan (posts a task with it) or a task that has one. Refused isn't an error: the reply says who has what.
        wait: refused, get in line for what's taken (this agent has a hook that wakes it)."""
        body = ClaimRequest(targets=targets, task=task, plan=plan, title=title, wait=wait)
        return ClaimReply.model_validate_json(
            await self._send("POST", f"{self._project()}/sessions/{session_id}/claims", body))

    async def release(self, session_id: UUID, targets: list[str] | None = None) -> Released:
        """Give claims back: these targets, or everything the session holds."""
        body = ReleaseRequest(targets=targets)
        return Released.model_validate_json(
            await self._send("POST", f"{self._project()}/sessions/{session_id}/claims/release", body))

    # --- Shared notes (relay mcp) ---

    async def post_note(self, session_id: UUID, note: PostNote) -> NoteAnswer:
        reply = await self._send("POST", f"{self._project()}/sessions/{session_id}/notes", note)
        return NoteAnswer.model_validate_json(reply)

    async def respond_to_note(self, session_id: UUID, number: int, response: RespondToNote) -> NoteAnswer:
        reply = await self._send("POST", f"{self._project()}/sessions/{session_id}/notes/{number}/respond", response)
        return NoteAnswer.model_validate_json(reply)

    async def flag_note(self, session_id: UUID, number: int, reason: str) -> NoteAnswer:
        reply = await self._send("POST", f"{self._project()}/sessions/{session_id}/notes/{number}/flag",
                                 FlagNote(reason=reason))
        return NoteAnswer.model_validate_json(reply)

    async def note_list(self, ask: Recall) -> NoteList:
        """The short list (`ask.notes` must be empty: use open_notes for those)."""
        if ask.notes:
            raise ValueError("use open_notes to open notes in full")
        return NoteList.model_validate_json(await self._send("POST", f"{self._project()}/notes/recall", ask))

    async def open_notes(self, numbers: list[int]) -> NotesFull:
        reply = await self._send("POST", f"{self._project()}/notes/recall", Recall(notes=numbers))
        return NotesFull.model_validate_json(reply)

    async def settings(self) -> ProjectSettingsNow:
        return ProjectSettingsNow.model_validate_json(await self._send("GET", f"{self._project()}/settings"))

    async def change_settings(self, change: ProjectSettings) -> ProjectSettingsNow:
        reply = await self._send("PATCH", f"{self._project()}/settings", change)
        return ProjectSettingsNow.model_validate_json(reply)

    # --- Prompts (relay hook) ---

    async def send_prompt(self, prompt: PromptIn) -> PromptSaved:
        """Safe to send again: the server stores each client_id once."""
        return PromptSaved.model_validate_json(await self._send("POST", f"{self._project()}/prompts", prompt))

    async def prompt_edited(self, client_id: UUID, files: list[str]) -> PromptLinks:
        reply = await self._send("POST", f"{self._project()}/prompts/{client_id}/edited", PromptEdited(files=files))
        return PromptLinks.model_validate_json(reply)

    async def prompt_finished(self, client_id: UUID) -> PromptLinks:
        return PromptLinks.model_validate_json(
            await self._send("POST", f"{self._project()}/prompts/{client_id}/finished"))

    async def briefing(self, session_id: UUID, prompt: UUID | None = None) -> Briefing:
        """What this session should know from teammates, now (empty text: nothing new).
        prompt: the turn whose waiting briefing relay mcp just handed over (moved to this session)."""
        params = {"prompt": str(prompt)} if prompt else None
        return Briefing.model_validate_json(
            await self._send("GET", f"{self._project()}/sessions/{session_id}/briefing", params=params))

    async def prompt_sharing(self) -> PromptSharing:
        return PromptSharing.model_validate_json(await self._send("GET", f"{self._project()}/prompt-sharing"))

    async def change_prompt_sharing(self, share: bool) -> PromptSharing:
        reply = await self._send("PATCH", f"{self._project()}/prompt-sharing", PromptSharing(share=share))
        return PromptSharing.model_validate_json(reply)

    # --- File history and restores (relay mcp, relay history / copy / restore) ---

    async def file_history(self, path: str, limit: int | None = None) -> FileHistory:
        params = {"path": path} | ({"limit": limit} if limit else {})
        return FileHistory.model_validate_json(await self._send("GET", f"{self._project()}/history", params=params))

    async def snapshot(self, moment: Moment, path: str | None = None) -> Snapshot:
        """Every file as it was at the moment (or just `path`). Each file's content: fetch(its hash)."""
        params = {k: v for k, v in moment.model_dump(mode="json").items() if v is not None}
        if path:
            params["path"] = path
        return Snapshot.model_validate_json(await self._send("GET", f"{self._project()}/snapshot", params=params))

    async def ask_restore(self, request: RestoreRequest) -> RestoreState:
        """A preview (request.preview_only), or a request that waits for the people who must approve."""
        return RestoreState.model_validate_json(await self._send("POST", f"{self._project()}/restores", request))

    async def restores(self, waiting_only: bool = False) -> RestoreList:
        params = {"waiting": "true"} if waiting_only else None
        return RestoreList.model_validate_json(await self._send("GET", f"{self._project()}/restores", params=params))

    async def restore(self, number: int) -> RestoreState:
        return RestoreState.model_validate_json(await self._send("GET", f"{self._project()}/restores/{number}"))

    async def answer_restore(self, number: int, answer: RestoreAnswer) -> RestoreState:
        reply = await self._send("POST", f"{self._project()}/restores/{number}/answer", answer)
        return RestoreState.model_validate_json(reply)

    async def cancel_restore(self, number: int) -> RestoreState:
        return RestoreState.model_validate_json(
            await self._send("POST", f"{self._project()}/restores/{number}/cancel"))

    # --- Sending ---

    def _project(self) -> str:
        if self.project_id is None:
            raise ValueError("this client isn't for a project yet")
        return f"/projects/{self.project_id}"

    async def _send(self, method: str, path: str, body=None, params=None) -> bytes:
        content = body.model_dump_json() if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else None
        try:
            reply = await self._http.request(method, path, content=content, headers=headers, params=params)
        except httpx.TransportError as e:  # couldn't connect, timed out, connection dropped
            raise Offline() from e
        if reply.status_code < 300:
            return reply.content
        if reply.status_code >= 500:
            raise Offline()  # the server's problem: try again later
        message = _reason(reply)
        if reply.status_code == 401:
            raise NotLoggedIn(401, message)
        if reply.status_code == 403:
            raise NotAllowed(403, message)
        if reply.status_code == 429:
            raise TooManyTries(429, message, _wait(reply))
        raise Refused(reply.status_code, message)


def _reason(reply: httpx.Response) -> str:
    try:
        detail = reply.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, str):
        return detail
    return f"The server refused that ({reply.status_code})."


def _wait(reply: httpx.Response) -> int:
    try:
        return max(1, int(reply.headers.get("Retry-After", "60")))
    except ValueError:
        return 60
