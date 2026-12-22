"""Deep tests that RUN the install scripts, with pretend uv, curl and relay commands that only record
what they were asked. Nothing is installed and nothing leaves this computer."""

import os
import subprocess

import pytest

from conftest import BASH, ON_WINDOWS, WHEEL, client, make_app

SERVER = "https://relay-team.fly.dev"


async def script(name, offered):
    async with client(make_app(RELAY_DOWNLOADS=str(offered), FLY_APP_NAME="relay-team")) as http:
        return (await http.get(f"/{name}")).text


# --- install.sh (bash, the way `curl ... | sh` runs it) ---

def fake_bin(tmp_path, uv_ok=True, have_uv=True):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "calls.log"
    rec = f'echo "$(basename "$0") $*" >> "{log.as_posix()}"'
    (bin_ / "relay").write_text(f"#!/bin/sh\n{rec}\n")
    uv = f"#!/bin/sh\n{rec}\n" + ("" if uv_ok else 'case "$1 $2" in "tool install") exit 3;; esac\n')
    if have_uv:
        (bin_ / "uv").write_text(uv)
    # curl prints a script that "installs" uv into ~/.local/bin
    (bin_ / "curl").write_text(f"#!/bin/sh\n{rec}\ncat <<'X'\nmkdir -p \"$HOME/.local/bin\"\n"
                               f"printf '%s\\n' '#!/bin/sh' 'echo \"uv $*\" >> \"{log.as_posix()}\"' > \"$HOME/.local/bin/uv\"\n"
                               "chmod +x \"$HOME/.local/bin/uv\"\nX\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    return bin_, log


def unix(path):
    """C:/x -> /c/x: a drive colon in PATH would split it in two."""
    s = path.as_posix()
    return f"/{s[0].lower()}{s[2:]}" if ON_WINDOWS and s[1:2] == ":" else s


def run_sh(tmp_path, text, bin_):
    fake_home = tmp_path / "home"
    fake_home.mkdir(exist_ok=True)
    env = {"PATH": f"{unix(bin_)}:/usr/bin:/bin", "HOME": unix(fake_home)}
    if ON_WINDOWS:  # Windows keeps "Path"; two path keys would let the real curl win
        env = {**{k: v for k, v in os.environ.items() if k.upper() != "PATH"}, **env}
    # Git's bash.exe puts its own folders first, so the pretend commands are put first again inside it.
    return subprocess.run([BASH, "-c", f'export PATH="{unix(bin_)}:$PATH"; sh'], input=text, env=env,
                          capture_output=True, text=True, timeout=60, encoding="utf-8")


def calls(log):
    return log.read_text().splitlines() if log.exists() else []


needs_bash = pytest.mark.skipif(BASH is None, reason="no bash here")


@needs_bash
async def test_sh_with_uv_already_there(tmp_path, offered):
    bin_, log = fake_bin(tmp_path)
    done = run_sh(tmp_path, await script("install.sh", offered), bin_)
    assert done.returncode == 0, done.stderr
    lines = calls(log)
    assert not any(c.startswith("curl") for c in lines)
    assert f"uv tool install --force --reinstall --python 3.12 {SERVER}/download/{WHEEL}" in lines
    assert f"relay use-server {SERVER}" in lines
    # Stops a running Relay before replacing its files; afterwards starts it quietly, and at every log-in.
    relay = [c for c in lines if c.startswith("relay")]
    assert relay == ["relay app --stop", "relay --help", f"relay use-server {SERVER}", "relay autostart on", "relay shortcut on", "relay app --background"]
    assert lines.index("relay app --stop") < next(i for i, c in enumerate(lines) if c.startswith("uv tool install"))
    assert f"Relay is installed and running. Go back to {SERVER} and click Sign in with Google." in done.stdout


@needs_bash
async def test_sh_says_how_to_start_relay_when_it_wont_start(tmp_path, offered):
    bin_, log = fake_bin(tmp_path)
    (bin_ / "relay").write_text(f'#!/bin/sh\necho "relay $*" >> "{log.as_posix()}"\n'
                                '[ "$1 $2" = "app --background" ] && exit 1\nexit 0\n')
    (bin_ / "relay").chmod(0o755)
    done = run_sh(tmp_path, await script("install.sh", offered), bin_)
    assert done.returncode == 0, done.stderr  # installed: only the start failed
    assert "Open a new terminal and run:  relay app" in done.stdout
    assert "Go back to" not in done.stdout


@needs_bash
async def test_sh_on_a_computer_without_relay_yet(tmp_path, offered):
    bin_, log = fake_bin(tmp_path)
    real = (bin_ / "relay").read_text()
    (bin_ / "relay").unlink()
    # uv "installs" relay: the pretend uv makes the relay command when asked to install
    (bin_ / "uv").write_text(f'#!/bin/sh\necho "uv $*" >> "{log.as_posix()}"\n'
                             f'[ "$1 $2" = "tool install" ] && printf %s \'{real}\' > "{unix(bin_)}/relay" '
                             f'&& chmod +x "{unix(bin_)}/relay"\nexit 0\n')
    (bin_ / "uv").chmod(0o755)
    done = run_sh(tmp_path, await script("install.sh", offered), bin_)
    assert done.returncode == 0, done.stderr
    relay = [c for c in calls(log) if c.startswith("relay")]
    assert relay == ["relay --help", f"relay use-server {SERVER}", "relay autostart on", "relay shortcut on", "relay app --background"]  # nothing to stop


@needs_bash
async def test_sh_installs_uv_first_when_missing(tmp_path, offered):
    bin_, log = fake_bin(tmp_path, have_uv=False)
    done = run_sh(tmp_path, await script("install.sh", offered), bin_)
    assert done.returncode == 0, done.stderr
    lines = calls(log)
    assert lines[0].startswith("curl") and "astral.sh/uv/install.sh" in lines[0]
    assert any(c.startswith("uv tool install") for c in lines)
    assert f"relay use-server {SERVER}" in lines


@needs_bash
async def test_sh_stops_when_relay_doesnt_install(tmp_path, offered):
    bin_, log = fake_bin(tmp_path, uv_ok=False)
    done = run_sh(tmp_path, await script("install.sh", offered), bin_)
    assert done.returncode != 0
    assert [c for c in calls(log) if c.startswith("relay")] == ["relay app --stop"]  # nothing after the failure
    assert "Relay is installed" not in done.stdout


@needs_bash
async def test_sh_has_no_windows_line_ends_even_from_a_windows_checkout(tmp_path, offered, monkeypatch):
    from relay_server import downloads

    crlf = tmp_path / "install"
    crlf.mkdir()
    for f in downloads.FILES.iterdir():
        (crlf / f.name).write_bytes(f.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    monkeypatch.setattr(downloads, "FILES", crlf)
    text = await script("install.sh", offered)
    assert "\r" not in text
    bin_, log = fake_bin(tmp_path)
    assert run_sh(tmp_path, text, bin_).returncode == 0


# --- install.ps1 (Windows PowerShell 5.1, the way `irm ... | iex` runs it) ---

needs_powershell = pytest.mark.skipif(not ON_WINDOWS, reason="Windows only")


def fake_cmds(tmp_path, uv_ok=True):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "calls.log"
    (bin_ / "relay.cmd").write_text(f'@echo relay %*>> "{log}"\r\n')
    fail = "" if uv_ok else '@if "%1 %2"=="tool install" exit /b 3\r\n'
    (bin_ / "uv.cmd").write_text(f'@echo uv %*>> "{log}"\r\n{fail}')
    return bin_, log


def run_ps(tmp_path, text, bin_, before="", after=""):
    path = tmp_path / "piped.ps1"
    path.write_text(text, encoding="utf-8")
    profile = tmp_path / "profile"
    profile.mkdir(exist_ok=True)
    command = (f"$env:Path = '{bin_};' + $env:Path; $env:USERPROFILE = '{profile}'; {before} "
               f"Get-Content -Raw '{path}' | Invoke-Expression; {after}")
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                          capture_output=True, text=True, timeout=90)


@needs_powershell
async def test_ps1_with_uv_already_there(tmp_path, offered):
    bin_, log = fake_cmds(tmp_path)
    done = run_ps(tmp_path, await script("install.ps1", offered), bin_)
    assert done.returncode == 0, done.stderr
    lines = calls(log)
    assert any(f"uv tool install --force --reinstall --python 3.12 {SERVER}/download/{WHEEL}" in c for c in lines)
    assert any(f"relay use-server {SERVER}" in c for c in lines)
    relay = [c.strip() for c in lines if c.startswith("relay")]
    assert relay == ["relay app --stop", "relay --help", f"relay use-server {SERVER}", "relay autostart on", "relay shortcut on", "relay app --background"]
    assert f"Relay is installed and running. Go back to {SERVER} and click Sign in with Google." in done.stdout


@needs_powershell
async def test_ps1_says_how_to_start_relay_when_it_wont_start(tmp_path, offered):
    bin_, log = fake_cmds(tmp_path)
    (bin_ / "relay.cmd").write_text(f'@echo relay %*>> "{log}"\r\n@if "%1 %2"=="app --background" exit /b 1\r\n')
    done = run_ps(tmp_path, await script("install.ps1", offered), bin_)
    assert done.returncode == 0, done.stderr
    assert "Open a new terminal and run:  relay app" in done.stdout
    assert "Go back to" not in done.stdout


@needs_powershell
async def test_ps1_goes_on_when_the_old_relay_cant_stop(tmp_path, offered):
    # An older Relay has no --stop: it complains on stderr and fails. The install must carry on.
    bin_, log = fake_cmds(tmp_path)
    (bin_ / "relay.cmd").write_text(f'@echo relay %*>> "{log}"\r\n'
                                    '@if "%2"=="--stop" (echo No such option: --stop 1>&2 & exit /b 2)\r\n')
    done = run_ps(tmp_path, await script("install.ps1", offered), bin_)
    assert done.returncode == 0, done.stderr
    assert any(c.startswith("uv tool install") for c in calls(log))
    assert "Go back to" in done.stdout


@needs_powershell
async def test_ps1_stops_when_relay_doesnt_install(tmp_path, offered):
    bin_, log = fake_cmds(tmp_path, uv_ok=False)
    done = run_ps(tmp_path, await script("install.ps1", offered), bin_, after="'AFTER-RAN'")
    assert [c.strip() for c in calls(log) if c.startswith("relay")] == ["relay app --stop"]
    assert "Relay is installed" not in done.stdout
    assert "didn't install" in (done.stdout + done.stderr)


@needs_powershell
async def test_ps1_leaves_the_persons_shell_settings_alone(tmp_path, offered):
    # iex runs the script in the person's own session: it must not change their error setting or leave
    # its variables behind.
    bin_, _ = fake_cmds(tmp_path)
    done = run_ps(tmp_path, await script("install.ps1", offered), bin_,
                  before="$ErrorActionPreference = 'Continue'; $server = 'mine';",
                  after="'EAP=' + $ErrorActionPreference; 'SERVER=' + $server; 'PKG=' + [string]$package")
    assert done.returncode == 0, done.stderr
    assert "EAP=Continue" in done.stdout
    assert "SERVER=mine" in done.stdout
    assert "PKG=\n" in done.stdout or done.stdout.rstrip().endswith("PKG=")


@needs_powershell
async def test_ps1_failure_doesnt_close_the_persons_window(tmp_path, offered):
    bin_, _ = fake_cmds(tmp_path, uv_ok=False)
    done = run_ps(tmp_path, await script("install.ps1", offered), bin_, after="")
    # a throw ends the command; but it must not call `exit`, which would close an interactive window
    assert "exit" not in (await script("install.ps1", offered)).lower().split("#")[0].replace("$lastexitcode", "")


@needs_powershell
async def test_ps1_parses_cleanly(tmp_path, offered):
    path = tmp_path / "s.ps1"
    path.write_text(await script("install.ps1", offered), encoding="utf-8")
    check = ("$e = $null; [System.Management.Automation.Language.Parser]::ParseFile("
             f"'{path}', [ref]$null, [ref]$e) | Out-Null; $e.Count")
    done = subprocess.run(["powershell", "-NoProfile", "-Command", check], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "0", done.stdout + done.stderr


@needs_bash
async def test_sh_parses_cleanly(tmp_path, offered):
    done = subprocess.run([BASH, "-n"], input=await script("install.sh", offered), capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


# --- When `relay use-server` refuses (this computer's projects are on another server) ---

def refusing_relay(bin_, log, windows=False):
    if windows:
        (bin_ / "relay.cmd").write_text(f'@echo relay %*>> "{log}"\r\n@if not "%1"=="use-server" exit /b 0\r\n'
                                        '@echo You\'re already using https://old.example 1>&2\r\n@exit /b 1\r\n')
    else:
        (bin_ / "relay").write_text(f'#!/bin/sh\necho "relay $*" >> "{log.as_posix()}"\n[ "$1" = use-server ] || exit 0\n'
                                    'echo "You are already using https://old.example" >&2\nexit 1\n')
        (bin_ / "relay").chmod(0o755)


@needs_bash
async def test_sh_says_so_when_the_server_wasnt_switched(tmp_path, offered):
    bin_, log = fake_bin(tmp_path)
    refusing_relay(bin_, log)
    done = run_sh(tmp_path, await script("install.sh", offered), bin_)
    out = done.stdout + done.stderr
    assert "still uses" in out  # installed, but honest that it kept the old server


@needs_powershell
async def test_ps1_says_so_when_the_server_wasnt_switched(tmp_path, offered):
    bin_, log = fake_cmds(tmp_path)
    refusing_relay(bin_, log, windows=True)
    done = run_ps(tmp_path, await script("install.ps1", offered), bin_)
    out = done.stdout + done.stderr
    assert "still uses" in out
    assert "Open a new terminal and run:  relay app" not in done.stdout.split("still uses")[0]


@needs_bash
async def test_sh_with_a_server_under_a_path(tmp_path, offered):
    async with client(make_app(RELAY_DOWNLOADS=str(offered), RELAY_PUBLIC_URL="https://relay.example.com/team")) as http:
        text = (await http.get("/install.sh")).text
    bin_, log = fake_bin(tmp_path)
    assert run_sh(tmp_path, text, bin_).returncode == 0
    assert any("https://relay.example.com/team/download/" in c for c in calls(log))
    assert "relay use-server https://relay.example.com/team" in calls(log)



# --- A broken install is caught and repaired (Dec 22: a reinstall while Cursor kept Relay's tool server
# running deleted Relay's code but left relay.exe, so every hook failed with "No module named 'relay_cli'") ---

@needs_bash
async def test_sh_repairs_an_install_that_left_relay_broken(tmp_path, offered):
    bin_, log = fake_bin(tmp_path)
    flag = tmp_path / "broken-once"
    flag.write_text("")
    (bin_ / "relay").write_text(f'#!/bin/sh\necho "relay $*" >> "{log.as_posix()}"\n'
                                f'if [ "$1" = "--help" ] && [ -e "{unix(flag)}" ]; then rm "{unix(flag)}"; exit 1; fi\n'
                                'exit 0\n')
    (bin_ / "relay").chmod(0o755)
    done = run_sh(tmp_path, await script("install.sh", offered), bin_)
    assert done.returncode == 0, done.stderr
    installs = [c for c in calls(log) if c.startswith("uv tool install")]
    assert len(installs) == 2 and "Trying again" in done.stdout
    assert "Go back to" in done.stdout


@needs_bash
async def test_sh_says_so_when_relay_stays_broken(tmp_path, offered):
    bin_, log = fake_bin(tmp_path)
    (bin_ / "relay").write_text(f'#!/bin/sh\necho "relay $*" >> "{log.as_posix()}"\n'
                                '[ "$1" = "--help" ] && exit 1\nexit 0\n')
    (bin_ / "relay").chmod(0o755)
    done = run_sh(tmp_path, await script("install.sh", offered), bin_)
    assert done.returncode != 0 and "didn't install completely" in done.stderr
    assert not any(c.startswith("relay use-server") for c in calls(log))  # nothing after a broken install
    assert "Relay is installed" not in done.stdout


@needs_powershell
async def test_ps1_repairs_an_install_that_left_relay_broken(tmp_path, offered):
    bin_, log = fake_cmds(tmp_path)
    flag = tmp_path / "broken-once"
    flag.write_text("")
    (bin_ / "relay.cmd").write_text(f'@echo relay %*>> "{log}"\r\n'
                                    f'@if "%1"=="--help" if exist "{flag}" (del "{flag}" & echo No module named relay_cli 1>&2 & exit /b 1)\r\n')
    done = run_ps(tmp_path, await script("install.ps1", offered), bin_)
    assert done.returncode == 0, done.stderr
    assert len([c for c in calls(log) if c.startswith("uv tool install")]) == 2
    assert "Trying again" in done.stdout and "Go back to" in done.stdout


@needs_powershell
async def test_ps1_says_so_when_relay_stays_broken(tmp_path, offered):
    bin_, log = fake_cmds(tmp_path)
    (bin_ / "relay.cmd").write_text(f'@echo relay %*>> "{log}"\r\n'
                                    '@if "%1"=="--help" (echo No module named relay_cli 1>&2 & exit /b 1)\r\n')
    done = run_ps(tmp_path, await script("install.ps1", offered), bin_, after="'AFTER-RAN'")
    assert "didn't install completely" in (done.stdout + done.stderr)
    assert not any(c.strip().startswith("relay use-server") for c in calls(log))
    assert "Relay is installed" not in done.stdout


@needs_powershell
async def test_ps1_stops_a_relay_an_agent_keeps_running_before_installing(tmp_path, offered):
    # A real program running from Relay's install folder (like the tool server Cursor started).
    import shutil
    import time as clock

    tools = tmp_path / "uvtools"
    held = tools / "relay" / "Scripts"
    held.mkdir(parents=True)
    copy = held / "relay-mcp-standin.exe"
    shutil.copy(r"C:\Windows\System32\PING.EXE", copy)
    running = subprocess.Popen([str(copy), "-n", "120", "127.0.0.1"], stdout=subprocess.DEVNULL)
    try:
        bin_, log = fake_cmds(tmp_path)
        (bin_ / "uv.cmd").write_text(f'@echo uv %*>> "{log}"\r\n@if "%1 %2"=="tool dir" echo {tools}\r\n')
        done = run_ps(tmp_path, await script("install.ps1", offered), bin_)
        assert done.returncode == 0, done.stderr
        assert "Stopping Relay, which your coding agents are using" in done.stdout
        for _ in range(20):
            if running.poll() is not None:
                break
            clock.sleep(0.25)
        assert running.poll() is not None  # stopped, so its files could be replaced
    finally:
        if running.poll() is None:
            running.kill()


@needs_powershell
async def test_ps1_leaves_other_programs_alone(tmp_path, offered):
    import shutil

    elsewhere = tmp_path / "not-relay"
    elsewhere.mkdir()
    copy = elsewhere / "someone-elses.exe"
    shutil.copy(r"C:\Windows\System32\PING.EXE", copy)
    running = subprocess.Popen([str(copy), "-n", "120", "127.0.0.1"], stdout=subprocess.DEVNULL)
    try:
        bin_, log = fake_cmds(tmp_path)
        (bin_ / "uv.cmd").write_text(f'@echo uv %*>> "{log}"\r\n@if "%1 %2"=="tool dir" echo {tmp_path / "uvtools"}\r\n')
        done = run_ps(tmp_path, await script("install.ps1", offered), bin_)
        assert done.returncode == 0, done.stderr
        assert running.poll() is None and "Stopping Relay" not in done.stdout
    finally:
        running.kill()


# --- Other copies of relay (Dec 22: an old pip install, its code gone, was what Cursor started) ---

@needs_powershell
async def test_ps1_points_out_an_old_broken_relay(tmp_path, offered):
    import shutil

    old = tmp_path / "oldpython" / "Scripts"
    old.mkdir(parents=True)
    shutil.copy(r"C:\Windows\System32\PING.EXE", old / "relay.exe")  # "relay --help" fails, like the broken one
    bin_, log = fake_cmds(tmp_path)
    # Later on the PATH than this install's relay, which the installer puts first.
    done = run_ps(tmp_path, await script("install.ps1", offered), bin_, before=f"$env:Path = $env:Path + ';{old}';")
    assert done.returncode == 0, done.stderr
    assert f"An old, broken Relay is at {old / 'relay.exe'}" in done.stdout  # no python.exe there to remove it
    assert "Go back to" in done.stdout


@needs_bash
async def test_sh_points_out_an_old_broken_relay(tmp_path, offered):
    bin_, log = fake_bin(tmp_path)
    old = tmp_path / "oldbin"
    old.mkdir()
    (old / "relay").write_text("#!/bin/sh\necho \"No module named 'relay_cli'\" >&2\nexit 1\n")
    (old / "relay").chmod(0o755)
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    (home / ".local" / "bin" / "relay").write_text("#!/bin/sh\nexit 0\n")
    (home / ".local" / "bin" / "relay").chmod(0o755)
    text = (await script("install.sh", offered)).replace('set -eu\n', f'set -eu\nexport PATH="$PATH:{unix(old)}"\n', 1)
    done = run_sh(tmp_path, text, bin_)
    assert done.returncode == 0, done.stderr
    assert f"An old, broken Relay is at {unix(old)}/relay" in done.stdout
