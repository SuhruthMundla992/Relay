"""Shared helpers for the deep tests. GitHub Actions never runs this folder (pyproject's testpaths is tests/).

Run:  python -m pytest deep_tests -q
"""

import os
import sys
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parent.parent
GOOD = "postgresql://user:pw@db.example:5432/postgres?sslmode=require"
WHEEL = "relay-0.1.0-py3-none-any.whl"


def make_settings(**env):
    from relay_server.config import Settings

    base = {"DATABASE_URL": GOOD, "RELAY_DEV_MODE": True}
    base.update(env)
    return Settings(_env_file=None, **{k: v for k, v in base.items() if v is not None})


def make_app(**env):
    from relay_server import main

    return main.create_app(make_settings(**env))


def client(app, base_url="http://test"):
    """No lifespan: these routes never touch the database."""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base_url)


@pytest.fixture
def offered(tmp_path):
    folder = tmp_path / "downloads"
    folder.mkdir()
    (folder / WHEEL).write_bytes(b"pretend wheel")
    (folder / "secret.txt").write_text("not for download")
    (tmp_path / "outside.txt").write_text("outside")
    return folder


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    """Never the real login.json or server.json."""
    monkeypatch.setenv("RELAY_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("RELAY_SERVER", raising=False)
    for name in ("FLY_APP_NAME", "RELAY_PUBLIC_URL", "RELAY_DOWNLOADS"):
        monkeypatch.delenv(name, raising=False)


def laptop_python() -> Path | None:
    """A Python with Relay installed WITHOUT the server parts (DEEP_LAPTOP_PYTHON), if there is one."""
    found = os.environ.get("DEEP_LAPTOP_PYTHON")
    return Path(found) if found and Path(found).exists() else None


BASH = next((p for p in (r"C:\Program Files\Git\bin\bash.exe", "/usr/bin/bash", "/bin/bash") if Path(p).exists()), None)
ON_WINDOWS = sys.platform == "win32"
