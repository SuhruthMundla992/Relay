# projects.py

**Status:** MVP.

## What it is
The **API** endpoints (URLs that other programs call, as opposed to pages for people) for whole projects.

## What will go in it
- Create a project: empty, or from `relay upload` with a set of files.
- List "My Projects" and "Shared with me".
- Download a project: the list of paths and hashes at the current version, so the daemon can fetch whatever it's missing.
- Rename; delete (owner only).
- Phase 1 (`dev_mode`): create and join with a temporary project code instead of accounts.

## Talks to
permissions.py, db.py, storage.py.

## Think about before coding
- Uploading a 300-file project: one big request, or a **manifest** first (the list of path → hash), so the server can reply "I already have 280 of these, send only these 20"?
