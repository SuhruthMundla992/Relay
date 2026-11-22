# pyproject.toml

## What it is
The project's settings file: its name, the Python version it needs, its **dependencies** (other people's libraries Relay uses), and tool settings. **uv** (a fast tool that installs packages and runs your project) reads it.

## Sections
- `[project] dependencies`: libraries needed to run Relay.
  - `fastapi`, `uvicorn`: the web server framework, and the program that runs it.
  - `pydantic`, `pydantic-settings`: define and check data shapes; load settings.
  - `jinja2`: fills in HTML templates.
  - `supabase`, `asyncpg`: talk to Supabase, and directly to its Postgres database.
  - `httpx`, `websockets`: the daemon's network requests and its live connection.
  - `watchdog`: notices file changes.
  - `merge3`: three-way merge on lists of lines.
  - `pathspec`: `.gitignore`-style pattern matching.
  - `mcp`: the official **SDK** (software development kit: a library for building on a platform) for MCP tools.
  - `typer`: builds the `relay` terminal commands.
- `[dependency-groups] dev`: tools only you need while developing: `pytest` (runs tests), `pytest-asyncio` (lets tests use async code), `ruff` (a **linter**, which flags style problems and simple bugs, plus a formatter).
- `[project.scripts]`: makes typing `relay` in a terminal run the `app` object in `relay_cli/main.py`. It won't work until that file defines `app`.
- `[build-system]` / `[tool.hatch...]`: how to package the code. **hatchling** is the packaging tool; it's told which three folders are Relay's code.
- `[tool.pytest.ini_options]`: run async tests automatically; look for tests in `tests/`.

Versions aren't pinned. `uv sync` installs the latest and records exact versions in `uv.lock` (a **lock file**: the exact versions installed, so every machine gets the same ones).

## Getting started
```
uv sync
uv run pytest
```
