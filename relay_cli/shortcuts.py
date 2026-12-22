"""Start Relay without a terminal. See planning/plan/relay_cli/shortcuts.md.

`relay shortcut on` (the installer runs it) adds:
- a **Relay** shortcut: Start menu and desktop on Windows, ~/Applications on a Mac, the app menu on Linux.
  It starts Relay quietly (if it isn't running) and opens its page.
- the **relay://** link, so the website's Start Relay and Sign in buttons can start it, like Zoom's
  "Open Zoom". The browser asks first. A link can only start Relay and open Relay's own page (page_for).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from relay_cli.background import _desktop_arg, _home, python

SCHEME = "relay"
APP_ID = "dev.relayhq.relay"


def shortcut_command() -> list[str]:
    """What the shortcut runs: start quietly if needed, then open the page."""
    return [python(), "-m", "relay_cli.main", "app", "--background", "--open"]


def page_for(link: str) -> str | None:
    """Which page of Relay a relay:// link opens once Relay runs: "" for none, None if it isn't a relay link.

    relay://start   Start Relay: just start it (the website then signs in, or shows Relay is on).
    relay://signin?server=<website>   Sign in: start Relay, then open /start?signin=1 there, which checks
                    this computer uses that server before going to Google. The server is only passed on for
                    that check (/start shows a mismatch, it never acts on it), and only as a plain web address.
    Anything else in the link is ignored.
    """
    from urllib.parse import parse_qs, quote, urlsplit

    if not link.lower().startswith(f"{SCHEME}:"):
        return None
    try:
        parts = urlsplit(link[:2000])
    except ValueError:
        return ""
    action = (parts.netloc or parts.path.strip("/")).lower()
    if action != "signin":
        return ""
    page = "/start?signin=1"
    server = (parse_qs(parts.query).get("server") or [""])[0][:300]
    try:
        address = urlsplit(server)
        if address.scheme in ("http", "https") and address.hostname:
            page += "&server=" + quote(f"{address.scheme}://{address.netloc}", safe="")
    except ValueError:
        pass
    return page


def link_command() -> list[str]:
    """What relay:// runs; the link itself is added after, and page_for reads it."""
    return [python(), "-m", "relay_cli.main", "app", "--background"]


# --- Windows: Start menu and desktop shortcuts (.lnk), and HKCU\Software\Classes\relay ---

def _win_link_folders() -> list[str]:
    return ["Programs", "Desktop"]  # [Environment]::GetFolderPath names: the Start menu's Programs, the desktop


def _run_powershell(script: str, env: dict) -> None:
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                   env={**os.environ, **env}, check=True, capture_output=True, timeout=60)


def _win_links(on: bool) -> None:
    # The values go in through environment variables, so no path is ever pasted into the script's text.
    command = shortcut_command()
    for where in _win_link_folders():
        if on:
            script = ("$p = Join-Path ([Environment]::GetFolderPath($env:RELAY_WHERE)) 'Relay.lnk'; "
                      "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($p); "
                      "$s.TargetPath = $env:RELAY_TARGET; $s.Arguments = $env:RELAY_ARGS; "
                      "$s.Description = 'Start Relay and open it'; $s.Save()")
        else:
            script = ("$p = Join-Path ([Environment]::GetFolderPath($env:RELAY_WHERE)) 'Relay.lnk'; "
                      "if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p }")
        _run_powershell(script, {"RELAY_WHERE": where, "RELAY_TARGET": command[0],
                                 "RELAY_ARGS": subprocess.list2cmdline(command[1:])})


def _win_links_present() -> bool:
    script = ("if (Test-Path -LiteralPath (Join-Path ([Environment]::GetFolderPath('Programs')) 'Relay.lnk')) "
              "{ exit 0 } else { exit 1 }")
    try:
        _run_powershell(script, {})
        return True
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
        return False


def _win_scheme(on: bool) -> None:
    import winreg

    root = rf"Software\Classes\{SCHEME}"
    if not on:
        for sub in (r"\shell\open\command", r"\shell\open", r"\shell", ""):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, root + sub)
            except FileNotFoundError:
                pass
        return
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, root) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "URL:Relay")
        winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, root + r"\shell\open\command") as key:
        # "%1" is the link; Relay only checks it starts with relay: and ignores the rest.
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, subprocess.list2cmdline(link_command()) + ' "%1"')


def _win_scheme_present() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{SCHEME}\shell\open\command"):
            return True
    except FileNotFoundError:
        return False


# --- Mac: ~/Applications/Relay.app (a tiny app: its Info.plist also claims relay://) ---

def _mac_app() -> Path:
    return _home() / "Applications" / "Relay.app"


def _mac_files(command: list[str]) -> dict[str, str]:
    import shlex
    from xml.sax.saxutils import escape

    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Relay</string>
  <key>CFBundleIdentifier</key><string>{APP_ID}</string>
  <key>CFBundleExecutable</key><string>Relay</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSUIElement</key><true/>
  <key>CFBundleURLTypes</key>
  <array><dict>
    <key>CFBundleURLName</key><string>{escape(APP_ID)}</string>
    <key>CFBundleURLSchemes</key><array><string>{SCHEME}</string></array>
  </dict></array>
</dict>
</plist>
"""
    script = f"#!/bin/sh\nexec {shlex.join(command)}\n"
    return {"Contents/Info.plist": plist, "Contents/MacOS/Relay": script}


def _mac(on: bool) -> None:
    import shutil

    app = _mac_app()
    if not on:
        shutil.rmtree(app, ignore_errors=True)
        return
    for name, text in _mac_files(shortcut_command()).items():
        path = app / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (app / "Contents/MacOS/Relay").chmod(0o755)
    register = Path("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework"
                    "/Support/lsregister")
    if register.exists():  # so relay:// links find it straight away
        subprocess.run([str(register), "-f", str(app)], capture_output=True, timeout=60)


# --- Linux: an app-menu entry that also handles relay:// ---

def _linux_file() -> Path:
    data = os.environ.get("XDG_DATA_HOME")
    return (Path(data) if data else _home() / ".local" / "share") / "applications" / "relay.desktop"


def _linux_entry(command: list[str]) -> str:
    exec_line = " ".join(_desktop_arg(a) for a in command) + " %u"  # %u: the relay:// link, when there is one
    return ("[Desktop Entry]\nType=Application\nName=Relay\nComment=Start Relay and open it\n"
            f"Exec={exec_line}\nTerminal=false\nCategories=Development;\n"
            f"MimeType=x-scheme-handler/{SCHEME};\n")


def _linux(on: bool) -> None:
    path = _linux_file()
    if not on:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_linux_entry(shortcut_command()), encoding="utf-8")
    try:
        subprocess.run(["xdg-mime", "default", "relay.desktop", f"x-scheme-handler/{SCHEME}"],
                       capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        pass  # no desktop tools: the menu entry still works


# --- Together ---

def shortcuts(on: bool) -> None:
    """Add or remove the Relay shortcut and the relay:// link. Doing it twice is fine."""
    if sys.platform == "win32":
        _win_links(on)
        _win_scheme(on)
    elif sys.platform == "darwin":
        _mac(on)
    else:
        _linux(on)


def shortcuts_present() -> bool:
    if sys.platform == "win32":
        return _win_scheme_present() and _win_links_present()
    if sys.platform == "darwin":
        return (_mac_app() / "Contents/Info.plist").exists()
    return _linux_file().exists()
