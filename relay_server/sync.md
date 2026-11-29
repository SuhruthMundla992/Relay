# sync.py

**Status:** MVP. The core of the server (Week 1, Days 3–7).

## What it is
Accepts changes that daemons **publish** (send to the main version), merges them into the main version, and records them. It also lets daemons **pull** (fetch) the changes they've missed.

## The flow for one published change
1. The daemon sends: project, path, the **base version** it edited from, and the new content.
2. Check permissions (Editor or Owner).
3. Look up the main version's current content for that path ("Theirs").
4. If the base version is the file's current version, nobody else changed it, so accept it as-is.
5. Otherwise, three-way merge Base, Mine (the incoming content) and Theirs with `relay_core/merge.py`.
6. Clean merge: save the blob, add a `changes` row, bump the project's **version counter** (a number that goes up by one with every published change), and tell `hub.py` to broadcast it.
7. Conflict: **don't** change the main version (first to arrive stays live). Open a conflict record through `conflicts.py`, reply "conflict" with its id, and broadcast `conflict_opened` to both people involved. Never store conflict markers as the main version.

## Replies (contract in `relay_core/schemas.md`)
- **`Accepted(version, summary, merged_content)`**: steps 4 and 6. `merged_content` only when step 5 merged, so the publisher's folder matches main. `summary` names who else's change was merged in and where ("Merged with Sam's change to lines 40–52 (`login()`)").
- **`Conflict(conflict_id, live_version, other, regions, summary)`**: step 7.
- **`Failed(reason, retryable, message)`**: everything else that stops a publish: `not_allowed`, `too_big`, `bad_path`, `bad_content`, `unknown_base`, `file_held`, and `server_error` (the only retryable one). Checked **before** taking the project's lock where possible, so bad requests don't make good ones wait.
- **Same `request_id` twice** (a retry after a lost reply): return the stored answer from the first time; never merge twice. **Except `server_error`:** it means nothing happened, so it's never stored, and the retry is handled fresh.
- `tests/fake_server.py` is the daemon tests' stand-in for this file. The real one must give the same answers in the same situations.

## One writer per project
Changes for a project are applied **one at a time, in order**. If two arrive at the same moment, the second waits for the first and then merges against it. Without this, both could read version 17, both write version 18, and one change would vanish. This kind of timing bug is called a **race condition**.

Two ways to enforce it:
- An **asyncio lock** per project (a lock inside this server process that only one task can hold at a time). Simple, and works while there's one server process.
- A database **row lock** (`SELECT ... FOR UPDATE` on the project's row, inside a transaction). Works even with several server processes.

## Also here
- Pull endpoint: "give me every change since version N", so a daemon that was offline (or in review mode) can catch up.

## Think about before coding (pseudocode first)
- Write the publish pseudocode before any code, including what happens inside the lock and what happens outside it.
- New files and deleted files: what are Base and Theirs then?
- Should the merged result go back to the publisher so its folder matches main?
