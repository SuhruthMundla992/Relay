"""Tests for relay_cli/popup.py. See planning/plan/tests/test_popup.md.

No pop-up is ever shown: these check the command that would show one.
"""

import base64

from relay_cli import popup


def script_of(command):
    return base64.b64decode(command[command.index("-EncodedCommand") + 1]).decode("utf-16-le")


def test_windows_passes_the_text_as_values_never_as_script():
    evil = '"; Remove-Item C:\\ -Recurse; "<b>&'
    command, env = popup.command_for("win32", "Conflict in " + evil, evil, "http://127.0.0.1:5/?open=x")
    assert command[0] == "powershell" and "-NoProfile" in command
    assert evil not in script_of(command)  # the file name never becomes part of the script
    assert env["RELAY_POPUP_TITLE"] == "Conflict in " + evil and env["RELAY_POPUP_URL"] == "http://127.0.0.1:5/?open=x"
    assert "[Security.SecurityElement]::Escape" in script_of(command)  # and it's made safe inside the XML


def test_windows_without_a_link_has_no_button():
    _, env = popup.command_for("win32", "t", "x", None)
    assert env["RELAY_POPUP_URL"] == ""


def test_mac_passes_the_text_as_arguments():
    command, _ = popup.command_for("darwin", "Title", 'say "hi"', None)
    assert command[0] == "osascript" and command[-2:] == ["Title", 'say "hi"']


def test_long_or_multi_line_text_is_shortened_to_one_line():
    _, env = popup.command_for("win32", "a\nb", "x" * 1000, None)
    assert env["RELAY_POPUP_TITLE"] == "a b" and len(env["RELAY_POPUP_TEXT"]) == 400


def test_turned_off_means_nothing_runs(monkeypatch):
    ran = []
    monkeypatch.setenv(popup.OFF, "1")
    monkeypatch.setattr(popup.subprocess, "Popen", lambda *a, **k: ran.append(a))
    popup.show("t", "x")
    assert ran == []


def test_a_failure_never_breaks_syncing(monkeypatch):
    monkeypatch.delenv(popup.OFF, raising=False)

    def broken(*a, **k):
        raise OSError("no powershell")

    monkeypatch.setattr(popup.subprocess, "Popen", broken)
    popup.show("t", "x")  # no exception
