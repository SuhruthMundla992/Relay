"""Deep tests for the hosting files: fly.toml, Dockerfile, .dockerignore, .gitattributes."""

import fnmatch
import subprocess
import tomllib

import pytest

from conftest import REPO, make_app, make_settings
from relay_server import main

FLY = tomllib.loads((REPO / "fly.toml").read_text())
DOCKER = (REPO / "Dockerfile").read_text()


def test_fly_points_at_the_servers_port_and_health():
    service = FLY["http_service"]
    assert service["internal_port"] == main.PORT
    paths = {getattr(r, "path", None) for r in make_app().routes}
    assert service["checks"][0]["path"] in paths
    assert service["force_https"] is True


def test_fly_is_one_small_sleeping_machine():
    assert FLY["vm"][0]["memory"] == "512mb" and FLY["vm"][0]["size"] == "shared-cpu-1x"
    assert FLY["http_service"]["min_machines_running"] == 0
    assert FLY["http_service"]["auto_stop_machines"] in ("stop", "suspend")
    assert FLY["primary_region"] == "iad"  # ord is closed to new machines (Dec 2026)


def test_fly_never_turns_on_dev_mode_or_holds_secrets():
    env = FLY.get("env", {})
    assert "RELAY_DEV_MODE" not in env
    for secret in ("DATABASE_URL", "RELAY_DATA_KEY", "SUPABASE_ANON_KEY", "RELAY_OLD_DATA_KEYS"):
        assert secret not in env and secret not in (REPO / "fly.toml").read_text().split("#")[0], secret


def test_fly_settings_make_a_valid_server():
    s = make_settings(RELAY_DEV_MODE=False, RELAY_HOST=FLY["env"]["RELAY_HOST"], FLY_APP_NAME="relay-team",
                      RELAY_DOWNLOADS="/app/downloads")
    assert s.host == "0.0.0.0" and s.public_url == "https://relay-team.fly.dev" and not s.dev_mode


def test_dev_mode_on_fly_is_refused():
    with pytest.raises(ValueError):
        make_settings(RELAY_DEV_MODE=True, RELAY_HOST="0.0.0.0", FLY_APP_NAME="relay-team")


def test_dockerfile_runs_the_server_as_a_plain_user():
    assert 'CMD ["relay-server"]' in DOCKER
    assert "USER relay" in DOCKER and DOCKER.index("USER relay") < DOCKER.index("CMD")
    assert f"EXPOSE {main.PORT}" in DOCKER


def test_dockerfile_sets_downloads_where_it_puts_the_package():
    assert "RELAY_DOWNLOADS=/app/downloads" in DOCKER and "/app/downloads" in DOCKER.split("RELAY_DOWNLOADS")[0]


def test_dockerfile_never_copies_everything_or_secrets():
    for line in DOCKER.splitlines():
        if line.startswith("COPY") and "--from" not in line:
            assert ".env" not in line and not line.split()[1] in (".", "./", "*"), line
    assert "fly secrets" in DOCKER or "secrets" in DOCKER.lower()


def test_dockerfile_installs_the_server_extra():
    assert "[server]" in DOCKER


def docker_context():
    """Which repo files Docker would send, following .dockerignore's rules (last match wins)."""
    rules = [r.strip() for r in (REPO / ".dockerignore").read_text().splitlines() if r.strip() and not r.startswith("#")]
    tracked = subprocess.run(["git", "ls-files", "--cached", "--others"], cwd=REPO, capture_output=True,
                             text=True).stdout.split()
    sent = []
    for path in tracked:
        if not (REPO / path).is_file():  # deleted or moved but not yet committed: Docker wouldn't see it
            continue
        keep = True
        for rule in rules:
            negate = rule.startswith("!")
            pattern = rule.lstrip("!").rstrip("/")
            candidates = [path] + ["/".join(path.split("/")[:i]) for i in range(1, path.count("/") + 1)]
            matched = any(fnmatch.fnmatch(c, pattern) or (pattern.startswith("**/") and
                          fnmatch.fnmatch(c.split("/")[-1], pattern[3:])) for c in candidates)
            if matched:
                keep = negate
        if keep:
            sent.append(path)
    return sent


def test_docker_gets_only_code():
    sent = docker_context()
    assert "pyproject.toml" in sent and any(p.startswith("relay_server/") for p in sent)
    for path in sent:
        assert path == "pyproject.toml" or path.split("/")[0] in ("relay_core", "relay_server", "relay_cli"), path
        assert not path.endswith(".env"), path


def test_env_files_are_never_sent_even_inside_code(tmp_path):
    rules = (REPO / ".dockerignore").read_text()
    assert "**/.env" in rules
    assert rules.index("**/.env") > rules.index("!relay_cli/")  # after the re-includes, so it wins


def test_gitattributes_keeps_unix_line_ends_for_the_script():
    out = subprocess.run(["git", "check-attr", "eol", "relay_server/install/install.sh"], cwd=REPO,
                         capture_output=True, text=True).stdout
    assert "eol: lf" in out


def test_server_listens_where_fly_expects():
    assert make_settings(RELAY_HOST="0.0.0.0", RELAY_DEV_MODE=False).host == "0.0.0.0"


def test_package_builds_from_only_what_docker_gets(tmp_path):
    """The Dockerfile's first stage builds the package from the files Docker is sent, with no git history."""
    import shutil
    import sys
    import zipfile

    context = tmp_path / "context"
    for path in docker_context():
        target = context / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / path, target)
    assert not (context / ".git").exists() and not (context / ".env").exists()
    out = tmp_path / "out"
    done = subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "-q", "-w", str(out), str(context)],
                          capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    names = zipfile.ZipFile(next(out.glob("relay-*.whl"))).namelist()
    assert "relay_server/install/install.sh" in names and "relay_cli/app_page/index.html" in names


DEPLOY = (REPO / ".github" / "workflows" / "deploy.yml").read_text()


def test_deploy_runs_only_by_hand_and_from_main():
    on = DEPLOY.split("on:", 1)[1].split("permissions:", 1)[0]
    assert "workflow_dispatch" in on and "push" not in on and "pull_request" not in on
    assert "github.ref == 'refs/heads/main'" in DEPLOY


def test_deploy_keeps_one_machine_and_holds_no_server_secrets():
    assert "--ha=false" in DEPLOY and "scale count 1" in DEPLOY
    for secret in ("DATABASE_URL", "RELAY_DATA_KEY", "SUPABASE_ANON_KEY"):
        assert "secrets." + secret not in DEPLOY and "secrets set" not in DEPLOY, secret
    assert "permissions:\n  contents: read" in DEPLOY


def test_deploy_checks_the_app_name_like_the_server_does():
    import re

    pattern = re.search(r"grep -Eq '([^']+)'", DEPLOY).group(1)
    for good in ("relay-team", "r1"):
        assert re.fullmatch(pattern.strip("^$"), good)
    for bad in ("Relay", "relay team", "-x", ""):
        assert not re.fullmatch(pattern.strip("^$"), bad)
