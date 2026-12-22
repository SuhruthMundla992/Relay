"""Tests for relay_cli/shortcuts.py: the Relay shortcut and relay:// links (the website's Sign in).

Nothing real is written: the Start menu, the registry, ~/Applications and the app menu are all stand-ins."""

import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from relay_cli import background, shortcuts
from relay_cli.main import app as cli

PY = "/opt/my tools/python"


@pytest.fixture(autouse=True)
def stand_ins(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "relayhome"))
    monkeypatch.setattr(background, "_home", lambda: tmp_path / "home")
    monkeypatch.setattr(shortcuts, "_home", lambda: tmp_path / "home")
    monkeypatch.setattr(shortcuts, "python", lambda: PY)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    ran = []
    monkeypatch.setattr(shortcuts.subprocess, "run", lambda args, **kw: ran.append(args))
    return ran


def test_the_shortcut_starts_quietly_and_opens_the_page_and_the_link_only_starts():
    assert shortcuts.shortcut_command() == [PY, "-m", "relay_cli.main", "app", "--background", "--open"]
    assert shortcuts.link_command() == [PY, "-m", "relay_cli.main", "app", "--background"]


def test_linux_menu_entry_handles_relay_links(monkeypatch, tmp_path, stand_ins):
    monkeypatch.setattr(shortcuts.sys, "platform", "linux")
    shortcuts.shortcuts(True)
    shortcuts.shortcuts(True)  # twice is fine
    text = (tmp_path / "home" / ".local" / "share" / "applications" / "relay.desktop").read_text()
    assert 'Exec="/opt/my tools/python" -m relay_cli.main app --background --open %u' in text
    assert "MimeType=x-scheme-handler/relay;" in text
    assert ["xdg-mime", "default", "relay.desktop", "x-scheme-handler/relay"] in stand_ins
    assert shortcuts.shortcuts_present()
    shortcuts.shortcuts(False)
    shortcuts.shortcuts(False)
    assert not shortcuts.shortcuts_present()


def test_linux_without_desktop_tools_still_makes_the_entry(monkeypatch, tmp_path):
    monkeypatch.setattr(shortcuts.sys, "platform", "linux")

    def missing(args, **kw):
        raise FileNotFoundError("xdg-mime")

    monkeypatch.setattr(shortcuts.subprocess, "run", missing)
    shortcuts.shortcuts(True)
    assert shortcuts.shortcuts_present()


def test_mac_app_is_an_applet_that_gets_relay_links(monkeypatch, tmp_path):
    """A Mac sends a relay:// link to the app as an Apple event, never as an argument (Dec 22): only an
    AppleScript applet's `on open location` gets it."""
    monkeypatch.setattr(shortcuts.sys, "platform", "darwin")
    ran = []

    def run(args, **kw):
        ran.append(args)
        if args[0] == "osacompile":  # what osacompile makes, roughly
            ran.append(Path(args[-1]).read_text())
            out = Path(args[2]) / "Contents"
            out.mkdir(parents=True)
            (out / "Info.plist").write_text("<plist/>")
    monkeypatch.setattr(shortcuts.subprocess, "run", run)
    app = tmp_path / "home" / "Applications" / "Relay.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "MacOS" / "Relay").write_text("#!/bin/sh\nexec old")  # an older Relay.app: replaced
    shortcuts.shortcuts(True)

    script = ran[1]
    assert "on open location theLink" in script and "quoted form of theLink" in script
    assert "\"'/opt/my tools/python' -m relay_cli.main app --background\" & \" \" & quoted form of theLink" in script
    assert "on run" in script and "-m relay_cli.main app --background --open" in script
    # Native on Apple silicon: an applet run as Intel started an Intel Python that couldn't load Relay (Dec 22).
    assert 'hw.optional.arm64' in script and '/usr/bin/arch -arm64' in script
    assert script.index("$A ") < script.index("/opt/my tools/python")
    assert script.count("try") == 4 and script.count('>> \\"$HOME/.relay/link.log\\" 2>&1') == 2  # logged, no error box
    assert not (app / "Contents" / "MacOS" / "Relay").exists()
    plist = str(app / "Contents" / "Info.plist")
    edits = [a for a in ran if isinstance(a, list) and a[0] == "plutil"]
    assert ["plutil", "-replace", "CFBundleIdentifier", "-string", shortcuts.APP_ID, plist] in edits
    assert ["plutil", "-replace", "LSUIElement", "-bool", "YES", plist] in edits
    assert ["plutil", "-replace", "LSArchitecturePriority", "-json", '["arm64", "x86_64"]', plist] in edits
    schemes = next(e for e in edits if e[2] == "CFBundleURLTypes")
    assert json.loads(schemes[4]) == [{"CFBundleURLName": shortcuts.APP_ID, "CFBundleURLSchemes": ["relay"]}]
    assert any(a[0] == "codesign" for a in ran if isinstance(a, list))  # re-signed after the edits
    assert shortcuts.shortcuts_present()
    shortcuts.shortcuts(False)
    assert not app.exists() and not shortcuts.shortcuts_present()


def test_applescript_strings_are_quoted():
    assert shortcuts._applescript_text('a "b" \\c') == '"a \\"b\\" \\\\c"'


def test_windows_adds_two_shortcuts_and_the_relay_link(monkeypatch, stand_ins):
    monkeypatch.setattr(shortcuts.sys, "platform", "win32")
    links, scheme = [], []
    monkeypatch.setattr(shortcuts, "_run_powershell", lambda script, env: links.append((script, env)))
    monkeypatch.setattr(shortcuts, "_win_scheme", scheme.append)
    shortcuts.shortcuts(True)
    assert [env["RELAY_WHERE"] for _, env in links] == ["Programs", "Desktop"]
    script, env = links[0]
    assert env["RELAY_TARGET"] == PY and env["RELAY_ARGS"] == "-m relay_cli.main app --background --open"
    assert PY not in script  # paths go in through the environment, never pasted into the script
    assert scheme == [True]
    links.clear()
    shortcuts.shortcuts(False)
    assert all("Remove-Item" in s for s, _ in links) and scheme == [True, False]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_windows_link_command_is_fixed_and_ignores_the_link(monkeypatch):
    import winreg

    written = {}

    class Key:
        def __init__(self, path):
            self.path = path

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(winreg, "CreateKey", lambda root, path: Key(path))
    monkeypatch.setattr(winreg, "SetValueEx", lambda key, name, _, kind, value: written.update({(key.path, name): value}))
    shortcuts._win_scheme(True)
    assert written[(r"Software\Classes\relay", "URL Protocol")] == ""
    command = written[(r"Software\Classes\relay\shell\open\command", "")]
    assert command == '"/opt/my tools/python" -m relay_cli.main app --background "%1"'


# --- The commands ---

def test_relay_link_only_starts_relay(monkeypatch):
    started, opened = [], []
    monkeypatch.setattr(background, "start", lambda: started.append(1) or "started")
    monkeypatch.setattr("webbrowser.open", opened.append)
    runner = CliRunner()
    assert runner.invoke(cli, ["app", "relay://start"]).exit_code == 0
    assert runner.invoke(cli, ["app", "RELAY://anything/at/all?x=1"]).exit_code == 0
    assert started == [1, 1] and opened == []  # the page that was clicked brings itself back
    bad = runner.invoke(cli, ["app", "https://evil.example"])
    assert bad.exit_code == 2 and started == [1, 1]


def test_background_open_opens_the_page(monkeypatch):
    opened = []
    monkeypatch.setattr(background, "start", lambda: "running")
    monkeypatch.setattr("webbrowser.open", opened.append)
    assert CliRunner().invoke(cli, ["app", "--background", "--open"]).exit_code == 0
    assert opened == ["http://127.0.0.1:47621/start"]


def test_background_open_still_opens_when_relay_seems_not_to_start(monkeypatch):
    # Dec 22, a Mac: started from the Relay app, the check missed the Relay already running, so the page
    # never opened. Opening it anyway shows Relay if it runs, or the browser's own error if not.
    opened = []
    monkeypatch.setattr(background, "start", lambda: "failed")
    monkeypatch.setattr("webbrowser.open", opened.append)
    assert CliRunner().invoke(cli, ["app", "--background", "--open"]).exit_code == 1
    assert opened == ["http://127.0.0.1:47621/start"]


def test_relay_shortcut_command(monkeypatch):
    seen = []
    monkeypatch.setattr(shortcuts, "shortcuts", seen.append)
    monkeypatch.setattr(shortcuts, "shortcuts_present", lambda: bool(seen and seen[-1]))
    runner = CliRunner()
    assert "Open Relay from its shortcut" in runner.invoke(cli, ["shortcut", "on"]).output
    assert "No Relay shortcut" in runner.invoke(cli, ["shortcut", "off"]).output
    assert runner.invoke(cli, ["shortcut", "sideways"]).exit_code == 2
    assert seen == [True, False]


def test_sign_in_link_starts_relay_then_opens_its_sign_in(monkeypatch):
    started, opened = [], []
    monkeypatch.setattr(background, "start", lambda: started.append(1) or "started")
    monkeypatch.setattr("webbrowser.open", opened.append)
    done = CliRunner().invoke(cli, ["app", "relay://signin/?server=https%3A%2F%2Frelayhq.fly.dev"])
    assert done.exit_code == 0 and started == [1]
    assert opened == ["http://127.0.0.1:47621/start?signin=1&server=https%3A%2F%2Frelayhq.fly.dev"]


def test_sign_in_link_still_opens_when_relay_seems_not_to_start(monkeypatch):
    opened = []
    monkeypatch.setattr(background, "start", lambda: "failed")
    monkeypatch.setattr("webbrowser.open", opened.append)
    assert CliRunner().invoke(cli, ["app", "relay://signin"]).exit_code == 1
    assert opened == ["http://127.0.0.1:47621/start?signin=1"]
    opened.clear()
    assert CliRunner().invoke(cli, ["app", "relay://start"]).exit_code == 1 and opened == []  # it opens nothing


def test_a_link_can_only_open_relays_own_pages():
    page = shortcuts.page_for
    assert page("relay://start") == "" and page("relay://anything/else?x=1") == ""
    assert page("relay://signin") == "/start?signin=1"
    assert page("RELAY://SignIn?server=https://relayhq.fly.dev/some/path?q=1") == \
        "/start?signin=1&server=https%3A%2F%2Frelayhq.fly.dev"  # only the site's address goes on
    for odd in ("javascript:alert(1)", "file:///etc/passwd", "", "relayhq.fly.dev", "https://", "x" * 5000):
        assert page(f"relay://signin?server={odd}") == "/start?signin=1", odd
    assert page("https://evil.example") is None and page("") is None
