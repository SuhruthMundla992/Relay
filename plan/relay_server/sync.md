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

## Replies (contract in `plan/relay_core/schemas.md`)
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

## The judge: one pure function, shared with the fake server
The decision "accept, merge or conflict" doesn't need the database. It's a **pure function** (data in, answer out):

```
judge(base, mine, theirs) -> Accept(content, merged) | Clash(regions)
    # each is bytes, or None for "no file" (never existed, or deleted)
    if mine == theirs:                 Accept(mine, merged=False)       # already the same
    if theirs is None and base is None: Accept(mine, merged=False)      # a new file (or re-created)
    if None in (base, mine, theirs):   Clash(whole file)                # delete vs edit, two new files
    if any isn't text:                 Clash(whole file)                # binary: Keep mine / Use theirs
    result = merge(base, mine, theirs)                                   # relay_core/merge.py
    clean -> Accept(result, merged = result != mine)
    else  -> Clash(result.conflicts)
```
`tests/fake_server.py` will import this same function, so the fake and the real server **can't** judge differently. It's tested on its own, without a database.

## Pseudocode: publish
```
POST /projects/{id}/publish   body: PublishChange   reply: Accepted | Conflict | Failed

publish(project_id, change, member):           # member: who's publishing (from the device token)
    # --- 1. Cheap checks, OUTSIDE the lock, so bad requests never make good ones wait ---
    if member isn't in this project:            return Failed(not_allowed)
    if path is bad:                             return Failed(bad_path)
        # absolute, has "..", "\" or "//", or starts with .relay/ or .git/
    if write and len(content) > MAX_FILE_BYTES: return Failed(too_big)
    if write and hash(content) != content_hash: return Failed(bad_content)
    if publish_replies has change.request_id:   return that stored reply      # a retry: same answer

    try:
        # --- 2. Inside ONE transaction, holding the project's row lock ---
        async with db.transaction() as tx:
            current = SELECT current_version FROM projects WHERE id = $1 FOR UPDATE
                      # FOR UPDATE: a second publish to this project waits here until we commit.
                      # This is the "one writer per project" rule, enforced by Postgres.
            if publish_replies has change.request_id:   return it             # two copies of a retry raced
            if change.base_version > current:           reply = Failed(unknown_base)
            elif an open conflict exists for this path: reply = Failed(file_held)
            else:
                latest = newest `changes` row for this path, or None
                if latest is None or latest.version <= (change.base_version or 0):
                    # nobody else touched it since your base: take it as-is
                    reply = accept(tx, change.content, merged=False, summary="No one else had changed it.")
                else:
                    base   = content of path at change.base_version (None if no base / deleted then)
                    theirs = content of latest (None if latest is a delete)
                    verdict = judge(base, change.content, theirs)
                    if verdict is Accept:
                        who = names of everyone who changed this path after your base
                        reply = accept(tx, verdict.content, verdict.merged,
                                       summary=f"Merged with {who}'s change." if merged else "...")
                    else:
                        conflict_id = INSERT INTO conflicts (...open, held_by = member, regions...)
                        reply = Conflict(conflict_id, live_version = latest.version,
                                         other = latest's author, regions, summary)
            if reply isn't Failed(server_error):
                INSERT INTO publish_replies (request_id, reply as JSON)          # same transaction
        # --- 3. After COMMIT, tell everyone (never before: a broadcast of something that
        #        then rolled back would be a lie) ---
        if reply is Accepted:  hub.broadcast(project_id, ChangePublished(...))
        if reply is Conflict:  hub.broadcast(project_id, ConflictOpened(...))
        return reply
    except anything unexpected:
        log it; return Failed(server_error, retryable=True)    # rolled back, nothing stored

accept(tx, content, merged, summary):
    version = current + 1
    UPDATE projects SET current_version = version
    if content is not None: storage.put(tx, project_id, content)   # same transaction: no change without its bytes
    INSERT INTO changes (project_id, version, path, kind, hash, author, summary)
    return Accepted(version, summary, merged_content = content if merged else None)
```

## Pseudocode: catching up and fetching
```
GET /projects/{id}/changes?since=N     reply: ChangesSince
    member must be in the project
    rows = SELECT ... FROM changes WHERE project_id = $1 AND version > N ORDER BY version LIMIT 1000
    return ChangesSince(current_version, [ChangePublished(row) for row in rows])
    # more than 1000 behind: the daemon asks again from the last version it got

GET /projects/{id}/blobs/{hash}        reply: raw bytes
    member must be in the project
    return storage.get(project_id, hash)    # blobs are keyed per project (see storage.md),
                                            # so another project's file can't be reached by its hash
```

## Answers to the old "think about" questions
- **Inside vs outside the lock:** cheap checks (membership, path, size, hash, a stored retry) outside; reading `current_version`, judging, writing the change and the stored reply inside; broadcasting after commit.
- **New and deleted files:** "no file" is `None`. Base is `None` for a new file; Theirs is `None` if main deleted it. `judge` handles every combination.
- **Merged result back to the publisher:** yes, `merged_content`, only when it differs from what they sent.
- **Asyncio lock or row lock:** the **row lock** (`FOR UPDATE`), now that the database is Postgres. It works even with several server processes, and there's no lock code to write.


## Decisions
| Question | Decision | Why |
| --- | --- | --- |
| Where's the version history? | **The `changes` table is the history.** No separate `file_versions` table. | One row per change already says "at version 19, `app.py` became hash X". A file's content at any version is "its newest change at or before that version". One table to keep right instead of two. |
| Stored replies for retries? | **`publish_replies` table, written in the same transaction.** | If the change committed, so did its reply. A crash can't leave one without the other. |
| Broadcast when? | **After commit.** | Never announce something that might roll back. |
| Publish identical content? | **Accepted, as a new version** (like the fake server). | Simple and harmless; a later tidy-up can skip it. |
