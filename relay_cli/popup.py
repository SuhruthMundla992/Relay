"""Pop-ups in the corner of the screen, for the few things that need the person. See planning/plan/relay_cli/popup.md.

Windows: a normal Windows notification, made by PowerShell (built in, so there is
nothing to install). Clicking it, or its "Open Relay" button, opens `open_url`.
Mac: Notification Center through osascript. Linux: notify-send, if it's there.

A pop-up must never break syncing: every failure is logged and ignored. Text is
passed in environment variables or arguments, never pasted into a script, so a
file name can't turn into a command.
"""

from __future__ import annotations

import base64
import logging
import os
import shutil
import subprocess
import sys

log = logging.getLogger(__name__)

OFF = "RELAY_NO_POPUPS"  # set it (to anything) to turn pop-ups off, e.g. for tests or servers

# Builds the notification from $env: values. [Security.SecurityElement]::Escape makes each one safe inside XML.
WINDOWS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$title = [Security.SecurityElement]::Escape($env:RELAY_POPUP_TITLE)
$text = [Security.SecurityElement]::Escape($env:RELAY_POPUP_TEXT)
$url = [Security.SecurityElement]::Escape($env:RELAY_POPUP_URL)
$open = ''
$button = ''
if ($url) {
  $open = " activationType=`"protocol`" launch=`"$url`""
  $button = "<actions><action content=`"Open Relay`" activationType=`"protocol`" arguments=`"$url`"/></actions>"
}
$xml = "<toast$open><visual><binding template=`"ToastGeneric`"><text>$title</text><text>$text</text></binding></visual>$button</toast>"
$doc = New-Object Windows.Data.Xml.Dom.XmlDocument
$doc.LoadXml($xml)
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show(
  [Windows.UI.Notifications.ToastNotification]::new($doc))
"""


def show(title: str, text: str, open_url: str | None = None) -> None:
    """Show a pop-up, without waiting for it. Never raises."""
    if os.environ.get(OFF):
        return
    try:
        command, env = command_for(sys.platform, title, text, open_url)
        if command is None:
            return
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # no black window flashing up
        subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=flags)
    except Exception:
        log.exception("Couldn't show a pop-up")


def command_for(platform: str, title: str, text: str, open_url: str | None) -> tuple[list[str] | None, dict | None]:
    """The command that shows the pop-up on this kind of computer, and its environment."""
    title, text = _short(title, 120), _short(text, 400)
    if platform == "win32":
        env = {**os.environ, "RELAY_POPUP_TITLE": title, "RELAY_POPUP_TEXT": text, "RELAY_POPUP_URL": open_url or ""}
        encoded = base64.b64encode(WINDOWS_SCRIPT.encode("utf-16-le")).decode("ascii")  # no quoting problems
        return ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-WindowStyle", "Hidden", "-EncodedCommand", encoded], env
    if platform == "darwin":
        script = ["-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
                  "-e", "end run"]
        return ["osascript", *script, title, text], None
    if shutil.which("notify-send"):
        return ["notify-send", "--app-name=Relay", title, text], None
    return None, None


def _short(text: str, limit: int) -> str:
    text = " ".join(str(text).split())  # one line: no control characters
    return text if len(text) <= limit else text[: limit - 1] + "…"
