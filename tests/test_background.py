"""Tests for relay_cli/background.py: Relay running quietly, `relay app --stop`, and starting at log-in.

Nothing here starts a real hidden program or touches the real log-in settings: the parts that would are
swapped for pretend ones."""

import json
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from relay_cli import background
from relay_cli.main import app as cli


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "relayhome"))
    monkeypatch.setattr(background, "_home", lambda: tmp_path / "home")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return tmp_path


def record():
    return json.loads((background.state_dir() / background.STATE_FILE).read_text())


# --- The record --stop reads ---

def test_the_record_is_removed_only_by_the_app_that_wrote_it():
    background.remember("key-one")
    assert record()["stop_key"] == "key-one" and isinstance(record()["pid"], int)
    background.remember("key-two")  # a newer Relay took over
    background.forget("key-one")  # the older one finishing must not remove the newer one's record
    assert record()["stop_key"] == "key-two"
    background.forget("key-two")
    assert not (background.state_dir() / background.STATE_FILE).exists()
    background.forget("key-two")  # twice is fine


def test_a_damaged_record_is_ignored():
    (background.state_dir() / background.STATE_FILE).write_text("not json")
    assert background._record() is None
    background.forget("anything")  # doesn't crash


# --- Starting quietly ---

def test_start_does_nothing_when_relay_already_runs(monkeypatch):
    monkeypatch.setattr(background, "running", lambda timeout=1.0: True)
    assert background.start(popen=lambda *a, **k: pytest.fail("started a second one")) == "running"


def test_start_runs_relay_app_hidden_and_waits_for_it(monkeypatch):
    started = []
    monkeypatch.setattr(background, "running", lambda timeout=1.0: bool(started))
    monkeypatch.setattr(background.time, "sleep", lambda s: None)
    assert background.start(popen=lambda command, **kw: started.append((command, kw))) == "started"
    [(command, kw)] = started
    assert command[1:] == ["-m", "relay_cli.main", "app", "--no-browser", "--hidden"]
    assert kw["stdin"] is subprocess.DEVNULL and kw["stderr"] is subprocess.STDOUT
    assert kw["env"]["PYTHONUNBUFFERED"] == "1"
    if sys.platform == "win32":
        assert kw["creationflags"] & subprocess.CREATE_NO_WINDOW
    else:
        assert kw["start_new_session"] is True
    assert (background.state_dir() / background.LOG_FILE).exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_start_tries_again_inside_the_job_when_breaking_away_isnt_allowed(monkeypatch):
    tries = []

    def popen(command, creationflags, **kw):
        tries.append(creationflags)
        if creationflags & subprocess.CREATE_BREAKAWAY_FROM_JOB:
            raise PermissionError("Access is denied")

    monkeypatch.setattr(background, "running", lambda timeout=1.0: len(tries) == 2)
    monkeypatch.setattr(background.time, "sleep", lambda s: None)
    assert background.start(popen=popen) == "started"
    assert len(tries) == 2 and not tries[1] & subprocess.CREATE_BREAKAWAY_FROM_JOB


def test_start_says_so_when_relay_never_answers(monkeypatch):
    monkeypatch.setattr(background, "running", lambda timeout=1.0: False)
    assert background.start(wait=0, popen=lambda *a, **k: None) == "failed"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_on_windows_the_windowless_python_is_used(monkeypatch, tmp_path):
    (tmp_path / "python.exe").write_text("")
    (tmp_path / "pythonw.exe").write_text("")
    monkeypatch.setattr(background.sys, "executable", str(tmp_path / "python.exe"))
    assert background.python() == str(tmp_path / "pythonw.exe")
    (tmp_path / "pythonw.exe").unlink()
    assert background.python() == str(tmp_path / "python.exe")


# --- Stopping ---

class Reply:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def json(self):
        return self._data


def test_stop_when_nothing_runs_removes_a_left_over_record(monkeypatch):
    monkeypatch.setattr(background, "running", lambda timeout=1.0: False)
    assert background.stop() == "not running"
    background.remember("old-key")  # left behind by a Relay that crashed
    assert background.stop() == "not running"
    assert background._record() is None


def test_stop_never_ends_the_process_named_in_an_old_record(monkeypatch):
    # The QA agent's find: after a crash the record's process number may belong to another program.
    (background.state_dir() / background.STATE_FILE).write_text('{"pid": 4242, "stop_key": "old"}')
    killed = []
    monkeypatch.setattr(background.os, "kill", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(background, "alive", lambda pid: True)
    monkeypatch.setattr(background.time, "sleep", lambda s: None)
    monkeypatch.setattr(background, "running", lambda timeout=1.0: False)
    assert background.stop() == "not running" and killed == []
    # A Relay runs, but it isn't the one with that key: still nothing is ended.
    (background.state_dir() / background.STATE_FILE).write_text('{"pid": 4242, "stop_key": "old"}')
    monkeypatch.setattr(background, "running", lambda timeout=1.0: True)
    monkeypatch.setattr(background.httpx, "post", lambda *a, **k: Reply(403, {"error": "no"}))
    monkeypatch.setattr(background, "wait_until", lambda want, seconds: False)
    assert background.stop() == "failed" and killed == []


def test_stop_waits_for_the_process_relay_names(monkeypatch):
    background.remember("the-key")
    port_open, process = [True], [True]
    sent, checks = [], []

    def post(url, headers, timeout, trust_env):
        sent.append((url, headers, trust_env))
        port_open[0] = False  # the port closes at once; the program ends a moment later
        return Reply(200, {"ok": True, "pid": 777})

    def alive(pid):
        checks.append(pid)
        if len(checks) >= 3:
            process[0] = False
        return process[0]

    monkeypatch.setattr(background, "running", lambda timeout=1.0: port_open[0])
    monkeypatch.setattr(background, "alive", alive)
    monkeypatch.setattr(background.httpx, "post", post)
    monkeypatch.setattr(background.time, "sleep", lambda s: None)
    assert background.stop() == "stopped"
    assert sent == [("http://127.0.0.1:47621/quit", {"X-Relay-Stop": "the-key"}, False)]
    assert set(checks) == {777} and len(checks) >= 3


def test_stop_ends_a_stuck_relay_by_the_number_it_gave(monkeypatch):
    background.remember("the-key")
    alive = [True]
    killed = []
    monkeypatch.setattr(background, "running", lambda timeout=1.0: True)
    monkeypatch.setattr(background.httpx, "post", lambda *a, **k: Reply(200, {"ok": True, "pid": 888}))
    monkeypatch.setattr(background, "_gone", lambda pid, seconds: not alive[0])
    monkeypatch.setattr(background.os, "kill", lambda pid, sig: (killed.append(pid), alive.__setitem__(0, False)))
    assert background.stop() == "stopped" and killed == [888]


def test_stop_cant_stop_a_relay_it_has_no_record_of(monkeypatch):
    monkeypatch.setattr(background, "running", lambda timeout=1.0: True)
    monkeypatch.setattr(background.httpx, "post", lambda *a, **k: pytest.fail("no key to send"))
    assert background.stop() == "failed"


def test_alive_knows_this_process_and_a_finished_one():
    import os

    assert background.alive(os.getpid())
    done = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
    assert not background.alive(int(done.stdout))


def test_the_running_check_never_goes_through_a_proxy(monkeypatch):
    seen = {}

    def get(url, timeout, trust_env):
        seen["trust_env"] = trust_env
        return Reply(200, {"app": "relay"})

    monkeypatch.setattr(background.httpx, "get", get)
    assert background.running() and seen["trust_env"] is False


# --- Starting at log-in ---

@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_autostart_file_on_mac_and_linux(monkeypatch, own_home, platform):
    monkeypatch.setattr(background.sys, "platform", platform)
    monkeypatch.setattr(background, "python", lambda: "/opt/my tools/python & co")
    assert not background.autostart_is_on()
    background.autostart(True)
    background.autostart(True)  # twice is fine
    assert background.autostart_is_on()
    if platform == "linux":
        text = (own_home / "home" / ".config" / "autostart" / "relay.desktop").read_text()
        assert 'Exec="/opt/my tools/python & co" -m relay_cli.main app --background' in text
    else:
        text = (own_home / "home" / "Library" / "LaunchAgents" / "dev.relayhq.relay.plist").read_text()
        assert "<string>/opt/my tools/python &amp; co</string>" in text and "<string>--background</string>" in text
        assert "<key>RunAtLoad</key>" in text
    background.autostart(False)
    background.autostart(False)
    assert not background.autostart_is_on()


def test_desktop_file_quoting_follows_the_spec():
    assert background._desktop_arg("plain") == "plain"
    assert background._desktop_arg('/home/A B/$x/"q"`') == '"/home/A B/\\$x/\\"q\\"\\`"'
    assert background._desktop_arg("100%") == '"100%%"'
    assert background._desktop_arg("") == '""'


def test_linux_autostart_follows_xdg_config_home(monkeypatch, tmp_path):
    monkeypatch.setattr(background.sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    background.autostart(True)
    assert (tmp_path / "cfg" / "autostart" / "relay.desktop").exists()


def test_autostart_on_windows_uses_the_run_entry(monkeypatch):
    entry = {}
    monkeypatch.setattr(background.sys, "platform", "win32")
    monkeypatch.setattr(background, "python", lambda: r"C:\Users\A B\relay\pythonw.exe")
    monkeypatch.setattr(background, "_win_set", lambda value: entry.update(v=value))
    monkeypatch.setattr(background, "_win_get", lambda: entry.get("v"))
    background.autostart(True)
    assert entry["v"] == r'"C:\Users\A B\relay\pythonw.exe" -m relay_cli.main app --background'
    assert background.autostart_is_on()
    background.autostart(False)
    assert entry["v"] is None and not background.autostart_is_on()


# --- The commands ---

def test_relay_app_stop_says_what_happened(monkeypatch):
    runner = CliRunner()
    for result, words, code in (("stopped", "Relay stopped.", 0), ("not running", "isn't running", 0),
                                ("failed", "didn't stop", 1)):
        monkeypatch.setattr(background, "stop", lambda r=result: r)
        done = runner.invoke(cli, ["app", "--stop"])
        assert words in done.output and done.exit_code == code, result


def test_relay_app_background_says_what_happened(monkeypatch):
    runner = CliRunner()
    for result, words, code in (("started", "running in the background", 0), ("running", "Relay is running.", 0),
                                ("failed", "didn't start", 1)):
        monkeypatch.setattr(background, "start", lambda r=result: r)
        done = runner.invoke(cli, ["app", "--background"])
        assert words in done.output and done.exit_code == code, result


def test_relay_app_stop_and_background_together_is_refused():
    assert CliRunner().invoke(cli, ["app", "--stop", "--background"]).exit_code == 2


def test_relay_autostart_command(monkeypatch):
    seen = []
    monkeypatch.setattr(background, "autostart", seen.append)
    monkeypatch.setattr(background, "autostart_is_on", lambda: bool(seen and seen[-1]))
    runner = CliRunner()
    assert "starts when you log in" in runner.invoke(cli, ["autostart", "on"]).output
    assert "doesn't start by itself" in runner.invoke(cli, ["autostart", "OFF"]).output
    assert seen == [True, False]
    assert runner.invoke(cli, ["autostart", "maybe"]).exit_code == 2
    assert runner.invoke(cli, ["autostart", "status"]).exit_code == 0 and seen == [True, False]
