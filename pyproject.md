# pyproject.toml

## What it is
The project's settings file: its name, the Python version it needs, its **dependencies** (other people's libraries Relay uses), and tool settings. **uv** (a fast tool that installs packages and runs your project) reads it.

## Sections
- `[project] dependencies`: what every laptop needs to run `relay`, `relay app`, `relay mcp` and the hooks.
  - `fastapi`, `uvicorn`: the web framework and the program that runs it (the laptop's local page uses them too).
  - `pydantic`: defines and checks data shapes.
  - `httpx`, `websockets`: the daemon's network requests and its live connection.
  - `watchdog`: notices file changes.
  - `pathspec`: `.gitignore`-style pattern matching.
  - `mcp`: the official **SDK** (software development kit: a library for building on a platform) for MCP tools.
  - `typer`: builds the `relay` terminal commands.
  - `python-dotenv`: reads `.env` files.
- `[project.optional-dependencies] server`: only the hosted server needs these, so laptops don't download them. Install with `pip install -e ".[server]"`.
  - `asyncpg`: talks directly to the Postgres database.
  - `cryptography`: seals files and prompts (`relay_server/vault.py`).
  - `pydantic-settings`: loads the server's settings.
- `jinja2`, `supabase` and `merge3` were removed (2026-12-21): no code imported them.
- `[dependency-groups] dev`: tools only you need while developing: `pytest` (runs tests), `pytest-asyncio` (lets tests use async code), `ruff` (a **linter**, which flags style problems and simple bugs, plus a formatter).
- `[project.scripts]`: makes typing `relay` in a terminal run the `app` object in `relay_cli/main.py`. It won't work until that file defines `app`.
- `[build-system]` / `[tool.hatch...]`: how to package the code. **hatchling** is the packaging tool; it's told which three folders are Relay's code.
- `[tool.pytest.ini_options]`: run async tests automatically; look for tests in `tests/`.

Versions aren't pinned. `uv sync` installs the latest and records exact versions in `uv.lock` (a **lock file**: the exact versions installed, so every machine gets the same ones).

## Getting started
```
uv sync --extra server
uv run pytest
```
