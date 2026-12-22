"""The daemon's local state on disk. See planning/plan/relay_cli/config.md.

State, not history: each file in .relay/ holds what is true right now, and
every save overwrites it. Saves go through files.write_atomic, so a crash
leaves the old version or the new one, never half of each.

Only the running daemon writes state. A command run while the daemon is up
(like `relay mode review`) asks the daemon to make the change instead.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from relay_cli.files import STATE_DIR, write_atomic

log = logging.getLogger(__name__)

LOGIN_FILE = "login.json"
DAEMON_FILE = "daemon.json"
SERVER_FILE = "server.json"  # the server `relay use-server` chose (the installer runs it)
LOCAL_SERVER = "http://127.0.0.1:8000"  # this computer's own server, for trying Relay alone


class DaemonAlreadyRunning(Exception):
    """Another daemon is already running for this project folder."""


class DifferentServer(Exception):
    """login.json already has tokens for another server."""


class InsecureServer(Exception):
    """The server's address isn't encrypted."""


# --- Project state: <project>/.relay/<name> ---

def _fresh(default: Any) -> Any:
    import copy

    return copy.deepcopy(default)


def load(project_root: Path, name: str, default: Any) -> Any:
    """Read one state file. Missing gives `default`; damaged gives `default` plus a warning."""
    path = _state_path(project_root, name)
    if not path.exists():
        return _fresh(default)  # a fresh copy, so callers can't change the default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:  # broken JSON, or bytes that aren't UTF-8
        broken = path.with_name(f"{name}.broken-{int(time.time())}")
        path.replace(broken)  # keep it for debugging
        log.warning("Relay's saved state in %s was damaged; kept a copy as %s and started fresh.", name, broken.name)
        return _fresh(default)


def save(project_root: Path, name: str, data: Any) -> None:
    """Write one state file, replacing what was there."""
    _write_json(project_root, _state_path(project_root, name), data)


# --- Login: ~/.relay/login.json, one per laptop ---

def load_token(project_id: str, home: Path | None = None) -> tuple[str, str] | None:
    """(server URL, your token for this project), or None if you haven't joined it."""
    login = load(home or Path.home(), LOGIN_FILE, None)
    if not login or project_id not in login.get("projects", {}):
        return None
    server_url = check_server_url(login["server_url"])  # again, in case the file was edited by hand
    return server_url, login["projects"][project_id]


def check_same_server(server_url: str, home: Path | None = None) -> None:
    """Raise DifferentServer if this computer's saved tokens are for another server.

    Ask before creating or joining a project, not only when saving its token: checked too late,
    the server has already added the person, who then can't get in (Dec 20 two-computer test)."""
    server_url = check_server_url(server_url)
    saved_url = (load(home or Path.home(), LOGIN_FILE, None) or {}).get("server_url")
    if saved_url and saved_url != server_url:
        # Switching would send the tokens already saved to a new server.
        raise DifferentServer(f"You're already using {saved_url}, so Relay didn't switch to {server_url}.")


def save_login(project_id: str, token: str, server_url: str, home: Path | None = None) -> None:
    """Add (or replace) one project's token, keeping the others."""
    home = home or Path.home()
    server_url = check_server_url(server_url)
    check_same_server(server_url, home)
    login = load(home, LOGIN_FILE, None) or {}
    projects = {**login.get("projects", {}), project_id: token}
    path = _state_path(home, LOGIN_FILE)
    _write_json(home, path, {"server_url": server_url, "projects": projects})
    try:
        os.chmod(path, 0o600)  # readable only by you (macOS/Linux; Windows home folders are private already)
    except OSError:
        pass


def default_server(home: Path | None = None) -> str:
    """RELAY_SERVER, else the server `relay use-server` chose, else this computer's own server."""
    return os.environ.get("RELAY_SERVER") or _chosen_server(home or Path.home()) or LOCAL_SERVER


def _chosen_server(home: Path) -> str | None:
    saved = load(home, SERVER_FILE, None)
    url = saved.get("server_url") if isinstance(saved, dict) else None
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        return check_server_url(url.strip())  # a hand-edited http:// address would send tokens unencrypted
    except InsecureServer:
        log.warning("Relay ignored %s: %s isn't an https address.", SERVER_FILE, url)
        return None


def choose_server(url: str, home: Path | None = None) -> str:
    """Make `url` the server Relay uses from now on. Refused if this computer's projects are on another."""
    url = check_server_url(url)
    check_same_server(url, home)
    save(home or Path.home(), SERVER_FILE, {"server_url": url})
    return url


def check_server_url(url: str) -> str:
    """Tokens may only travel over HTTPS (TLS), unless the server is on this laptop."""
    from urllib.parse import urlsplit  # here: the hooks load this file, and most don't need it

    parts = urlsplit(url)
    on_this_laptop = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if not parts.hostname or not (parts.scheme == "https" or (parts.scheme == "http" and on_this_laptop)):
        raise InsecureServer(f"{url} must start with https://, so your token stays private.")
    return url.rstrip("/")


# --- One daemon per folder ---

def running_daemon(project_root: Path) -> dict | None:
    """{pid, port, token} of the daemon running for this folder, or None."""
    info = load(project_root, DAEMON_FILE, None)
    if info and _pid_alive(info.get("pid", -1)):
        return info
    return None  # not running, or a leftover from a crash


def claim_daemon(project_root: Path, port: int) -> str:
    """Call once when the daemon starts. Returns a token commands must send it."""
    if running_daemon(project_root):
        raise DaemonAlreadyRunning("Relay is already running for this folder")
    token = os.urandom(16).hex()  # so other programs on the laptop can't send it commands
    save(project_root, DAEMON_FILE, {"pid": os.getpid(), "port": port, "token": token})
    return token


def release_daemon(project_root: Path) -> None:
    """Call when the daemon stops cleanly."""
    _state_path(project_root, DAEMON_FILE).unlink(missing_ok=True)


# --- Helpers ---

def _state_path(root: Path, name: str) -> Path:
    if not name or "/" in name or "\\" in name or name.startswith("."):
        raise ValueError(f"not a state file name: {name!r}")
    return root / STATE_DIR / name


def _write_json(root: Path, path: Path, data: Any) -> None:
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"  # readable, and the same order every time
    write_atomic(root, path, text.encode("utf-8"))


def _pid_alive(pid: int) -> bool:
    """Is a process with this id still running?"""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        return _pid_alive_windows(pid)
    try:
        os.kill(pid, 0)  # signal 0 only checks; it doesn't stop the process (on macOS/Linux)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists, it just belongs to someone else
    return True


def _pid_alive_windows(pid: int) -> bool:
    # On Windows, os.kill(pid, 0) would actually END the process, so ask Windows directly.
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    ERROR_ACCESS_DENIED = 5

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED  # exists, but not ours
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)
