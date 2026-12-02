# sync_engine.py

**Status:** MVP (live mode). Written and tested (`tests/test_sync_engine.py`, 38 cases, against `tests/fake_server.py`). The two switches come after the MVP.

## What it is
The daemon's decision-maker. Everything else in the daemon either *notices* things (watcher, ws_client) or *stores* them (base_tracker, config). The sync engine is the one place that **decides and acts**.

It follows your two **sync mode** switches:

| | Switch on | Switch off |
| --- | --- | --- |
| Your save (**auto-share**) | Publish to the main version now | Keep it as a **draft** until you run `relay publish` |
| A teammate's change (**auto-receive**) | Bring it into your file now | Add it to the **Incoming** list until you run `relay pull` |

Both on = live mode. Share on, receive off = review mode. Both off = manual mode: like git push and pull, with no git setup. **Live mode only for the MVP.**

## The big idea: the server is the only judge
The daemon **never merges files itself**. Whenever your edits and a teammate's meet, the daemon sends your version to the server, and the server merges (it has every version, so it always has the right base). The answer is one of the three from the contract (`plan/relay_core/schemas.md`):

- `Accepted` → write `merged_content` if there is one, move the base.
- `Conflict` → leave your file alone, hold it.
- `Failed` → tell you; retry only if it's `server_error`.

Why:
- **One merge, in one place.** The server already has to merge (`sync.py`). A second merge on every laptop would be a second copy of the hardest code, and two copies can disagree.
- **Conflicts are always server records,** with an id both people see, even when the clash was noticed on your laptop.
- **The daemon needs only each file's base version and hash,** not the base *content*. So `base_tracker.set(..., keep_content=False)` for everything in the MVP. (Local merging, e.g. while offline, is a later upgrade; the content cache is already built for it.)

The cost: bringing in a teammate's change while you have unpublished edits takes a network round trip. But that change only arrived *over* the network, so the connection is there.

## One queue, one event at a time
Everything that can happen goes into **one** line (an `asyncio.Queue`), and a single worker handles events strictly in order:

```
watcher  ── Changed / Gone ──┐
ws_client ─ ChangePublished, ┤
            ConflictResolved │
            Reconnected      ├──► [ queue ] ──► worker: handle one event, fully, then the next
timer ───── Tick ────────────┤
commands ── Stop ────────────┘
```
- **Why:** your save and Sam's change to `app.py` can arrive at the same instant. In one line, the second always sees the result of the first, and nothing needs a lock. Same "one writer" idea as the server's `sync.py`.
- **The cost:** while the worker waits on a publish, other events wait. Fine at hackathon scale. Every server call has a **timeout** (~10 s), after which it counts as offline, so a slow server can't freeze the daemon.
- **Your own change, pushed back to you:** the server broadcasts to everyone, you included. The push queues up behind the publish's reply, which has already moved your base to that version, so the push is skipped (rule: skip any change at or below your base version).

## What the engine remembers (all in `.relay/`, saved on every change)
| State | File | Holds |
| --- | --- | --- |
| Bases | `bases.json` (base_tracker) | each synced file's version and hash |
| Pending | memory only | files saved but not yet published: `path → (first_save, last_save)`. Rebuilt by the startup scan after a crash. |
| Held | `held.json` | files waiting on a conflict: `path → {conflict_id, held_hash, summary}` |
| Unsent | `queue.json` | files that couldn't be sent (offline): `path → {request_id, content_hash}` |
| Seen | `sync.json` | the highest project version processed, for "changes since N" |

## Each file's states
```
            save                 delay passes               Accepted
  SYNCED ─────────► PENDING ───────────────────► (publish) ─────────► SYNCED
    ▲                 ▲  └─ more saves restart        │ │ offline / server_error
    │                 │     the timer                 │ └────────────► UNSENT ── reconnect ──► (publish)
    │                 └───────────────────────────────┘ Conflict / file_held
    │                                                 ▼
    └────────────── ConflictResolved ◄──────────── HELD   (your saves stay local)
```

## Pseudocode
```
PUBLISH_DELAY    = 1.5 s     # publish once a file has been quiet this long
MAX_PUBLISH_WAIT = 10 s      # ...or this long after its first save, whatever happens
TIMEOUT          = 10 s      # per server call; after this it counts as offline
TICK             = 0.1 s

class SyncEngine(root, server, bases, loop_guard, watcher, notify, clock):
    # server: publish(PublishChange) -> PublishResult, changes_since(n) -> ChangesSince,
    #         fetch(hash) -> bytes. Any of them may raise Offline.
    #         Passed in: the real one is api_client.py; tests pass a FakeServer.
    # notify(text): tell the person (terminal now, desktop notifications later).
    queue; pending = {}; held = load("held.json"); unsent = load("queue.json")
    seen = load("sync.json").seen

    # ---------------- the worker ----------------
    run():
        startup()
        loop forever:
            event = await queue.get()
            try: handle(event)
            except Offline: (each handler already saved what it needs to retry)
            except Exception: log it; carry on        # one bad event never stops syncing
            if event is Stop: return

    handle(event):
        Changed / Gone      -> on_save(event)
        Tick                -> publish_due()
        ChangePublished     -> on_incoming(event)
        ConflictResolved    -> on_resolved(event)
        Reconnected         -> catch_up(); retry_unsent()
        Stop                -> publish every pending file now; stop the watcher

    # ---------------- 1. your save ----------------
    on_save(report):
        path = report.path
        if path in held:  return                          # stays local until the conflict is decided
        if report is Changed:
            if decision is SECRET:  env_share prompt; return    # never published here
            if decision is ASK:     ask "Sync it?" once; return
            if decision is TOO_BIG: notify once; return
            if same_as_base(path, report):  pending.pop(path); return   # Ctrl+S with no edits, etc.
        else (Gone):
            if no base:  return                           # never synced: nothing to tell anyone
        start or restart pending[path]                    # the publish delay

    same_as_base(path, report):
        base = bases.get(path)
        return base and hash(stored_form(report)) == base.hash

    stored_form(report):                                  # what the server stores and hashes
        TEXT  -> data with "\r\n" turned into "\n"
        BINARY -> data as-is
        (TEXT that isn't valid UTF-8 is treated as BINARY)

    publish_due():                                         # every TICK
        for path in pending, oldest first:
            if quiet for PUBLISH_DELAY or waiting for MAX_PUBLISH_WAIT:
                pending.pop(path); publish(path)

    # ---------------- 2. publishing ----------------
    publish(path):
        now = watcher.check(path)                          # what's on disk NOW, not at the first save
        base = bases.get(path)
        if now is None:  return                            # ignored or our own write: nothing to send
        if now is Gone:  change = delete(path, base.version)
        else:            content = stored_form(now)
                         if base and hash(content) == base.hash: return   # edited back to the base
                         change = write(path, base.version or None, content)
        change.request_id = unsent[path].request_id if the same content is being retried, else a new id
        try:
            reply = await server.publish(change)  (TIMEOUT)
        except Offline:
            unsent[path] = (change.request_id, change.content_hash); save; return
        unsent.pop(path); save
        match reply:
            Accepted  -> accepted(path, change, reply)
            Conflict  -> hold(path, reply.conflict_id, reply.summary, now)
            Failed    -> failed(path, reply)

    accepted(path, change, reply):
        if change is a delete:  bases.remove(path); return
        if reply.merged_content is None:
            bases.set(path, reply.version, change.content, keep_content=False)
            return
        # The server merged in someone else's change: bring it into your file...
        if file on disk still equals what we sent:
            write_file(path, reply.merged_content)          # loop guard first, then write_atomic
            bases.set(path, reply.version, reply.merged_content, keep_content=False)
        else:
            # ...unless you saved again while the publish was on its way. NEVER overwrite a save the
            # server hasn't seen: leave the file and the base alone, and publish again. The server
            # merges from the old base and keeps both: its main has your earlier edits + theirs.
            pending[path] = now
        notify(reply.summary) if someone else's change was merged in

    failed(path, reply):
        if reply.retryable:                    unsent[path] = ...; save     # retried on reconnect
        elif reply.reason is FILE_HELD:        mark held (conflict already open)
        else:                                  notify(reply.message) once   # your next save tries again

    # ---------------- 3. a teammate's change ----------------
    on_incoming(e):
        base = bases.get(e.path)
        if base and e.version <= base.version:  pass       # already have it (e.g. our own change, echoed)
        elif e.path in held:  pass                         # the conflict decides; ConflictResolved brings it
        elif you_have_edits(e.path):
            # Your edits and theirs meet: let the server judge. Publish yours now (skipping the
            # delay) from YOUR base; Accepted brings back the merged file, Conflict holds it.
            pending.pop(e.path); publish(e.path)
        else:
            apply(e)                                       # may raise Offline: then `seen` isn't moved,
        seen = max(seen, e.version); save                  # and catch-up brings this change again

    you_have_edits(path):
        now = watcher.check(path)    (ignoring the loop guard: a plain look)
        base = bases.get(path)
        if base is None:  return now is a file             # you created a file with the same name
        if now is Gone:   return True                      # you deleted it, unpublished
        return hash(stored_form(now)) != base.hash

    apply(e):                                               # no edits of yours: just take theirs
        if e.kind is delete:
            loop_guard.expect_write(e.path, None); delete the file; bases.remove(e.path)
        else:
            data = await server.fetch(e.content_hash)       # checked against the hash
            write_file(e.path, data)
            bases.set(e.path, e.version, data, keep_content=False)

    write_file(path, stored):                               # the ONLY way the engine writes your files
        target = files.project_path(root, path)
        disk = files.encode_for_disk(target, stored as text) for TEXT, stored as-is for BINARY
        loop_guard.expect_write(path, hash(disk))           # 1. "this next write is mine"
        files.write_atomic(root, target, disk)             # 2. swap it in
        # 3. the caller moves the base AFTER this returns: never ahead of the file

    # ---------------- 4. conflicts ----------------
    hold(path, conflict_id, summary, now):
        held[path] = {conflict_id, held_hash: hash of your file on disk, summary}; save
        notify(summary)                                     # "You and Sam both changed login()"

    on_resolved(e):                                          # someone chose mine / theirs / combined
        h = held.pop(e.path); save
        if h is None:  # not ours: just a normal change for us
            return     # the ChangePublished for e.version brings it
        decided = await server.fetch(e.content_hash)
        if e.choice is mine:
            bases.set(e.path, e.version, decided)            # your held version is main now; any edits you
                                                             # made since show up as normal unpublished edits
            if you_have_edits(e.path): pending[e.path] = now
        elif your file still equals held_hash:               # no edits while held
            write_file(e.path, decided); bases.set(e.path, e.version, decided)
        else:                                                # you kept editing a file someone decided against
            copy your file to .relay/backups/<path>.<time>   # never lose work
            write_file(e.path, decided); bases.set(e.path, e.version, decided)
            notify("Sam's version of app.py was chosen. Your edits while it was held are saved in ...")

    # ---------------- 5. startup and reconnecting ----------------
    startup():
        catch_up()                                          # 1. teammates' changes while you were away
        scan = bases.scan(watcher.snapshot())               # 2. your changes while the daemon was off
        for path in scan.new + scan.changed + scan.deleted:
            on_save(watcher.check(path) or Gone(path))      #    same path as a live save
        retry_unsent()

    catch_up():
        for e in (await server.changes_since(seen)).changes:  on_incoming(e)

    retry_unsent():
        for path in unsent:  publish(path)                  # same request_id if the content is unchanged
```

## Decisions
| Question | Decision | Why |
| --- | --- | --- |
| Who merges? | **The server**, except your own save racing a publish (below). | One copy of the hardest code. Conflicts always get a server record. The daemon only needs base versions and hashes. |
| One queue or one per file? | **One queue.** | No races between your save and an incoming change; no locks. |
| When to publish? | **1.5 s after the last save, 10 s at most.** | One publish per burst of auto-saves. |
| Your save during a publish? | **Merge your newest edits onto the server's merged file** (base = what you sent), then publish again. | Never overwrite a save the server hasn't seen, and no false conflicts with your own edits. |
| Incoming change + your unpublished edits? | **Publish yours now.** | The server merges or opens a conflict; no local merge. |
| Your own change pushed back? | **Skip anything at or below your base version.** | Also covers catch-up returning changes you already have. |
| Edits while held, then the other version is chosen? | **Back up your file in `.relay/backups/`, then write the decision.** | Never lose work; tell the person where it went. |
| Retry after a lost reply? | **Same `request_id` if the content is unchanged.** | The server returns its stored answer instead of merging twice. |
| Startup order? | **Catch up first, then your offline edits.** | Your edits then go out against the newest main, so the server's merge sees everything. |
| Base content cache? | **Not used in the MVP** (`keep_content=False`). | The daemon doesn't merge. Kept for offline merging later. |

## Written differently from the pseudocode
- **The daemon merges in one narrow case: you saved again while a publish was on its way.** The pseudocode said "leave the file and base alone, publish again from the old base". Testing showed that gives **false conflicts**: your first edit is in main now, and your next one is usually right next to it, so the server sees both sides changing the same spot. Instead: `merge(base = what you sent, mine = your file now, theirs = the merged reply)`. Your own edits can't clash with themselves, and only a real clash with the teammate's lines fails. If that merge isn't clean (or the file is binary), nothing is written, and the next publish goes from the old base, as planned. Either way no edit is lost.
- **`watcher.check(path, skip_own_writes=False)`**: a plain look at the disk for the engine, which must never use up the loop guard's notes (only the watcher's own reports should).
- **Text vs binary** is decided from the bytes (`is_text`: no null byte up front, at most 1 MB, valid UTF-8), the same rule as `classify()`. It's used both for what gets published and for writing teammates' changes back in your file's line-ending style.
- **Told once:** secrets, "Sync it?" files, too-big files, conflict markers and non-retryable failures are each told once per file, not on every save.
- **A locked file at publish time** is marked pending again and retried after the next quiet period.

## Changes this needed elsewhere (done)
- `ConflictResolved` (schemas.py) has **`content_hash`**, so the engine can fetch the decided version.
- `relay_server/sync.py` must keep **every version's content** (it does: blobs by hash) so it can merge from an old base.

## By file kind (from `relay_core/ignore.py`)
- `TEXT`: everything above. Stored and hashed with `\n` line endings; written back in the file's own style (`files.encode_for_disk`).
- `BINARY` (images, audio, video, big text): sent and received whole. If both sides changed it, the server answers `Conflict` with only **Keep mine** / **Use theirs**.
- `ASK`: not published until someone answers "Sync it?". Then it's `BINARY` (or `IGNORE` for "Never").
- `SECRET`: handed to `env_share.py`. Never published here.
- `IGNORE` / `TOO_BIG`: nothing (`TOO_BIG` tells you once).

## Publish delay, in more detail
- Five auto-saves within a few seconds → **one** publish.
- The delay is **per file**: a burst on `auth.py` doesn't hold back `routes.py`.
- Same idea as the watcher's 200 ms debounce, one level up: the watcher merges *events* into one save; this merges *saves* into one publish.
- **Stopping the daemon** publishes everything pending first (or queues it), so nothing is lost.
- Trade-off: teammates see your save ~1.5 s later instead of ~0.2 s. Still feels live.
- **The feed** groups the same way: "Alex edited `auth.py`" once per burst.
- **Half-finished code still syncs** once you pause for 1.5 s; that's live mode. Review mode (later) keeps saves local until `relay publish`.

## Known gaps (fine for the MVP)
- **Your editor has unsaved changes when a teammate's change is written** to the file: that's between you and your editor (VS Code warns you when you next save). Relay only sees the disk.
- **Never publish a file that contains conflict markers** (`<<<<<<<`): a safety check for markers pasted in by hand. Cheap; add it in `publish`.
- **Offline for a long time:** `unsent` holds only *which* files, so their latest content goes out on reconnect, against the base they were edited from. Good enough; no per-save history while offline.

## Think about before coding
- `PUBLISH_DELAY`: 1.5 s is a guess. Try 1 s and 2 s with a real agent and VS Code auto-save.
- Switching modes mid-session (later): what happens to drafts and to Incoming?

## Decisions missed while offline (written)
A laptop that's offline when a conflict is decided never hears the announcement. So it asks:
- **When:** at startup, on reconnecting (before catching up), and every 30 seconds while any file is held.
- **A conflict of your own:** ask the server about it, and apply the decision if there is one.
- **Held because someone else has a conflict in the file:** the server never took your edits, so send them again **from the base you made them on**. It merges them, opens a conflict, or says it's still held. The decision is never overwritten, and your edits aren't either.
- **Newer changes:** changes to a held file are skipped, so after a decision `seen` moves back and `catch_up` brings them.
- **News about an older conflict** in the same file is ignored.
- `catch_up` keeps asking until there's nothing left, since one reply holds at most 1,000 changes.
