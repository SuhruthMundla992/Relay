# projects.py

**Status:** MVP. Create, join, info and the file list are written and tested (`tests/test_projects.py`), with plain codes for our own testing. Sign-in and owner approval are not built.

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

## Pseudocode: create and join (project codes, `dev_mode`)
```
POST /projects    body: ProjectCreate(name, your_name)    reply: ProjectJoined
    code = 6 random characters from "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O or 1/I: easy to read out
    in one transaction:
        project = INSERT INTO projects (name, code, current_version = 0)     # retry with a new code if taken
        member  = INSERT INTO members (project_id, name = your_name)
        token, token_hash = new_device_token()
        INSERT INTO devices (member_id, token_hash)
    return ProjectJoined(project.id, code, token, version = 0)

POST /join        body: JoinRequest(code, your_name)       reply: ProjectJoined
    project = SELECT ... FROM projects WHERE code = upper(code)      # 404 if none
    member, device: same as above
    return ProjectJoined(project.id, code, token, version = project.current_version)
    # the daemon then downloads with GET /projects/{id}/files and fetches what it's missing

GET /projects/{id}/files     reply: FileList
    the newest change for every path, skipping deletes:
    SELECT DISTINCT ON (path) path, hash, size FROM changes ... ORDER BY path, version DESC

new_device_token():
    token = secrets.token_urlsafe(32)          # sent to the laptop ONCE, saved in ~/.relay/login.json
    return token, sha256(token)                 # only the hash is stored (if the database leaks, tokens don't)

who_is_this(request) -> member:                 # a FastAPI dependency every endpoint uses
    token from "Authorization: Bearer <token>"
    SELECT member FROM devices WHERE token_hash = sha256(token)      # 401 if none
```

## Decisions
| Question | Decision | Why |
| --- | --- | --- |
| Accounts for the MVP? | **Project codes**, behind `dev_mode` (as planned for Phase 1). Supabase accounts on Days 8–9. | Gets sync working first. `who_is_this` is the only thing accounts will replace. |
| Who is a "member"? | **One row per person per project**, with a name. No accounts yet. | The board, the feed and conflict notices need names. Accounts later attach a user to members. |
| Upload a new project? | **Publish each file** (no base). | No second upload path. A manifest ("send only the 20 I'm missing") is a later speed-up. |
| Code guessing | 6 characters ≈ 900 million codes. Fine for a demo. | Add rate limiting before the server has a public URL for long. |

## Decided Dec 2, 2026 (replaces "project codes without accounts" above; not built)
- **You must sign in on the website** to create or join a project.
- **A join code only asks to join.** The owner is notified, then accepts or declines. Nothing in the project is readable until they accept.
- **Same name, different person:** "Alex", then "Alex(2)". The same account on a second laptop is the same member, with another device.
- **Wrong codes:** 8 wrong tries, then you have to wait.

- **Sign-in method:** Google, through Supabase.

Proposed, not confirmed: after the owner accepts, the website shows a one-time code (10 minutes) that the laptop swaps for its token.

## As written
- **Plain codes work only in `dev_mode`.** They're for our own testing until sign-in is built.
- **Names:** "Alex", then "Alex(2)". Capitals don't count as different. Until there are accounts, a second laptop also becomes "Alex(2)".
- **Wrong codes:** 8 in a minute, counted across everyone, then joining pauses. A try is counted before its code is looked up, so many at once can't slip past.
- **Two people joining at once** take turns, because joining locks the project's row.
- `GET /projects/{id}` gives the name, code, version and members. `GET /projects/{id}/files` gives every file at one version.
