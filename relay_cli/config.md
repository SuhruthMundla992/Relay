# config.py

**Status:** MVP.

## What it is
Reads and writes the daemon's local state on disk.

## Two places
- `~/.relay/` (in your home folder): your login token and the server's URL. One per laptop.
- `<project>/.relay/`: per-project state: project id, sync mode switches, base versions (see `base_tracker.md`), drafts, Incoming, the offline queue.

`.relay/` is on the ignore list (`relay_core/ignore.py`), so it never syncs.

## Think about before coding
- File format: **JSON** (a plain-text format for structured data) is easy to read and debug. **SQLite** (a small database stored in a single file, built into Python) is safer when several parts of the daemon write at once. Start with JSON?
- Token security: make the token file readable only by you. A later upgrade is the OS **keychain** (the system's secure password store).
