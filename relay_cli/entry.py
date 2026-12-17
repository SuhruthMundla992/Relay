"""Where the `relay` command starts. See plan/relay_cli/main.md.

`relay hook` runs on every prompt and edit, and the agent waits for it, so it
skips the full command-line app (Typer, httpx and Pydantic take over a second
to load) and goes straight to hooks.py. Every other command loads main.py.
"""

import sys


def run() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "hook":
        from relay_cli import hooks

        sys.exit(hooks.cli(sys.argv[2:]))
    from relay_cli.main import app

    app()
