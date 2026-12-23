"""The Relay app: a page in your browser that does what the relay commands do. See planning/plan/relay_cli/local_app.md.

`relay app` starts this program on 127.0.0.1 and opens the page. The page only
shows things and sends button presses. This program does the work: it makes
folders, creates and joins projects, and keeps every linked folder syncing in
the background with run_folder(), the same function `relay up` uses.

Only this computer can reach the page, and every request must carry a secret
made fresh each time the app starts, so other websites open in the browser
can't press the buttons.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import UUID

import httpx
from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from pydantic import ValidationError

from relay_cli import account, config, connect, history, popup, tls
from relay_cli.api_client import ApiClient, NotLoggedIn, Refused, TooManyTries
from relay_cli.daemon import SETTINGS_FILE, link_folder, relay_home, run_folder
from relay_cli.sync_engine import HELD_FILE, UNSENT_FILE, Offline
from relay_core.fingerprint import LOCAL_APP_PORT, fingerprint
from relay_core.schemas import (DeleteProject, Moment, ProjectJoined, ProjectSettings, PromptSharing, Recall, ResolveConflict,
                                RestoreAnswer, RestoreRequest, RestoreScope, SignInSetup)

FOLDERS_FILE = "folders.json"  # in ~/.relay/: which folders this computer has linked
JOINS_FILE = "joins.json"  # in ~/.relay/: requests to join that the owner hasn't answered yet
SIGN_IN_WAIT = account.SIGN_IN_WAIT  # seconds a Google sign-in may take before it has to start again
CHECK_ACCOUNT_EVERY = 4.0  # seconds between asking the server about join requests
PAGE = Path(__file__).with_name("app_page") / "index.html"
ADMIN_PAGE = Path(__file__).with_name("app_page") / "admin.html"  # the operator's dev page
LOG_LINES = 50  # activity lines kept per project
SERVER_COMMAND = [sys.executable, "-m", "relay_server.main"]  # what `relay-server` runs
SERVER_PORT = 8000  # relay_server.main always listens on 127.0.0.1:8000
SERVER_START_WAIT = 30.0  # seconds to wait for a server we started to answer
NOT_ALLOWED_IN_NAMES = set('<>:"/\\|?*')
WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


class Problem(Exception):
    """Something the person can fix. The page shows the text as it is."""


# --- Which server, and which folders this computer knows ---

def server_url() -> str:
    """The server this computer already uses, else RELAY_SERVER, else the one `relay use-server` chose,
    else this computer's own server."""
    login = config.load(relay_home(), config.LOGIN_FILE, None) or {}
    return login.get("server_url") or config.default_server(relay_home())


def known_projects() -> list[dict]:
    """[{project_id, name, code, folder}] for every project linked from the app."""
    return config.load(relay_home(), FOLDERS_FILE, {"projects": []})["projects"]


def _remember(entry: dict) -> None:
    others = [p for p in known_projects() if p["project_id"] != entry["project_id"]]
    config.save(relay_home(), FOLDERS_FILE, {"projects": [*others, entry]})


def _forget(project_id: str) -> None:
    kept = [p for p in known_projects() if p["project_id"] != project_id]
    config.save(relay_home(), FOLDERS_FILE, {"projects": kept})


def _find(project_id: str) -> dict:
    for entry in known_projects():
        if entry["project_id"] == project_id:
            return entry
    raise Problem("Relay doesn't know that project on this computer.")


# --- Who is signed in (Google, through the server's Supabase) ---

def signed_in(url: str) -> dict | None:
    """{server_url, account_token, email, name} if this computer is signed in to that server."""
    return account.signed_in(url)


_save_account = account.save_account
_forget_account = account.forget_account
_pkce = account.pkce


def waiting_joins() -> list[dict]:
    """Requests to join this computer made, with where the folder goes once the owner accepts."""
    return config.load(relay_home(), JOINS_FILE, {"joins": []})["joins"]


def _save_joins(joins: list[dict]) -> None:
    config.save(relay_home(), JOINS_FILE, {"joins": joins})


async def supabase_access_token(supabase_url: str, anon_key: str, code: str, verifier: str) -> str:
    """Swap the code Google sign-in sent back for Supabase's access token."""
    try:
        return await account.supabase_access_token(supabase_url, anon_key, code, verifier)
    except account.SignInFailed as e:
        raise Problem(str(e)) from None


# --- Folders ---

def _clean_name(text: str, what: str) -> str:
    name = text.strip()
    if not name or name in (".", "..") or any(c in NOT_ALLOWED_IN_NAMES or ord(c) < 32 for c in name):
        raise Problem(f"The {what} can't be empty or use any of these: < > : \" / \\ | ? *")
    if name.endswith(".") or name.split(".")[0].upper() in WINDOWS_RESERVED:
        raise Problem(f"Windows can't make a folder called '{name}'. Try another {what}.")
    return name


def _location(text: str) -> Path:
    if not text.strip():
        raise Problem("Choose where the folder goes.")
    place = Path(text.strip()).expanduser()
    if not place.is_absolute():
        raise Problem("The location must be a full path, like C:\\Users\\you\\Projects.")
    return place


def _is_linked(folder: Path) -> bool:
    return (folder / ".relay" / SETTINGS_FILE).exists()


def _free_folder(place: Path, name: str) -> Path:
    """place/name, or place/name (2) and so on, so a new project never lands in a folder that already has files."""
    folder, n = place / name, 2
    while folder.exists() and any(folder.iterdir()):
        folder, n = place / f"{name} ({n})", n + 1
    return folder


def _pick_folder() -> str | None:
    """Show the computer's own folder chooser. None if it's closed, or there's no chooser."""
    try:
        import tkinter
        from tkinter import filedialog
    except ImportError:
        return None
    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)  # in front of the browser, not behind it
    try:
        chosen = filedialog.askdirectory(parent=root, title="Choose a folder", mustexist=True)
    finally:
        root.destroy()
    return str(Path(chosen)) if chosen else None


def _open_in_file_manager(folder: Path) -> None:
    if sys.platform == "win32":
        os.startfile(folder)  # noqa: S606 (opens File Explorer)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])


# --- Syncing every folder in the background ---

@dataclass
class Syncing:
    """One folder's background syncing, and what's happened lately."""

    folder: Path
    task: asyncio.Task | None = None
    problem: str | None = None
    log: deque = field(default_factory=lambda: deque(maxlen=LOG_LINES))

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def note(self, text: str) -> None:
        self.log.append({"time": time.strftime("%H:%M:%S"), "text": text})


class Folders:
    """Starts and stops run_folder() for each project. One task per folder, all in this program."""

    def __init__(self, alert=None) -> None:
        self.syncing: dict[str, Syncing] = {}
        self.alert = alert  # alert(project_id, title, text): a pop-up on the screen
        self.paused = False  # Pause in the page: nothing syncs until Resume (saves power)

    def get(self, project_id: str) -> Syncing:
        folder = Path(_find(project_id)["folder"])
        current = self.syncing.get(project_id)
        if current is None or current.folder != folder:
            current = self.syncing[project_id] = Syncing(folder)
        return current

    def start(self, project_id: str) -> None:
        if self.paused:
            return
        s = self.get(project_id)
        if s.running:
            return
        if not s.folder.exists():
            s.problem = f"The folder {s.folder} is missing. Put it back, or remove the project from the list."
            return
        if config.running_daemon(s.folder):
            s.problem = "Relay is already running for this folder somewhere else (maybe `relay up` in a terminal)."
            return
        s.problem = None
        s.note("Started syncing.")
        alert = (lambda title, text: self.alert(project_id, title, text)) if self.alert else None
        s.task = asyncio.create_task(run_folder(s.folder, notify=s.note, alert=alert))
        s.task.add_done_callback(lambda task: self._ended(s, task))

    @staticmethod
    def _ended(s: Syncing, task: asyncio.Task) -> None:
        if task.cancelled():
            s.note("Stopped.")
            return
        error = task.exception()
        if error is not None:  # a refusal (NotLoggedIn, NotAllowed) or something unexpected
            s.problem = str(error) or type(error).__name__
            s.note(f"Stopped: {s.problem}")
        else:
            s.note("Stopped.")

    async def stop(self, project_id: str) -> None:
        s = self.syncing.get(project_id)
        if s and s.running:
            s.task.cancel()  # run_folder sends what's pending before it stops
            await asyncio.gather(s.task, return_exceptions=True)

    async def stop_all(self) -> None:
        await asyncio.gather(*(self.stop(pid) for pid in list(self.syncing)))


# --- The Relay server, when this computer is the one hosting it ---

class LocalServer:
    """Starts `relay-server` in the background when the server address is this computer.

    Only a server this app started is ever stopped by it. A server started some
    other way (say, `relay-server` in a terminal) is used as it is.
    """

    def __init__(self, command: list[str] | None = None, url: str | None = None, port: int = SERVER_PORT) -> None:
        self.command = command or SERVER_COMMAND
        self._url = url  # None: whatever server_url() says at the time
        self.port = port  # the port the command listens on
        self.process: subprocess.Popen | None = None
        self.log: deque = deque(maxlen=40)  # the server's own last lines, for when it won't start
        self.problem: str | None = None
        self._starting = asyncio.Lock()

    @property
    def url(self) -> str:
        return self._url or server_url()

    @property
    def can_start(self) -> bool:
        """Only a server on this computer, at the address relay-server uses."""
        parts = urlsplit(self.url)
        return parts.hostname in ("127.0.0.1", "localhost") and (parts.port or 80) == self.port

    @property
    def ours(self) -> bool:
        return self.process is not None and self.process.poll() is None

    async def answering(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=1.0, verify=tls.context(self.url)) as client:
                return (await client.get(f"{self.url}/health")).status_code == 200
        except httpx.HTTPError:
            return False

    async def ensure(self) -> None:
        """Make sure the server answers, starting it here if that's possible. Problem if it can't."""
        if await self.answering():
            return
        if not self.can_start:
            raise Problem(f"Can't reach the Relay server at {self.url}. Whoever hosts it needs to start it.")
        async with self._starting:  # two button presses at once start one server
            if await self.answering():
                return
            if not self.ours:
                self._launch()
            deadline = time.monotonic() + SERVER_START_WAIT
            while time.monotonic() < deadline:
                if await self.answering():
                    self.problem = None
                    return
                if self.process.poll() is not None:  # it gave up: say why, in its own words
                    lines = [line for line in self.log if line.strip()][-6:]
                    self.problem = "The server stopped as it started:\n" + "\n".join(lines)
                    raise Problem(self.problem)
                await asyncio.sleep(0.3)
            raise Problem("The server is taking a long time to start. Its last lines are under Server.")

    def _launch(self) -> None:
        self.log.clear()
        self.problem = None
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # no extra black window
        self.process = subprocess.Popen(self.command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                                        creationflags=flags)
        threading.Thread(target=self._read, args=(self.process,), daemon=True).start()

    def _read(self, process: subprocess.Popen) -> None:
        for line in process.stdout:  # ends when the server stops
            if '"GET /health' not in line:  # the page's own checks every 1.5 seconds would bury everything else
                self.log.append(line.rstrip())

    async def stop(self) -> None:
        """Stop the server, if this app started it."""
        if not self.ours:
            return
        self.process.terminate()
        try:
            await asyncio.to_thread(self.process.wait, 10)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.process = None

    async def describe(self) -> dict:
        up = await self.answering()
        return {"url": self.url, "running": up, "ours": self.ours, "can_start": self.can_start,
                "starting": self._starting.locked() and not up, "problem": None if up else self.problem,
                "log": list(self.log)[-15:]}


# --- What the page sends ---

class NewProject(BaseModel):
    name: str = Field(max_length=100)
    your_name: str = Field(max_length=60)
    location: str
    use_existing: bool = False  # True: `location` itself is the project folder
    agents: list[str] = Field(default=[], max_length=10)  # coding agents to connect (connect.AGENTS keys)


class JoinProject(BaseModel):
    code: str = Field(max_length=20)
    your_name: str = Field(max_length=60)
    location: str
    folder_name: str = ""
    use_existing: bool = False
    agents: list[str] = Field(default=[], max_length=10)


def _existing_folder(place: Path) -> Path:
    """A folder the person already has, to use as the project folder."""
    if not place.is_dir():
        raise Problem(f"{place} isn't a folder on this computer. Choose one with Browse.")
    if _is_linked(place):
        raise Problem(f"{place} is already linked to a project.")
    if Path.home().is_relative_to(place):  # the home folder, or anything it sits in: C:\\Users, the whole drive
        raise Problem("Choose a folder for this project, not your whole home folder or drive.")
    return place


class StartSignIn(BaseModel):
    choose: bool = False  # "Use another account": Google asks which one


class ConnectAgent(BaseModel):
    agent: str = Field(max_length=40)


class Revoke(BaseModel):
    this_one: bool = False  # the laptop being revoked is this computer: stop syncing it here too


class Decision(BaseModel):
    path: str
    choice: str


class MomentIn(BaseModel):
    """A moment, as the page sends it: one of these. A time without a zone is this computer's time."""

    version: int | None = None
    time: str | None = None  # "2026-12-17T15:00", from the page's date and time box
    before_prompt: int | None = None
    before_task: int | None = None

    def moment(self) -> Moment | None:
        try:
            return history.moment(self.version, self.time, self.before_prompt, self.before_task)
        except history.BadMoment as e:
            raise Problem(str(e)) from None


class CopyIn(MomentIn):
    path: str = ""  # one file only; empty: the whole project


class RestoreIn(MomentIn):
    files: list[str] = Field(default=[], max_length=200)
    prompt: int | None = None
    task: int | None = None
    project: bool = False
    delete_new: bool = False
    reason: str = ""
    preview: bool = True  # True: only see what it would do


class AnswerRestore(BaseModel):
    approve: bool
    reason: str = ""
    for_others: bool = False


async def _ask(work):
    """Run one request to the server and turn failures into plain sentences."""
    try:
        return await work
    except Offline:
        raise Problem(f"Can't reach the Relay server at {server_url()}. Check that it's running.") from None
    except TooManyTries as e:
        raise Problem(f"{e} (wait {e.wait} seconds)") from None
    except Refused as e:
        raise Problem(str(e)) from None


def _link(folder: Path, project_id: UUID, server: str, token: str) -> None:
    try:
        link_folder(folder, project_id, server, token)
    except (config.InsecureServer, config.DifferentServer) as e:
        raise Problem(str(e)) from None


def _connect_agents(folder: Path, keys: list[str]) -> list[dict]:
    """Connect each chosen agent. A file that can't be changed doesn't stop the others, or the project."""
    done = []
    for key in connect.with_partners(keys):  # Grok Build brings Cursor (its app window uses Cursor's files)
        try:
            agent = connect.connect(folder, key)
            done.append({"agent": key, "name": agent.name, "ok": True, "message": agent.note})
        except connect.CantConnect as e:
            done.append({"agent": key, "name": key, "ok": False, "message": str(e)})
        except OSError as e:
            done.append({"agent": key, "name": key, "ok": False, "message": f"Couldn't write its settings: {e}"})
    return done


def _describe(entry: dict, s: Syncing | None) -> dict:
    folder = Path(entry["folder"])
    held = config.load(folder, HELD_FILE, {})
    unsent = config.load(folder, UNSENT_FILE, {})
    return {
        "id": entry["project_id"],
        "name": entry["name"],
        "code": entry["code"],
        "folder": str(folder),
        "folder_exists": folder.exists(),
        "syncing": bool(s and s.running),
        "problem": s.problem if s else None,
        "paused": [{"path": path, "summary": h.get("summary") or "", "yours": h.get("conflict_id") is not None}
                   for path, h in sorted(held.items())],
        "unsent": sorted(unsent),
        "log": list(s.log)[::-1] if s else [],  # newest first
        "agents": connect.connected(folder) if folder.exists() else {},
    }


# --- The app ---

class Answer(BaseModel):
    approve: bool


def create_app(token: str, allowed_hosts: set[str] | None = None, server: LocalServer | None = None,
               alert=None, page_url: str | None = None, check_every: float | None = CHECK_ACCOUNT_EVERY,
               stop_key: str | None = None) -> FastAPI:
    """The page and its buttons. `token` is the secret every button press must send.

    alert(title, text, open_url): how pop-ups are shown (popup.show, or a stand-in in tests).
    page_url: this page's address, so clicking a pop-up opens it.
    check_every: seconds between account checks in the background; None for none (tests call check_account).
    stop_key: the secret `relay app --stop` sends to POST /quit (kept in ~/.relay/app.json); None: no /quit.
    """
    show = alert if alert is not None else popup.show
    server = server or LocalServer()
    folders = Folders(alert=lambda pid, title, text: show(title, text, _page(pid)))
    picking = asyncio.Lock()  # one folder chooser at a time
    sign_ins: dict[str, dict] = {}  # Google sign-ins started here, by their `state`
    known: dict = {"me": None, "setup": {}, "restores": {}}  # the latest GET /me, each server's sign-in setup,
    #                                                          and restores waiting for your OK, by project
    seen_asking: set[str] = set()  # join requests already shown as a pop-up
    seen_restores: set[str] = set()  # restores already shown as a pop-up ("project:number")

    def _page(project_id: str | None = None) -> str | None:
        if page_url is None:
            return None
        return f"{page_url}?open={project_id}" if project_id else page_url

    async def setup(url: str):
        """Whether this server signs people in with Google. None if it can't be reached (asked again later)."""
        if url not in known["setup"]:
            try:
                async with ApiClient(url) as api:
                    known["setup"][url] = await api.sign_in_setup()
            except Offline:
                return None
            except Refused:  # an older server, from before sign-in
                known["setup"][url] = SignInSetup(google=False)
        return known["setup"][url]

    async def uses_google(url: str) -> bool:
        found = await setup(url)
        return bool(found and found.google)

    def account_for(url: str) -> dict:
        account = signed_in(url)
        if account is None:
            raise Problem("Sign in with Google first: projects belong to your Google account.")
        return account

    async def as_account(url: str, work):
        """Run work(api) with the account's token. A token the server forgot signs this computer out."""
        account = account_for(url)

        async def call():
            async with ApiClient(url, account["account_token"]) as api:
                try:
                    return await work(api)
                except NotLoggedIn:
                    _forget_account()
                    known["me"] = None
                    raise Problem("You've been signed out. Sign in with Google again.") from None

        return await _ask(call())

    async def key_works(project_id: str) -> bool:
        """Does this computer's saved key for the project still work? Unsure (offline) counts as yes."""
        login = config.load_token(project_id, home=relay_home())
        if login is None:
            return False
        try:
            async with ApiClient(login[0], login[1], UUID(project_id)) as api:
                await api.info()
        except NotLoggedIn:
            return False
        except (Offline, Refused):
            return True
        return True

    async def finish_join(url: str, joined: ProjectJoined, place: Path, wanted: str | None, use_existing: bool,
                          agents: list[str]) -> dict:
        """The owner said yes (or there was nobody to ask): make the folder, link it, and start syncing."""
        async def look():
            async with ApiClient(url, joined.device_token, joined.project_id) as api:
                return await api.info()

        info = await _ask(look())
        pid = str(joined.project_id)
        listed = next((p for p in known_projects() if p["project_id"] == pid), None)
        if listed is not None:
            if await key_works(pid):
                raise Problem(f"This computer is already in '{info.name}'. It's in your list.")
            # Its old key stopped working (removed, left, or this laptop revoked) and the owner let you back
            # in: the same folder carries on with the new key.
            await folders.stop(pid)
            folders.syncing.pop(pid, None)
            old_folder = Path(listed["folder"])
            if old_folder.is_dir():
                _link(old_folder, joined.project_id, url, joined.device_token)
                _remember({**listed, "name": info.name, "code": info.code})
                connected = _connect_agents(old_folder, agents)
                folders.start(pid)
                return {"id": pid, "code": info.code, "folder": str(old_folder), "name": info.name,
                        "agents": connected}
            _forget(pid)  # its folder is gone: make a new one, below
        if use_existing:
            folder = _existing_folder(place)  # its files are shared, and the project's files arrive in it
        else:
            folder = _free_folder(place, wanted or _clean_name(info.name, "project name"))
            folder.mkdir(parents=True, exist_ok=True)
        _link(folder, joined.project_id, url, joined.device_token)
        _remember({"project_id": pid, "name": info.name, "code": info.code, "folder": str(folder)})
        connected = _connect_agents(folder, agents)
        folders.start(pid)
        return {"id": pid, "code": info.code, "folder": str(folder), "name": info.name, "agents": connected}

    async def check_account() -> None:
        """Who's asking to join your projects, and has an owner answered you? Pop-ups for both."""
        url = server.url
        account = signed_in(url)
        if account is None:
            known["me"] = None
            return
        async with ApiClient(url, account["account_token"]) as api:
            try:
                me = await api.me()
            except NotLoggedIn:  # signed out somewhere else, or the server forgot this computer
                _forget_account()
                known["me"] = None
                return
            except (Offline, Refused):
                return
            known["me"] = me
            for asking in me.asking:
                if str(asking.request_id) not in seen_asking:
                    seen_asking.add(str(asking.request_id))
                    show(f"{asking.name} wants to join {asking.project_name}",
                         f"{asking.email} used the join code. Open Relay to accept or decline.", _page())
            for entry in waiting_joins():
                if entry["server_url"] != url or entry["status"] != "waiting":
                    continue
                try:
                    answer = await api.join_status(UUID(entry["request_id"]))
                except ValueError:  # a damaged joins.json: say so, and keep checking the others
                    _update_join(entry["request_id"], status="problem", problem="This request was damaged. Remove it and join again.")
                    continue
                except (Offline, NotLoggedIn):
                    return
                except Refused:  # the request is gone (the project was deleted)
                    _update_join(entry["request_id"], status="declined", problem="That project doesn't exist any more.")
                    continue
                if answer.status == "joined":
                    await _joined_later(url, entry, answer.joined)
                elif answer.status == "declined":
                    _update_join(entry["request_id"], status="declined")
                    show("Your request to join was declined", f"The owner of the project with code {entry['code']} "
                         "said no. Ask them if that's a mistake.", _page())

    async def check_restores() -> None:
        """Restores waiting for your OK, in each project: a card on the page, and one pop-up each."""
        for entry in known_projects():
            pid = entry["project_id"]
            login = config.load_token(pid, home=relay_home())
            if login is None:
                continue
            try:
                async with ApiClient(login[0], login[1], UUID(pid)) as api:
                    found = await api.restores(waiting_only=True)
            except (Offline, Refused, config.InsecureServer):
                continue  # try again next time; a server too old to know restores refuses (404)
            mine = [r for r in found.restores if r.for_you]
            known["restores"][pid] = [{"number": r.number, "by": r.requested_by, "what": history.restore_what(r),
                                       "reason": r.reason} for r in mine]
            for r in mine:
                key = f"{pid}:{r.number}"
                if key not in seen_restores:
                    seen_restores.add(key)
                    show(f"{r.requested_by} asks to restore files in {entry['name']}",
                         f"Restore #{r.number}: {history.restore_what(r)}. It waits for your OK. Open Relay to "
                         "approve or decline.", _page(pid))

    async def _joined_later(url: str, entry: dict, joined: ProjectJoined) -> None:
        try:
            made = await finish_join(url, joined, Path(entry["location"]), entry["folder_name"] or None,
                                     entry["use_existing"], entry.get("agents", []))
        except Problem as e:
            _update_join(entry["request_id"], status="problem", problem=str(e))
            return
        _save_joins([j for j in waiting_joins() if j["request_id"] != entry["request_id"]])
        show(f"You're in {made['name']}", f"The owner accepted you. The files are arriving in {made['folder']}.",
             _page(made["id"]))

    async def watch_account() -> None:
        while True:
            if folders.paused:  # paused: no checks either, so Relay stays quiet
                await asyncio.sleep(check_every)
                continue
            for check in (check_account, check_restores):
                try:
                    await check()
                except Exception:
                    logging.getLogger(__name__).exception("%s failed", check.__name__)
            await asyncio.sleep(check_every)

    async def open_relay():
        """Start the server if it's ours to start, then sync everything, like Google Drive does on opening."""
        if server.can_start:
            try:
                await server.ensure()
            except Problem:
                pass  # shown under Server on the page; folders still start and wait for it
        for entry in known_projects():
            folders.start(entry["project_id"])

    folders.paused = _paused_file().exists()  # still paused after a restart, until Resume

    @asynccontextmanager
    async def lifespan(_app):
        opening = asyncio.create_task(open_relay())  # in the background, so the page opens straight away
        watching = asyncio.create_task(watch_account() if check_every else asyncio.sleep(0))
        asyncio.get_running_loop().run_in_executor(None, tls.load)  # ready before anyone signs in
        yield
        for task in (opening, watching):
            task.cancel()
        await asyncio.gather(opening, watching, return_exceptions=True)
        await folders.stop_all()  # first, so pending changes reach the server
        await server.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.folders = folders
    app.state.check_account = check_account  # for tests: check now instead of waiting
    app.state.check_restores = check_restores
    app.state.exchange = supabase_access_token  # for tests: they swap in a pretend Supabase

    @app.middleware("http")
    async def only_this_page(request: Request, call_next):
        # The Host check stops other websites that point their own name at 127.0.0.1 ("DNS rebinding").
        if allowed_hosts is not None and request.headers.get("host") not in allowed_hosts:
            return JSONResponse({"error": "Open Relay from the link `relay app` printed."}, status_code=403)
        if request.url.path.startswith("/api/") and not secrets.compare_digest(
                request.headers.get("x-relay-token", ""), token):
            return JSONResponse({"error": "Open Relay from the link `relay app` printed."}, status_code=403)
        reply = await call_next(request)
        # No other website may show this app inside its own page (where it could trick a click).
        reply.headers["X-Frame-Options"] = "DENY"
        reply.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
        return reply

    @app.exception_handler(Problem)
    async def explain(_request, error: Problem):
        return JSONResponse({"error": str(error)}, status_code=400)

    # --- The website: a quiet "is Relay here?" (/hello), and the Sign in link (/start). ---
    # Browsers and ad blockers often stop a website's background requests to this computer, so /hello is
    # only a hint. /start is a plain link the person clicks, which browsers let through: this app checks
    # itself there, then sends the browser on to its own page. See planning/plan/relay_server/welcome.md.

    def website(request: Request) -> str | None:
        """The calling page's origin, if it's this computer's Relay server; else None."""
        parts = urlsplit(server.url)
        here = parts.hostname in ("127.0.0.1", "localhost")  # a server on this computer (testing)
        allowed = f"{parts.scheme}://{parts.netloc}" if parts.scheme == "https" or here else None
        origin = request.headers.get("origin")
        return origin if allowed and origin == allowed else None

    def let_in(origin: str | None, reply):
        if origin:
            reply.headers["Access-Control-Allow-Origin"] = origin
            reply.headers["Access-Control-Allow-Private-Network"] = "true"  # Chrome asks before a site reaches 127.0.0.1
        reply.headers["Vary"] = "Origin"
        reply.headers["Cache-Control"] = "no-store"
        return reply

    @app.options("/hello")
    async def may_i(request: Request):
        reply = JSONResponse({}, status_code=204 if website(request) else 403)
        reply.headers["Access-Control-Allow-Methods"] = "GET"
        return let_in(website(request), reply)

    @app.get("/hello")
    async def hello(request: Request):
        """Relay is here, and which laptop code it has (the website compares it with the server's)."""
        origin = website(request)
        account = signed_in(server.url) if origin else None
        return let_in(origin, JSONResponse({"app": "relay", "fingerprint": fingerprint(),
                                            "signed_in": account["email"] if account else None}))

    @app.get("/start")
    async def start(request: Request, signin_text: str = Query("", alias="signin"),
                    server_from: str | None = Query(None, alias="server"), to: str = Query("")):
        """Open this app's page: the website's Sign in link, and `relay app` when Relay already runs.

        From the website (server=...), first check this computer is set to that server and has the code it
        hands out; if not, say how to fix it. With signin=1 and nobody signed in, go straight to Google;
        otherwise to the page (or back to the admin page, with to=admin: the only other place it goes).
        Any website could send someone here, but that only opens their own Relay: nothing comes back to it,
        and the page can't be shown inside another site (the frame headers above).
        """
        signin = signin_text.strip().lower() in ("1", "true", "yes", "on")  # anything else: just open the page
        if server_from is not None:
            problem = await _start_problem(server_from)
            if problem:
                return HTMLResponse(_problem_page(*problem), status_code=409, headers={"Cache-Control": "no-store"})
        # to=admin: the admin page came here for this run's secret, so go back there with it.
        go = f"/admin#{token}" if to == "admin" else f"/#{token}"
        if signin and signed_in(server.url) is None:
            try:  # straight to Google: no page in between
                go = await app.state.begin_sign_in(request.url.port)
            except Problem:
                go = f"/?go=signin#{token}"  # the page tries again and shows what went wrong
        return RedirectResponse(go, status_code=303, headers={"Cache-Control": "no-store"})

    async def _start_problem(server_from: str) -> tuple[str, str, str] | None:
        """(title, explanation, command to run) if this computer can't sign in to `server_from`; else None."""
        mine, theirs = _origin(server.url), _origin(server_from[:300])
        if theirs is None or mine != theirs:
            # The address came in the link, so any website could have written it: show it, but never as a
            # command to run, so a stranger's site can't use this page to move someone's Relay to theirs.
            return ("Relay on this computer uses a different server",
                    f"It's set to {server.url}, but you came from {theirs or 'another website'}. If that's your "
                    "team's Relay server, run this with its address, then click Sign in again:",
                    "relay use-server <your team's server address>")
        wanted = await app.state.server_fingerprint(server.url)
        if wanted is False:
            return ("Relay can't reach its server",
                    f"Check your internet connection, then click Sign in again. The server is {server.url}.", "")
        if wanted is not None and wanted != fingerprint():
            return ("Relay on this computer is out of date",
                    "Run the install command again to update it, then click Sign in again:",
                    _install_command(server.url))
        return None

    app.state.server_fingerprint = _server_fingerprint  # for tests: they pretend to be the server
    app.state.quit = lambda: None  # run() makes this stop the program

    @app.post("/quit")
    async def quit_app(request: Request):
        """`relay app --stop`: finish like Ctrl+C (waiting changes are sent first). Needs the stop key, which
        only this person's files hold; a website can't send the header without the browser asking us first."""
        if not stop_key or not secrets.compare_digest(request.headers.get("x-relay-stop", ""), stop_key):
            return JSONResponse({"error": "Stop Relay with:  relay app --stop"}, status_code=403)
        app.state.quit()
        return {"ok": True, "pid": os.getpid()}  # the process to wait for (app.json's may be stale)

    @app.get("/")
    async def page():
        return FileResponse(PAGE, headers={"Cache-Control": "no-store"})

    @app.get("/admin")
    async def admin_page():
        return FileResponse(ADMIN_PAGE, headers={"Cache-Control": "no-store"})

    @app.get("/api/admin")
    async def admin_stats():
        """The operator's dev page, from the server, with this computer's account. Others get a plain no."""
        url = server.url
        account = account_for(url)

        async def call():
            async with ApiClient(url, account["account_token"]) as api:
                try:
                    return await api.admin_stats()
                except NotLoggedIn:
                    _forget_account()
                    known["me"] = None
                    raise Problem("You've been signed out. Sign in with Google again.") from None
                except Refused as e:
                    if e.status == 404:
                        raise Problem("This page is only for Relay's operator.") from None
                    raise

        return (await _ask(call())).model_dump(mode="json")

    @app.get("/api/state")
    async def state():
        url = server.url
        account = signed_in(url)
        found = await setup(url)
        me = known["me"] if account else None
        return {
            "server": await server.describe(),
            "paused": folders.paused,
            "default_location": str(Path.home()),  # each project is its own folder here
            "agent_choices": [{"key": a.key, "name": a.name, "file": a.file}
                              for a in (connect.AGENTS[key] for key in connect.OFFERED)],
            "projects": [{**_describe(e, folders.syncing.get(e["project_id"])),
                          "restores": known["restores"].get(e["project_id"], [])} for e in known_projects()],
            "google": None if found is None else found.google,  # None: the server can't be reached yet
            "account": {"email": account["email"], "name": account["name"]} if account else None,
            "asking": [a.model_dump(mode="json") for a in me.asking] if me else [],
            # Projects are the account's, not the computer's: the ones not set up here yet, to set up in one
            # click (a member joining again needs nobody's OK). Dec 22: a new laptop showed none.
            "elsewhere": [{"id": str(p.id), "name": p.name, "code": p.code, "owner": p.owner}
                          for p in (me.projects if me else [])
                          if str(p.id) not in {e["project_id"] for e in known_projects()}],
            "waiting": [{k: j[k] for k in ("request_id", "code", "asked_at", "status", "problem", "location")}
                        for j in waiting_joins() if j["server_url"] == url],
        }

    # --- Google sign-in ---

    @app.post("/api/sign-in")
    async def start_sign_in(request: Request, body: StartSignIn | None = None):
        return {"url": await begin_sign_in(request.url.port, choose=bool(body and body.choose))}

    async def begin_sign_in(port_number: int | None, choose: bool = False) -> str:
        """Start a Google sign-in; returns the Google address to send the browser to."""
        await server.ensure()
        url = server.url
        found = await setup(url)
        if found is None:
            raise Problem(f"Can't reach the Relay server at {url}. Check that it's running.")
        if not found.google:
            raise Problem("This Relay server doesn't have Google sign-in set up. Whoever hosts it adds "
                          "SUPABASE_URL and SUPABASE_ANON_KEY to its .env, then restarts it.")
        verifier, challenge = _pkce()
        state_key = secrets.token_urlsafe(24)
        now = time.monotonic()
        for old in [k for k, v in sign_ins.items() if now - v["started"] > SIGN_IN_WAIT]:
            del sign_ins[old]
        sign_ins[state_key] = {"verifier": verifier, "url": url, "started": now,
                               "supabase_url": found.supabase_url, "anon_key": found.anon_key}
        # Always 127.0.0.1, the address the page was opened on, so Supabase's allowed list needs one entry.
        port = f":{port_number}" if port_number else ""
        back = f"http://127.0.0.1{port}/sign-in/done/{state_key}"
        return account.authorize_url(found.supabase_url, back, challenge, choose=choose)

    app.state.begin_sign_in = begin_sign_in  # for tests: they pretend to be Google

    @app.get("/sign-in/done/{state_key}")
    async def sign_in_done(state_key: str, code: str = "", error: str = "", error_description: str = ""):
        """Where Google sign-in comes back to. Not under /api: it's opened by the browser, not the page.

        Only a sign-in this app started (a `state` it made, used once, within 10 minutes) counts,
        so another website can't sign this computer in to someone else's account.
        """
        def back(message: str) -> RedirectResponse:
            # With the page's secret after the #, like /start: a sign-in begun from the website (/start)
            # never opened the page first, so the browser may not have it yet.
            return RedirectResponse(f"/?signin={quote(message)}#{token}", status_code=303)

        pending = sign_ins.pop(state_key, None)
        if pending is None or time.monotonic() - pending["started"] > SIGN_IN_WAIT:
            return back("That sign-in expired. Try again.")
        if error or not code:
            return back(error_description or "Sign-in was cancelled.")
        try:
            access = await app.state.exchange(pending["supabase_url"], pending["anon_key"], code, pending["verifier"])

            async def swap():
                async with ApiClient(pending["url"]) as api:
                    return await api.sign_in(access)

            signed = await _ask(swap())
        except Problem as e:
            return back(str(e))
        _save_account(pending["url"], signed.account_token, signed.account.email, signed.account.name)
        known["me"] = None
        seen_asking.clear()
        return back("ok")

    @app.post("/api/sign-out")
    async def sign_out():
        url = server.url
        account = signed_in(url)
        if account is not None:
            try:
                async with ApiClient(url, account["account_token"]) as api:
                    await api.sign_out()
            except (Offline, Refused):
                pass  # signed out here either way
        _forget_account()
        known["me"] = None
        return {"ok": True}

    # --- Join requests ---

    @app.post("/api/requests/{request_id}")
    async def answer_request(request_id: UUID, body: Answer):
        decided = await as_account(server.url, lambda api: api.decide_request(request_id, body.approve))
        if known["me"] is not None:
            known["me"] = known["me"].model_copy(
                update={"asking": [a for a in known["me"].asking if a.request_id != request_id]})
        return {"status": decided.status}

    @app.post("/api/waiting/{request_id}/remove")
    async def remove_waiting(request_id: str):
        _save_joins([j for j in waiting_joins() if j["request_id"] != request_id])
        return {"ok": True}

    # --- Server ---

    @app.post("/api/server/start")
    async def start_server():
        await server.ensure()
        return {"ok": True}

    @app.post("/api/server/stop")
    async def stop_server():
        if not server.ours:
            raise Problem("Relay didn't start this server, so it won't stop it. Stop it where it was started.")
        await server.stop()
        return {"ok": True}

    @app.post("/api/pick-folder")
    async def pick_folder():
        if picking.locked():
            raise Problem("A folder chooser is already open. It may be behind the browser.")
        async with picking:
            return {"path": await asyncio.to_thread(_pick_folder)}

    # --- Projects ---

    @app.post("/api/projects")
    async def create(body: NewProject):
        name = _clean_name(body.name, "project name")
        your_name = _clean_name(body.your_name, "your name")
        if body.use_existing:
            folder = _existing_folder(_location(body.location))
        else:
            place = _location(body.location)
            if _is_linked(place / name):  # made twice, say by a double click
                raise Problem(f"{place / name} is already linked to a project. Choose another name or place.")
            # Always a new, empty folder: a project called "Documents" must not share your Documents.
            folder = _free_folder(place, name)
        await server.ensure()  # starts it here if this computer hosts it
        url = server.url

        if await uses_google(url):
            made = await as_account(url, lambda api: api.create_owned_project(name, your_name))
        else:  # a server without sign-in: plain codes (dev_mode)
            async def make():
                async with ApiClient(url) as api:
                    return await api.create_project(name, your_name)

            made = await _ask(make())
        folder.mkdir(parents=True, exist_ok=True)
        _link(folder, made.project_id, url, made.device_token)
        pid = str(made.project_id)
        _remember({"project_id": pid, "name": name, "code": made.code, "folder": str(folder)})
        connected = _connect_agents(folder, body.agents)
        folders.start(pid)
        return {"id": pid, "code": made.code, "folder": str(folder), "agents": connected}

    @app.post("/api/join")
    async def join(body: JoinProject):
        your_name = _clean_name(body.your_name, "your name")
        place = _location(body.location)
        if body.use_existing:
            _existing_folder(place)  # check before joining, so a bad folder doesn't leave a half-made member
        wanted = _clean_name(body.folder_name, "folder name") if body.folder_name.strip() else None
        code = body.code.strip()
        if not code:
            raise Problem("Type the join code a teammate gave you.")
        await server.ensure()
        url = server.url

        if not await uses_google(url):  # a server without sign-in: plain codes join straight away
            async def enter():
                async with ApiClient(url) as api:
                    return await api.join(code, your_name)

            joined = await _ask(enter())
            return {**await finish_join(url, joined, place, wanted, body.use_existing, body.agents), "waiting": False}

        answer = await as_account(url, lambda api: api.ask_to_join(code, your_name))
        if answer.status == "joined":  # already a member (another laptop of yours)
            return {**await finish_join(url, answer.joined, place, wanted, body.use_existing, body.agents),
                    "waiting": False}
        others = [j for j in waiting_joins() if j["request_id"] != str(answer.request_id)]
        _save_joins([*others, {
            "request_id": str(answer.request_id), "server_url": url, "code": code.upper(), "your_name": your_name,
            "location": str(place), "folder_name": wanted or "", "use_existing": body.use_existing,
            "agents": [a for a in dict.fromkeys(body.agents) if a in connect.AGENTS],  # connected once let in
            "asked_at": time.strftime("%Y-%m-%d %H:%M"), "status": "waiting", "problem": None,
        }])
        return {"waiting": True, "request_id": str(answer.request_id)}

    # --- Pause, Resume, Quit: the buttons at the top of the page ---

    @app.post("/api/pause")
    async def pause():
        """Stop all syncing (waiting changes are sent first) and the background checks, until Resume."""
        folders.paused = True
        _paused_file().touch()
        await folders.stop_all()
        return {"paused": True}

    @app.post("/api/resume")
    async def resume():
        folders.paused = False
        _paused_file().unlink(missing_ok=True)
        for entry in known_projects():
            folders.start(entry["project_id"])
        return {"paused": False}

    @app.post("/api/quit")
    async def quit_from_page():
        """Quit Relay: syncing stops (waiting changes are sent first) and the program ends."""
        app.state.quit()
        return {"ok": True}

    @app.post("/api/projects/{project_id}/start")
    async def start(project_id: str):
        if folders.paused:
            raise Problem("Relay is paused. Click Resume syncing at the top first.")
        folders.start(project_id)
        return {"ok": True}

    @app.post("/api/projects/{project_id}/stop")
    async def stop(project_id: str):
        _find(project_id)
        await folders.stop(project_id)
        return {"ok": True}

    @app.post("/api/projects/{project_id}/open")
    async def open_folder(project_id: str):
        folder = Path(_find(project_id)["folder"])
        if not folder.exists():
            raise Problem(f"{folder} is missing.")
        _open_in_file_manager(folder)
        return {"ok": True}

    @app.post("/api/projects/{project_id}/connect")
    async def connect_agent(project_id: str, body: ConnectAgent):
        """Connect a coding agent to a project you're already in."""
        folder = Path(_find(project_id)["folder"])
        if not folder.exists():
            raise Problem(f"{folder} is missing.")
        done, *partners = _connect_agents(folder, [body.agent])
        if not done["ok"]:
            raise Problem(done["message"])
        for also in partners:  # Grok Build: Cursor too, for its app window
            done["message"] += (f" Also connected {also['name']}, whose settings its app window uses."
                                if also["ok"] else f" {also['name']}, whose settings its app window uses, "
                                f"wasn't connected: {also['message']}")
        return done

    @app.post("/api/projects/{project_id}/disconnect")
    async def disconnect_agent(project_id: str, body: ConnectAgent):
        """Take Relay's MCP server and hooks out of a coding agent's settings in this project's folder."""
        folder = Path(_find(project_id)["folder"])
        if not folder.exists():
            raise Problem(f"{folder} is missing.")
        try:
            agent = connect.disconnect(folder, body.agent)
        except connect.CantConnect as e:
            raise Problem(str(e)) from None
        except OSError as e:
            raise Problem(f"Couldn't change its settings: {e}") from None
        return {"agent": agent.key, "name": agent.name}

    @app.post("/api/projects/{project_id}/remove")
    async def remove(project_id: str):
        """Stop syncing and take it off the list. The folder and its files stay."""
        _find(project_id)
        await folders.stop(project_id)
        folders.syncing.pop(project_id, None)
        _forget(project_id)
        return {"ok": True}

    @app.post("/api/projects/{project_id}/resolve")
    async def resolve(project_id: str, body: Decision):
        if body.choice not in ("mine", "theirs"):
            raise Problem("Choose mine or theirs.")
        folder = Path(_find(project_id)["folder"])
        held = config.load(folder, HELD_FILE, {}).get(body.path)
        if held is None:
            raise Problem(f"{body.path} isn't paused any more.")
        if held.get("conflict_id") is None:
            raise Problem(f"{body.path} is waiting on someone else's decision.")
        login = config.load_token(project_id, home=relay_home())
        if login is None:
            raise Problem("This computer has no key for that project. Join it again.")

        async def decide():
            async with ApiClient(login[0], login[1], UUID(project_id)) as api:
                return await api.resolve(UUID(held["conflict_id"]), ResolveConflict(choice=body.choice))

        decided = await _ask(decide())
        s = folders.syncing.get(project_id)
        if s:
            s.note(f"You chose {decided.choice} for {body.path}.")
        return {"choice": decided.choice}

    async def member_call(project_id: str, work):
        """Ask the server something about one project, with this computer's key for it.

        The panel's routes below are asked only while that project's panel is open,
        so the page's frequent refresh stays on this computer.
        """
        _find(project_id)
        login = config.load_token(project_id, home=relay_home())
        if login is None:
            raise Problem("This computer has no key for that project. Join it again.")

        async def call():
            async with ApiClient(login[0], login[1], UUID(project_id)) as api:
                return await work(api)

        return await _ask(call())

    async def as_member(project_id: str, work):
        """member_call, with the answer as JSON for the page."""
        return (await member_call(project_id, work)).model_dump(mode="json")

    @app.get("/api/projects/{project_id}/team")
    async def team(project_id: str):
        """Who's working in this project right now: agents, what they're doing, and the files they hold."""
        return await as_member(project_id, lambda api: api.board())

    @app.get("/api/projects/{project_id}/notes")
    async def notes(project_id: str):
        """The board: decisions, open work and recent history, the same short list agents get from recall."""
        return await as_member(project_id, lambda api: api.note_list(Recall()))

    @app.get("/api/projects/{project_id}/notes/{number}")
    async def note(project_id: str, number: int):
        """One note in full: its text, answer, source, results, flags."""
        found = await as_member(project_id, lambda api: api.open_notes([number]))
        if not found["notes"]:
            raise Problem(f"There's no note #{number} in this project.")
        return found["notes"][0]

    # --- The ⋯ menu: Settings (yours), Version control, Owner settings ---

    @app.get("/api/projects/{project_id}/settings")
    async def project_settings(project_id: str):
        """The project's settings, its owner, whether you may change them, its members, and your prompt sharing."""
        async def look(api):
            now, sharing, info = await api.settings(), await api.prompt_sharing(), await api.info()
            return {**now.model_dump(mode="json"), "share_prompts": sharing.share,
                    "members": [m.name for m in info.members], "version": info.version}

        return await member_call(project_id, look)

    @app.post("/api/projects/{project_id}/settings")
    async def change_project_settings(project_id: str, body: ProjectSettings):
        """Owner settings: the server refuses anyone else (anyone may, in a project with no owner)."""
        return await as_member(project_id, lambda api: api.change_settings(body))

    # --- People: everyone sees who's in it and their own laptops; the owner removes people and deletes it ---

    async def gone_from_here(project_id: str) -> None:
        """This computer's key no longer works for the project: stop syncing it and take it off the list."""
        await folders.stop(project_id)
        folders.syncing.pop(project_id, None)
        _forget(project_id)

    @app.get("/api/projects/{project_id}/people")
    async def project_people(project_id: str):
        return await as_member(project_id, lambda api: api.people())

    @app.post("/api/projects/{project_id}/people/{member_id}/remove")
    async def remove_person(project_id: str, member_id: UUID):
        return await as_member(project_id, lambda api: api.remove_member(member_id))

    @app.post("/api/projects/{project_id}/laptops/{device_id}/revoke")
    async def revoke_laptop(project_id: str, device_id: UUID, body: Revoke):
        done = await as_member(project_id, lambda api: api.revoke_laptop(device_id))
        if body.this_one:
            await gone_from_here(project_id)
        return {**done, "gone": body.this_one}

    @app.post("/api/projects/{project_id}/leave")
    async def leave_project(project_id: str):
        done = await as_member(project_id, lambda api: api.leave())
        await gone_from_here(project_id)
        return {**done, "gone": True}

    @app.post("/api/projects/{project_id}/delete")
    async def delete_project(project_id: str, body: DeleteProject):
        done = await as_member(project_id, lambda api: api.delete_project(body.code))
        await gone_from_here(project_id)
        return {**done, "gone": True}

    @app.post("/api/projects/{project_id}/prompts")
    async def share_prompts(project_id: str, body: PromptSharing):
        return await as_member(project_id, lambda api: api.change_prompt_sharing(body.share))

    @app.get("/api/projects/{project_id}/files")
    async def project_files(project_id: str):
        """Every file's path now, for picking one."""
        found = await member_call(project_id, lambda api: api.files())
        return {"version": found.version, "paths": sorted(f.path for f in found.files)}

    @app.get("/api/projects/{project_id}/history")
    async def file_history(project_id: str, path: str):
        return await as_member(project_id, lambda api: api.file_history(path.strip()))

    @app.get("/api/projects/{project_id}/old")
    async def old_version(project_id: str, path: str, version: int):
        """One file's content as of a version, to read in the page."""
        async def read(api):
            snap = await api.snapshot(Moment(version=version), path)
            if not snap.files:
                raise Problem(f"{path} didn't exist at version {version}.")
            [old] = snap.files
            try:
                data = await history.read_version(api, old)
            except history.CantCopy as e:
                raise Problem(str(e)) from None
            return {"path": path, "version": old.version, "author": old.author, "text": history.as_text(data, 200_000)}

        return await member_call(project_id, read)

    @app.post("/api/projects/{project_id}/copy")
    async def open_copy(project_id: str, body: CopyIn):
        """Open a moment as a copy: a separate folder next to the project that never syncs. Then show it."""
        folder = Path(_find(project_id)["folder"])
        when = body.moment()
        if when is None:
            raise Problem("Choose the moment to copy.")
        try:
            snap, written = await member_call(
                project_id, lambda api: history.open_copy(api, folder, when, path=body.path.strip() or None))
        except history.CantCopy as e:
            raise Problem(str(e)) from None
        try:
            _open_in_file_manager(written)
        except OSError:
            pass  # it's made either way; the page shows where
        return {"folder": str(written), "files": len(snap.files), "moment": snap.moment, "at_version": snap.at_version}

    @app.get("/api/projects/{project_id}/restores")
    async def restores(project_id: str):
        return await as_member(project_id, lambda api: api.restores())

    @app.post("/api/projects/{project_id}/restores")
    async def ask_restore(project_id: str, body: RestoreIn):
        """A preview (body.preview), or the request itself."""
        try:
            scope = RestoreScope(files=[f.strip() for f in body.files if f.strip()], prompt=body.prompt,
                                 task=body.task, project=body.project)
        except ValidationError:
            raise Problem("Choose what to restore: files, a prompt, a task or the whole project.") from None
        request = RestoreRequest(scope=scope, moment=body.moment(), delete_new=body.delete_new,
                                 reason=body.reason.strip()[:500], preview_only=body.preview)
        found = await as_member(project_id, lambda api: api.ask_restore(request))
        if not body.preview:
            await check_restores()
        return found

    @app.post("/api/projects/{project_id}/restores/{number}/answer")
    async def answer_restore(project_id: str, number: int, body: AnswerRestore):
        answer = RestoreAnswer(approve=body.approve, reason=body.reason.strip()[:500], for_others=body.for_others)
        found = await as_member(project_id, lambda api: api.answer_restore(number, answer))
        await check_restores()
        return found

    @app.post("/api/projects/{project_id}/restores/{number}/cancel")
    async def cancel_restore(project_id: str, number: int):
        found = await as_member(project_id, lambda api: api.cancel_restore(number))
        await check_restores()
        return found

    return app


def _update_join(request_id: str, **changes) -> None:
    _save_joins([{**j, **changes} if j["request_id"] == request_id else j for j in waiting_joins()])



def _paused_file() -> Path:
    """Saved while Relay is paused, so it stays paused after a restart."""
    folder = relay_home() / ".relay"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "paused"


# --- The Sign in link's checks (see /start) ---

def _origin(url: str) -> str | None:
    """scheme://host[:port] of an http(s) address, lowercased, without a default port; None for anything else."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    if port is None or port == {"http": 80, "https": 443}[parts.scheme]:
        return f"{parts.scheme}://{host}"
    return f"{parts.scheme}://{host}:{port}"


async def _server_fingerprint(url: str) -> str | None | bool:
    """The laptop code the server hands out; None if it's too old to say; False if it can't be reached."""
    try:
        async with httpx.AsyncClient(timeout=15, verify=tls.context(url)) as http:
            reply = await http.get(url.rstrip("/") + "/fingerprint")
    except httpx.HTTPError:
        return False
    if reply.status_code == 404:
        return None  # a server from before the check: nothing to compare
    try:
        return str(reply.json()["fingerprint"]) if reply.status_code == 200 else False
    except (ValueError, KeyError, TypeError):
        return False


def _install_command(server_url: str) -> str:
    if sys.platform == "win32":
        return f"irm {server_url.rstrip('/')}/install.ps1 | iex"
    return f"curl -fsSL {server_url.rstrip('/')}/install.sh | sh"


def _problem_page(title: str, text: str, command: str) -> str:
    """A small page for /start when Relay can't go on. Everything shown is escaped."""
    from html import escape

    box = f'<pre>{escape(command)}</pre>' if command else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Relay</title>
<style>
  body {{ margin: 0; font: 15px/1.5 "Segoe UI", system-ui, -apple-system, sans-serif; color: #1f2328;
         display: grid; place-items: center; min-height: 100vh; background: #f3f5f8; }}
  main {{ background: #fff; border: 1px solid #e3e6ea; border-radius: 12px; padding: 28px 30px; max-width: 560px; }}
  h1 {{ font-size: 22px; margin: 0 0 10px; }}
  p {{ color: #5f6670; margin: 0 0 14px; }}
  pre {{ background: #1f2328; color: #f2f2f2; padding: 12px 14px; border-radius: 8px; overflow-x: auto; margin: 0; }}
</style></head>
<body><main><h1>{escape(title)}</h1><p>{escape(text)}</p>{box}</main></body></html>"""


def _free_port(wanted: int = LOCAL_APP_PORT) -> int:
    """LOCAL_APP_PORT if it's free, so the website can find Relay; else any free port (then it can't)."""
    for port in (wanted, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return s.getsockname()[1]
    raise OSError("No free port on this computer.")


def run(open_browser: bool = True, hidden: bool = False) -> None:
    """Start the app on this computer only, and open it in the browser. If Relay already runs, open that one.

    hidden: started by `relay app --background`. Then only port 47621 will do: on another port nobody could
    find it (the website looks at 47621) or stop it, so it would run unseen. Another start won the race, or
    another program has the port: say so in the log and finish.
    """
    import uvicorn

    from relay_cli import background

    if background.running():
        link = f"http://127.0.0.1:{LOCAL_APP_PORT}/start"
        print(f"Relay is already running on this computer.\n  Open it: {link}")
        if open_browser:
            webbrowser.open(link)
        return
    port = _free_port()
    if hidden and port != LOCAL_APP_PORT:
        print(f"Port {LOCAL_APP_PORT} is in use by another program (or another Relay just started), so this "
              "hidden Relay isn't starting. Run `relay app` to open Relay.")
        raise SystemExit(1)
    token = secrets.token_urlsafe(24)
    stop_key = background.new_stop_key()
    link = f"http://127.0.0.1:{port}/#{token}"  # after #, so the secret is never sent in a request line
    app = create_app(token, {f"127.0.0.1:{port}", f"localhost:{port}"}, page_url=f"http://127.0.0.1:{port}/",
                     stop_key=stop_key)
    # Open browser connections get 10 seconds to finish, so a page left open can't hold up stopping.
    program = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                            timeout_graceful_shutdown=10))

    def quit_now() -> None:
        program.should_exit = True
        # If finishing ever hangs, end anyway: a stopped Relay that never exits holds its files open,
        # and the installer can't replace them. Waiting changes are sent again at the next start.
        backstop = threading.Timer(30.0, os._exit, [0])
        backstop.daemon = True  # never what keeps Relay running after it finished normally
        backstop.start()

    app.state.quit = quit_now
    print(f"Relay is open at:\n  {link}\nKeep this window open. Press Ctrl+C to stop syncing and close Relay.")
    if open_browser:
        threading.Timer(1.0, webbrowser.open, [link]).start()
    main_one = port == LOCAL_APP_PORT  # the one the website and `relay app --stop` talk to
    if main_one:
        background.remember(stop_key)
    try:
        program.run()
    finally:
        if main_one:
            background.forget(stop_key)
