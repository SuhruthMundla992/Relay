# ignore.py

**Status:** MVP. Written and tested (`tests/test_ignore.py`, 34 cases).

## What it is
Decides what happens to each file *before* it syncs. It used to be a yes/no ("ignored or not"). Now it sorts every file into one of six kinds, because a `.env`, a 300 MB dataset, a `.png` and `app.py` each need different handling.

It stays **pure** (no disk, no network), like everything in `relay_core`: the daemon passes in the path, the size and the first few KB of the file, and gets a decision back. That makes it easy to test.

## The six decisions
| Decision | Example | What the daemon does |
| --- | --- | --- |
| `IGNORE` | `node_modules/`, `.venv/`, `__pycache__/`, `*.log`, `.git/`, `.relay/` | Nothing. Never syncs. |
| `SECRET` | `.env`, `.env.local`, `.env.production` | Never syncs automatically. Asks you whether to share it (see `plan/relay_cli/env_share.md`). |
| `TEXT` | `app.py`, `README.md`, a small `.json` | Normal sync with three-way merge. |
| `BINARY` | `logo.png`, `click.mp3`, a 5 MB `.csv` | Syncs as a whole file. No line-by-line merge is possible. |
| `ASK` | a 40 MB `demo.mp4`, a 200 MB `data/train.csv` | Big. Asks once: "Sync it?" The answer is remembered for the whole project. |
| `TOO_BIG` | a 2 GB video | Never syncs. Tells you once, with the reason. |

## Why not one size cap?
A single cap (say "skip files over 5 MB") silently drops things the team actually needs: the demo video, the dataset the model trains on, a large background image. And it lets through things nobody needs, like a 3 MB log file that changes every second.

So the rules sort by **what the file is**, and only *ask* about size:
- **Kind first.** Generated and machine-specific files (`node_modules`, logs, build output) are ignored whatever their size.
- **Big files are asked about, not dropped.** Above the ask line, the first person to save it gets: "`data/train.csv` is 210 MB. Sync it to the team? [Sync] [Never]". The answer is saved for the project, so nobody else is asked.
- **A hard maximum** only because storage has one. Supabase's free plan limits the size of a single uploaded file (check the current number for your plan), and a hackathon team shouldn't burn its quota on one video.

## Limits (starting values; tune them in the benchmark)
| Limit | Value | Why |
| --- | --- | --- |
| Merge limit | 1 MB | Merging is line by line. Above 1 MB of text (a huge JSON or CSV), merging is slow and the result is meaningless, so it's treated as `BINARY`. |
| Ask line | 10 MB | Most code, images and audio clips are smaller. Datasets and videos usually aren't. |
| Hard maximum | 50 MB for the MVP | Matches the storage plan's per-file limit. Raise it with a paid plan. |

## Text or binary?
Look at the bytes, not the file extension: if the first 8 KB contain a **null byte** (`\x00`, which never appears in normal text), it's binary. This is the same check git uses. A `.csv` is text; a `.png` always contains null bytes.

## Default ignore list, and why
- `node_modules/`, `.venv/` (a **virtual environment**: a per-project folder of installed Python packages): huge, specific to one machine, and reinstallable.
- Build output (`dist/`, `build/`, `__pycache__/`, `*.pyc`): generated, not source.
- **Logs** (`*.log`, `logs/`): they change constantly, so syncing them would flood the team with changes nobody wants. Remove the line from `.relayignore` if a log really matters.
- OS clutter: `.DS_Store`, `Thumbs.db`.
- `.relay/` (the daemon's own state) and `.git/`.

`.env` is **not** on the ignore list any more. It's its own decision, `SECRET`, so it can be shared on purpose.

## `.env` rules
- `.env` and every `.env.*` file are `SECRET`. They're **always** `SECRET`, whatever `.relayignore` says. `.relayignore` can't make a secret sync automatically; only the share prompt can.
- **Except** templates: `.env.example`, `.env.sample` and `.env.template` contain no real values, so they're `TEXT` and sync normally.

## Coding agents' settings are personal (Dec 18, 2026)
Each coding agent's settings files at the project's root (`.mcp.json`, `.claude/settings.json`, `.cursor/mcp.json` and the rest: `PERSONAL_FILES`) are `IGNORE`, always, whatever `.relayignore` says. Relay adds itself to them when you connect your agent, and that must never connect a teammate's. The sync engine also never writes one arriving from a teammate (an older Relay may still send them). Other files in those folders, like `.claude/agents/*.md` or `.github/workflows/`, sync as usual. See `plan/relay_cli/connect.md`.

## What will go in it
```
classify(rel_path, size, head, rules) -> Decision
    rel_path: "src/app.py", with / even on Windows
    size: bytes
    head: the first 8 KB of the file (or less)
    rules: defaults + .relayignore + the project's "Sync it" / "Never" answers
```
Plus `load_rules(relayignore_text, answers)`, which builds the `rules` from text the daemon has already read (so this module still never touches disk).

## Pseudocode
```
classify(rel_path, size, head, rules):
    path = rel_path with \ turned into /
    name = last part of path

    if path starts with ".relay/" or ".git/":            return IGNORE   # can't be overridden
    if name is .env.example / .env.sample / .env.template: (fall through, treat as a normal file)
    elif name == ".env" or name starts with ".env.":      return SECRET   # can't be overridden

    if path matches rules.ignore (defaults + .relayignore): return IGNORE
    if size > HARD_MAX:                                    return TOO_BIG
    if size > ASK_LINE:
        if path matches rules.never:                       return IGNORE
        if path matches rules.allowed_large: (fall through)
        else:                                              return ASK

    if b"\x00" in head or size > MERGE_LIMIT:              return BINARY
    return TEXT
```
Order matters: the safety rules (`.relay/`, `.git/`, secrets) come before anything a user can configure.

## Libraries
`.relayignore` patterns follow `.gitignore` rules (`*.log`, `build/`, `!keep.log`). The `pathspec` package implements them exactly.

## Talks to
- `relay_cli/watcher.py`: classifies each save.
- `relay_cli/sync_engine.py`: `TEXT` gets merged; `BINARY` is sent whole; `ASK` and `SECRET` go to a prompt first.
- `relay_cli/env_share.py`: handles `SECRET`.
- Upload in `relay_cli/main.py`.
- The server runs the same `classify` again as a second line of defense: it rejects `.env` uploads that didn't come through the share endpoint, and anything over the hard maximum.

## Still to decide
- Where the project's "Sync it" / "Never" answers live. Recommendation: in the project's settings on the server, so they reach everyone and show on the dashboard. "Never" could also just add a line to `.relayignore`.
- Big files being written (a video export takes a minute). Wait until the size stops changing for ~2 seconds before asking or uploading.
