"""Relay running quietly: started by the installer and at log-in, no terminal window. See planning/plan/relay_cli/background.md.

`relay app --background` starts `relay app --no-browser` as a hidden program and returns. It writes
~/.relay/app.json (its process id and a stop key), so `relay app --stop` can ask it to finish: it sends
waiting changes first, like Ctrl+C. `relay autostart on` makes the computer run `relay app --background`
at log-in: a Run entry on Windows, a LaunchAgent on a Mac, an autostart file on Linux.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

from relay_core.fingerprint import LOCAL_APP_PORT

LOCAL = f"http://127.0.0.1:{LOCAL_APP_PORT}"
STATE_FILE = "app.json"
LOG_FILE = "app.log"
NAME = "Relay"  # the Windows Run entry
MAC_LABEL = "dev.relayhq.relay"


def state_dir() -> Path:
    from relay_cli.daemon import relay_home  # here: daemon is heavy, and this runs at every log-in

    folder = relay_home() / ".relay"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


# --- Is it running? ---

def running(timeout: float = 1.0) -> bool:
    """Is a Relay app answering at the port the website looks at?"""
    try:
        reply = httpx.get(LOCAL + "/hello", timeout=timeout, trust_env=False)  # never through a proxy
        return reply.json().get("app") == "relay"
    except (httpx.HTTPError, ValueError, AttributeError):
        return False


def wait_until(want: bool, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while True:
        if running() == want:
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.25)


# --- The app's own record: written by the app that got the port, read by --stop ---

def new_stop_key() -> str:
    return secrets.token_urlsafe(24)


def remember(stop_key: str) -> None:
    path = state_dir() / STATE_FILE
    path.write_text(json.dumps({"pid": os.getpid(), "stop_key": stop_key}), encoding="utf-8")
    if sys.platform != "win32":
        path.chmod(0o600)  # the stop key is for this person only


def forget(stop_key: str) -> None:
    """Remove the record, if it's still this app's (a newer app may have written its own)."""
    path = state_dir() / STATE_FILE
    try:
        if json.loads(path.read_text(encoding="utf-8")).get("stop_key") == stop_key:
            path.unlink()
    except (OSError, ValueError, AttributeError):
        pass


def _record() -> dict | None:
    try:
        record = json.loads((state_dir() / STATE_FILE).read_text(encoding="utf-8"))
        return record if isinstance(record, dict) else None
    except (OSError, ValueError):
        return None


# --- Start and stop ---

def python() -> str:
    """The Python running Relay. On Windows, its windowless twin (pythonw.exe), so no window flashes."""
    exe = Path(sys.executable)
    if sys.platform == "win32":
        quiet = exe.with_name("pythonw.exe")
        if quiet.exists():
            return str(quiet)
    return str(exe)


def start(wait: float = 20.0, popen=subprocess.Popen) -> str:
    """Start Relay hidden, unless it already runs. Returns "running", "started" or "failed"."""
    if running():
        return "running"
    log = open(state_dir() / LOG_FILE, "w", encoding="utf-8")  # fresh each start, so it never grows
    command = [python(), "-m", "relay_cli.main", "app", "--no-browser", "--hidden"]
    options = dict(stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, close_fds=True,
                   env={**os.environ, "PYTHONUNBUFFERED": "1"})  # the log shows problems as they happen
    try:
        if sys.platform == "win32":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            try:  # outside the terminal's job, so closing the terminal doesn't end Relay
                popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
            except OSError:  # that job doesn't allow it: start it inside, which still outlives this window
                popen(command, creationflags=flags, **options)
        else:
            popen(command, start_new_session=True, **options)
    finally:
        log.close()
    return "started" if wait_until(True, wait) else "failed"


def alive(pid: int) -> bool:
    """Is this process still running? (Not os.kill(pid, 0): on Windows that ends the process.)"""
    if sys.platform == "win32":
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _gone(pid, seconds: float) -> bool:
    """Wait until the port is closed and the process has ended (it holds Relay's files until then)."""
    end = time.monotonic() + seconds
    while True:
        if not running() and not (isinstance(pid, int) and alive(pid)):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.25)


def stop(wait: float = 20.0) -> str:
    """Ask the running Relay to finish. Returns "stopped", "not running" or "failed".

    Only the process the running Relay names in its answer is waited on, or ended if it's stuck. The process
    number in app.json is never used for that: after a crash or restart it may belong to another program.
    """
    record = _record()
    if not running():
        if record:
            (state_dir() / STATE_FILE).unlink(missing_ok=True)  # left behind by a Relay that's gone
        return "not running"
    if not record or not record.get("stop_key"):
        return "failed"  # a Relay this computer has no key for (e.g. one from before --stop existed)
    try:
        reply = httpx.post(LOCAL + "/quit", headers={"X-Relay-Stop": str(record["stop_key"])}, timeout=5,
                           trust_env=False)
        pid = reply.json().get("pid") if reply.status_code == 200 else None
    except (httpx.HTTPError, ValueError, AttributeError):
        pid = None
    if not isinstance(pid, int) or isinstance(pid, bool):
        return "stopped" if wait_until(False, 5) else "failed"  # it didn't take our key: never end anything
    if _gone(pid, wait):
        return "stopped"
    try:  # stuck: end it (changes not sent yet are sent at the next start)
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    return "stopped" if _gone(pid, 5) else "failed"


# --- Start at log-in ---

def autostart_command() -> list[str]:
    return [python(), "-m", "relay_cli.main", "app", "--background"]


def _home() -> Path:
    return Path.home()


def _mac_file() -> Path:
    return _home() / "Library" / "LaunchAgents" / f"{MAC_LABEL}.plist"


def _linux_file() -> Path:
    config = os.environ.get("XDG_CONFIG_HOME")
    return (Path(config) if config else _home() / ".config") / "autostart" / "relay.desktop"


def _win_key():
    import winreg

    return winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                          winreg.KEY_READ | winreg.KEY_SET_VALUE)


def _win_set(value: str | None) -> None:
    import winreg

    with _win_key() as key:
        if value is None:
            try:
                winreg.DeleteValue(key, NAME)
            except FileNotFoundError:
                pass
        else:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, value)


def _win_get() -> str | None:
    import winreg

    with _win_key() as key:
        try:
            return winreg.QueryValueEx(key, NAME)[0]
        except FileNotFoundError:
            return None


def _mac_plist(command: list[str]) -> str:
    from xml.sax.saxutils import escape

    args = "".join(f"\n    <string>{escape(part)}</string>" for part in command)
    log = escape(str(state_dir() / "autostart.log"))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{MAC_LABEL}</string>
  <key>ProgramArguments</key>
  <array>{args}
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>AbandonProcessGroup</key>
  <true/>
  <key>StandardOutPath</key>
  <string>{log}</string>
  <key>StandardErrorPath</key>
  <string>{log}</string>
</dict>
</plist>
"""


def _desktop_arg(arg: str) -> str:
    """One Exec= argument, quoted the way the Desktop Entry spec says (double quotes; \\ " ` $ escaped;
    % doubled), since some launchers don't understand shell quoting."""
    if arg and not any(c in arg for c in ' \t\n"\'\\><~|&;$*?#()`%'):
        return arg
    escaped = "".join("\\" + c if c in '"`$\\' else c for c in arg)
    return f'"{escaped}"'.replace("%", "%%")


def _desktop_file(command: list[str]) -> str:
    return ("[Desktop Entry]\nType=Application\nName=Relay\nComment=Keeps your Relay projects in sync\n"
            f"Exec={' '.join(_desktop_arg(a) for a in command)}\nTerminal=false\nX-GNOME-Autostart-enabled=true\n")


def autostart(on: bool) -> None:
    """Turn starting Relay at log-in on or off. Doing it twice is fine."""
    command = autostart_command()
    if sys.platform == "win32":
        _win_set(subprocess.list2cmdline(command) if on else None)
        return
    path = _mac_file() if sys.platform == "darwin" else _linux_file()
    if on:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_mac_plist(command) if sys.platform == "darwin" else _desktop_file(command), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)


def autostart_is_on() -> bool:
    if sys.platform == "win32":
        return _win_get() is not None
    return (_mac_file() if sys.platform == "darwin" else _linux_file()).exists()
