"""Where the `relay` command starts. See planning/plan/relay_cli/main.md.

`relay hook` runs on every prompt and edit, and the agent waits for it, so it
skips the full command-line app (Typer, httpx and Pydantic take over a second
to load) and goes straight to hooks.py. Every other command loads main.py.

`relay mcp` first leaves a "starting" note (hooks.note_starting), before those slow
imports, so a prompt sent while it starts waits for its session instead of missing it.
"""

import sys


def run() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "hook":
        from relay_cli import hooks

        sys.exit(hooks.cli(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "mcp":
        from relay_cli import hooks

        hooks.note_starting(sys.argv[2:])
    from relay_cli.main import app

    app()
