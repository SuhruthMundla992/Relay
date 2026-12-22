"""Deep tests for the package laptops install: what's in it, and that laptops need no server parts."""

import ast
import subprocess
import sys
import tomllib
import zipfile

import pytest

from conftest import REPO, laptop_python


@pytest.fixture(scope="module")
def wheel(tmp_path_factory):
    out = tmp_path_factory.mktemp("wheel")
    subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "-q", "-w", str(out), str(REPO)],
                   check=True, capture_output=True, timeout=300)
    return next(out.glob("relay-*.whl"))


def test_wheel_holds_what_the_server_and_laptops_need(wheel):
    names = zipfile.ZipFile(wheel).namelist()
    for needed in ("relay_server/install/install.ps1", "relay_server/install/install.sh",
                   "relay_server/install/welcome.html", "relay_cli/app_page/index.html", "relay_cli/tls.py",
                   "relay_server/downloads.py", "relay_server/limits.py"):
        assert needed in names, needed
    assert any(n.startswith("relay_server/migrations/") and n.endswith(".sql") for n in names)


def test_wheel_holds_no_secrets_or_tests(wheel):
    for name in zipfile.ZipFile(wheel).namelist():
        assert not name.endswith(".env") and "/.env" not in name, name
        assert not name.startswith(("tests/", "deep_tests/", "bench/", ".github/")), name
        assert "HANDOFF" not in name and "METRICS_NOTES" not in name, name


def test_wheel_requirements(wheel):
    z = zipfile.ZipFile(wheel)
    meta = z.read(next(n for n in z.namelist() if n.endswith("METADATA"))).decode()
    reqs = [line.split(":", 1)[1].strip() for line in meta.splitlines() if line.startswith("Requires-Dist")]
    plain = {r.split(";")[0].split("[")[0].split(">")[0].strip() for r in reqs if "extra ==" not in r}
    server = {r.split(";")[0].strip() for r in reqs if "extra == 'server'" in r}
    assert {"asyncpg", "cryptography", "pydantic-settings"} == server
    assert not plain & {"asyncpg", "pydantic-settings", "jinja2", "supabase", "merge3"}


DIST = {"dotenv": "python-dotenv", "uvicorn": "uvicorn", "fastapi": "fastapi", "pydantic": "pydantic",
        "httpx": "httpx", "websockets": "websockets", "watchdog": "watchdog", "pathspec": "pathspec",
        "mcp": "mcp", "typer": "typer", "asyncpg": "asyncpg", "cryptography": "cryptography",
        "pydantic_settings": "pydantic-settings", "starlette": "fastapi"}


def third_party_imports(folder):
    found = set()
    for path in (REPO / folder).rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                found.add(node.module.split(".")[0])
    return {m for m in found if m not in sys.stdlib_module_names and not m.startswith("relay")}


def declared():
    project = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]
    name = lambda r: r.split("[")[0].split(">")[0].split("=")[0].strip()
    return {name(r) for r in project["dependencies"]}, {name(r) for r in project["optional-dependencies"]["server"]}


def test_laptop_code_only_imports_laptop_packages():
    core, _ = declared()
    for module in third_party_imports("relay_cli") | third_party_imports("relay_core"):
        assert DIST.get(module, module) in core, module


def test_server_code_imports_are_declared():
    core, server = declared()
    for module in third_party_imports("relay_server"):
        assert DIST.get(module, module) in core | server, module


def test_laptop_code_never_imports_server_code():
    for path in (REPO / "relay_cli").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("relay_server"), path
            if isinstance(node, ast.Import):
                assert not any(a.name.startswith("relay_server") for a in node.names), path


@pytest.mark.skipif(laptop_python() is None, reason="set DEEP_LAPTOP_PYTHON to a laptop-only install")
def test_every_laptop_module_imports_without_server_parts():
    code = ("import importlib, pkgutil, sys, relay_cli, relay_core\n"
            "for pkg in (relay_cli, relay_core):\n"
            "    for m in pkgutil.walk_packages(pkg.__path__, pkg.__name__ + '.'):\n"
            "        if m.name != 'relay_cli.__main__': importlib.import_module(m.name)\n"
            "bad = [m for m in ('asyncpg', 'pydantic_settings', 'relay_server') if m in sys.modules]\n"
            "print('BAD', bad)\n")
    done = subprocess.run([str(laptop_python()), "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    assert "BAD []" in done.stdout


@pytest.mark.skipif(laptop_python() is None, reason="set DEEP_LAPTOP_PYTHON to a laptop-only install")
def test_laptop_install_has_no_database_driver():
    done = subprocess.run([str(laptop_python()), "-c", "import asyncpg"], capture_output=True, text=True)
    assert done.returncode != 0
