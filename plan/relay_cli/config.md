# config.py

**Status:** MVP. Written and tested (`tests/test_config.py`; one case is macOS/Linux only).

## What it is
Reads and writes the daemon's own notes on disk: its **state**. It never touches your project files (that's `files.py`), but it uses `files.write_atomic` to save, so a crash can't leave a half-written state file.

## State, not history
`.relay/` holds **what is true right now**, not a log of everything that happened.
- Each file has **one** base entry. Every sync **overwrites** it.
- The offline queue says **which files** have unsent changes, not every save. It's emptied once they're sent.
- An open conflict is listed until it's decided, then removed.

So the size depends on **how many files** the project has (about 120 bytes each), not on how many changes were made. 300 files ≈ 36 KB, after 10 changes or 10,000. The **history** of every version lives on the server.

## Two places
- `~/.relay/login.json` (your home folder): the server's URL and one token per project. One file per laptop. Readable only by you.
- `<project>/.relay/`: one project's state, split by topic so each save rewrites only a small file:

| File | Holds | Saved when |
| --- | --- | --- |
| `settings.json` | project id, sync mode, `.env` "don't ask again" | you change a setting |
| `bases.json` | each file's base version and hash (`base_tracker.py`) | every sync of a file |
| `held.json` | files held by an open conflict | a conflict opens or is decided |
| `queue.json` | files with unsent changes (`offline_queue.py`) | going offline, and after each send |
| `daemon.json` | the running daemon's process id and local port | the daemon starts or stops |
| `bases/<hash>` | cached base contents, for merging | a base changes |

`.relay/` is always ignored (`relay_core/ignore.py`), so none of this ever syncs.

## Decisions
| Question | Decision | Why |
| --- | --- | --- |
| JSON or SQLite? | **JSON.** | Tiny (KB), easy to open and read while debugging. SQLite's strengths (many writers, queries, huge data) aren't needed. |
| One file or several? | **One per topic.** | A base update rewrites `bases.json`, not everything. |
| Crash mid-save? | **`write_atomic`.** | The file is the old version or the new one, never half. |
| A broken file anyway (edited by hand, disk error)? | **Keep a copy, start from empty, warn.** | Renamed to `bases.json.broken-<time>` for debugging. A startup scan (`base_tracker.md`) rebuilds what it can. |
| Who writes state? | **Only the running daemon.** | See below. |

## One writer: the daemon
Commands like `relay mode review` or `relay env share` run as **separate programs** while the daemon is running. If both wrote `settings.json`, one could overwrite the other's change (the daemon loads settings, the command saves a new mode, the daemon saves its old copy back, and the mode change is lost).

So **only the daemon writes state**:
- When the daemon starts, it records its process id and a local port in `.relay/daemon.json`.
- A command checks `daemon.json`. If the daemon is running, the command **sends it a request** ("switch to review mode") over that local port, and the daemon changes its memory, saves, and replies.
- If the daemon isn't running, the command is the only program touching the folder, so it may load and save state directly.
- A second daemon on the same folder refuses to start ("Relay is already running for this folder"), for the same reason.

## Decided: `login.json` holds one token per project (written)
```
{"server_url": "https://...", "projects": {"<project id>": "<token>"}}

save_login(project_id, token, server_url):
    login = what's saved now, or an empty one
    if a different server_url is saved: stop and say so      # never send old tokens to a new server
    add or replace this project's token; keep the others; save
load_token(project_id) -> (server_url, token), or None if you haven't joined
```
- **Why:** a token belongs to one member of one project, so someone in two projects has two.
- **HTTPS only:** an `http://` address is refused unless it's this laptop, so a token is never sent unencrypted.
- If your own server moves to a new address, change `server_url` with a separate, deliberate command.

## Which server: `server.json` (written Dec 21, 2026)
`<home>/.relay/server.json` holds the server `relay use-server` chose; the installer runs it. Order: `--server`, then `RELAY_SERVER`, then `server.json`, then this computer's own server (`LOCAL_SERVER`). Choosing a server is refused if `login.json` already has projects on another one, like joining is. A damaged `server.json`, or one edited by hand to a plain http address, is ignored (with a warning).

## Pseudocode
```
STATE_DIR = ".relay"

load(project_root, name, default):
    path = project_root / ".relay" / name
    if path doesn't exist:
        return default
    try:
        return json.loads(path.read_text("utf-8"))
    except broken JSON:
        rename it to name + ".broken-" + time      # keep it for debugging
        warn "Relay's saved state for <name> was damaged; rebuilding it"
        return default

save(project_root, name, data):
    text = json.dumps(data, indent=2, sort_keys=True)  # readable, stable order
    files.write_atomic(project_root, project_root / ".relay" / name, text.encode("utf-8"))

load_token() / save_login():                      # see the login.json decision above
    same, but in ~/.relay/login.json (write_atomic with Path.home() as the root)
    after saving: make the file readable only by you

running_daemon(project_root) -> port or None:
    info = load(project_root, "daemon.json", None)
    if info and process info["pid"] is still alive:
        return info["port"]
    return None                                   # not running, or left over from a crash

claim_daemon(project_root, port):                 # called once, when the daemon starts
    if running_daemon(project_root):
        stop: "Relay is already running for this folder"
    save(project_root, "daemon.json", {pid: my process id, port: port})
```

## Written differently from the pseudocode
- `claim_daemon` also stores a random **token** and returns it. Commands must send it, so other programs on the laptop can't control the daemon.
- `release_daemon` removes `daemon.json` when the daemon stops cleanly.
- **Checking a process is alive on Windows** asks Windows directly (`OpenProcess`). The usual trick, `os.kill(pid, 0)`, only *checks* on macOS/Linux, but on Windows it **ends the process**.
- A file that isn't valid UTF-8 counts as damaged, the same as broken JSON.
- A finished process's id can be reused by a new, unrelated program. Rare, and the worst case is "Relay is already running" until that program exits.

## Still to decide
- How the command talks to the daemon: a small HTTP server on `localhost` (simple, and `local_api.py` is planned anyway) or a named pipe. Recommendation: localhost HTTP, with a random token in `daemon.json` so other programs can't send it commands.
- Making `login.json` readable only by you: `chmod 600` on macOS/Linux. On Windows, your home folder is already private to you; the OS **keychain** (secure password store) is a later upgrade.
