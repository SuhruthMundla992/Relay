"""The Relay app: a page in your browser that does what the relay commands do. See plan/relay_cli/local_app.md.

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
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from relay_cli import config
from relay_cli.api_client import ApiClient, Refused, TooManyTries
from relay_cli.daemon import SETTINGS_FILE, link_folder, relay_home, run_folder
from relay_cli.main import DEFAULT_SERVER
from relay_cli.sync_engine import HELD_FILE, UNSENT_FILE, Offline
from relay_core.schemas import ResolveConflict

FOLDERS_FILE = "folders.json"  # in ~/.relay/: which folders this computer has linked
PAGE = Path(__file__).with_name("app_page") / "index.html"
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
    """The server this computer already uses, else RELAY_SERVER, else this computer's own server."""
    login = config.load(relay_home(), config.LOGIN_FILE, None) or {}
    return login.get("server_url") or os.environ.get("RELAY_SERVER") or DEFAULT_SERVER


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
        raise Problem("The location must be a full path, like C:\\Users\\you\\Relay.")
    return place


def _is_linked(folder: Path) -> bool:
    return (folder / ".relay" / SETTINGS_FILE).exists()


def _free_folder(place: Path, name: str) -> Path:
    """place/name, or place/name (2) and so on, so a join never lands in a folder that already has files."""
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

    def __init__(self) -> None:
        self.syncing: dict[str, Syncing] = {}

    def get(self, project_id: str) -> Syncing:
        folder = Path(_find(project_id)["folder"])
        current = self.syncing.get(project_id)
        if current is None or current.folder != folder:
            current = self.syncing[project_id] = Syncing(folder)
        return current

    def start(self, project_id: str) -> None:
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
        s.task = asyncio.create_task(run_folder(s.folder, notify=s.note))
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
            async with httpx.AsyncClient(timeout=1.0) as client:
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


class JoinProject(BaseModel):
    code: str = Field(max_length=20)
    your_name: str = Field(max_length=60)
    location: str
    folder_name: str = ""
    use_existing: bool = False


def _existing_folder(place: Path) -> Path:
    """A folder the person already has, to use as the project folder."""
    if not place.is_dir():
        raise Problem(f"{place} isn't a folder on this computer. Choose one with Browse.")
    if _is_linked(place):
        raise Problem(f"{place} is already linked to a project.")
    if place == Path.home() or place.parent == place:
        raise Problem("Choose a folder for this project, not your whole home folder or drive.")
    return place


class Decision(BaseModel):
    path: str
    choice: str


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
    }


# --- The app ---

def create_app(token: str, allowed_hosts: set[str] | None = None, server: LocalServer | None = None) -> FastAPI:
    """The page and its buttons. `token` is the secret every button press must send."""
    folders = Folders()
    server = server or LocalServer()
    picking = asyncio.Lock()  # one folder chooser at a time

    async def open_relay():
        """Start the server if it's ours to start, then sync everything, like Google Drive does on opening."""
        if server.can_start:
            try:
                await server.ensure()
            except Problem:
                pass  # shown under Server on the page; folders still start and wait for it
        for entry in known_projects():
            folders.start(entry["project_id"])

    @asynccontextmanager
    async def lifespan(_app):
        opening = asyncio.create_task(open_relay())  # in the background, so the page opens straight away
        yield
        opening.cancel()
        await asyncio.gather(opening, return_exceptions=True)
        await folders.stop_all()  # first, so pending changes reach the server
        await server.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.folders = folders

    @app.middleware("http")
    async def only_this_page(request: Request, call_next):
        # The Host check stops other websites that point their own name at 127.0.0.1 ("DNS rebinding").
        if allowed_hosts is not None and request.headers.get("host") not in allowed_hosts:
            return JSONResponse({"error": "Open Relay from the link `relay app` printed."}, status_code=403)
        if request.url.path.startswith("/api/") and not secrets.compare_digest(
                request.headers.get("x-relay-token", ""), token):
            return JSONResponse({"error": "Open Relay from the link `relay app` printed."}, status_code=403)
        return await call_next(request)

    @app.exception_handler(Problem)
    async def explain(_request, error: Problem):
        return JSONResponse({"error": str(error)}, status_code=400)

    @app.get("/")
    async def page():
        return FileResponse(PAGE, headers={"Cache-Control": "no-store"})

    @app.get("/api/state")
    async def state():
        return {
            "server": await server.describe(),
            "default_location": str(Path.home() / "Relay"),
            "projects": [_describe(e, folders.syncing.get(e["project_id"])) for e in known_projects()],
        }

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

    @app.post("/api/projects")
    async def create(body: NewProject):
        name = _clean_name(body.name, "project name")
        your_name = _clean_name(body.your_name, "your name")
        if body.use_existing:
            folder = _existing_folder(_location(body.location))
        else:
            folder = _location(body.location) / name
            if _is_linked(folder):
                raise Problem(f"{folder} is already linked to a project. Choose another name or place.")
        await server.ensure()  # starts it here if this computer hosts it
        url = server.url

        async def make():
            async with ApiClient(url) as api:
                return await api.create_project(name, your_name)

        made = await _ask(make())
        folder.mkdir(parents=True, exist_ok=True)  # an existing folder is fine: its files are shared
        _link(folder, made.project_id, url, made.device_token)
        pid = str(made.project_id)
        _remember({"project_id": pid, "name": name, "code": made.code, "folder": str(folder)})
        folders.start(pid)
        return {"id": pid, "code": made.code, "folder": str(folder)}

    @app.post("/api/join")
    async def join(body: JoinProject):
        your_name = _clean_name(body.your_name, "your name")
        place = _location(body.location)
        if body.use_existing:
            _existing_folder(place)  # check before joining, so a bad folder doesn't leave a half-made member
        wanted = _clean_name(body.folder_name, "folder name") if body.folder_name.strip() else None
        if not body.code.strip():
            raise Problem("Type the join code a teammate gave you.")
        await server.ensure()
        url = server.url

        async def enter():
            async with ApiClient(url) as api:
                joined = await api.join(body.code.strip(), your_name)
            async with ApiClient(url, joined.device_token, joined.project_id) as api:
                return joined, await api.info()

        joined, info = await _ask(enter())
        pid = str(joined.project_id)
        if any(p["project_id"] == pid for p in known_projects()):
            raise Problem(f"This computer is already in '{info.name}'. It's in your list.")
        if body.use_existing:
            folder = place  # its files are shared, and the project's files arrive in it
        else:
            folder = _free_folder(place, wanted or _clean_name(info.name, "project name"))
            folder.mkdir(parents=True, exist_ok=True)
        _link(folder, joined.project_id, url, joined.device_token)
        _remember({"project_id": pid, "name": info.name, "code": info.code, "folder": str(folder)})
        folders.start(pid)
        return {"id": pid, "code": info.code, "folder": str(folder)}

    @app.post("/api/projects/{project_id}/start")
    async def start(project_id: str):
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

    return app


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(open_browser: bool = True) -> None:
    """Start the app on this computer only, and open it in the browser."""
    import uvicorn

    port = _free_port()
    token = secrets.token_urlsafe(24)
    link = f"http://127.0.0.1:{port}/#{token}"  # after #, so the secret is never sent in a request line
    app = create_app(token, {f"127.0.0.1:{port}", f"localhost:{port}"})
    print(f"Relay is open at:\n  {link}\nKeep this window open. Press Ctrl+C to stop syncing and close Relay.")
    if open_browser:
        threading.Timer(1.0, webbrowser.open, [link]).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
