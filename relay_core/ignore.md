# ignore.py

**Status:** MVP.

## What it is
Decides whether a path should ever sync. It holds the built-in ignore list and reads a project's `.relayignore` file (extra patterns the project adds, the same idea as `.gitignore`).

## What's ignored, and why
- `node_modules/`, `.venv/` (a **virtual environment**: a per-project folder of installed Python packages): huge, specific to one machine, and reinstallable. Syncing them would be slow and break things.
- Build output (`dist/`, `build/`, `__pycache__/`): generated, not source.
- `.env` files: they hold **secrets** (passwords, API keys). These must stay on your laptop. This is a security rule, not just tidiness.
- `.relay/`: the daemon's own state folder.
- `.git/`.

## What will go in it
- `DEFAULT_PATTERNS`: the built-in list.
- `load_patterns(project_root)`: the defaults plus `.relayignore`.
- `is_ignored(relative_path, patterns) -> bool`.

## Libraries
Patterns like `*.log` or `build/` are **glob patterns** (filename matching with wildcards). The `pathspec` package implements `.gitignore` rules exactly, if you want to match git's behavior.

## Talks to
Used by `relay_cli/watcher.py` (don't react to ignored saves) and upload in `relay_cli/main.py` (don't upload them). The server can reject ignored paths too, as a second line of defense.

## Think about before coding
- Should `.env` be impossible to sync whatever `.relayignore` says? (Recommendation: yes, always blocked.)
- Add a file size cap here too (e.g. skip files over 5 MB)?
- Windows paths use `\`. Convert to `/` before matching.
