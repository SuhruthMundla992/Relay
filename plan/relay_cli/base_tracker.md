# base_tracker.py

**Status:** MVP. Written and tested (`tests/test_base_tracker.py`, 17 cases).

## What it is
Remembers, for each file in your copy, which version of the main project it was last synced from, and that version's content hash. This is the **Base** in the three-way merge (see `plan/relay_core/merge.md`). It keeps the bases in memory and saves them to `.relay/bases.json` through `config.py` every time one changes.

## Why
To merge, Relay has to know what *you* changed, and the only way to tell is to compare your file now with how it looked when you last synced. Without the base, any difference between your file and main could be yours or theirs, and there's no way to know which.

## What's stored
State, not history: one entry per file, overwritten on every sync.
```
bases.json:
{
  "src/app.py": {"version": 17, "hash": "9e26bf36..."},
  "README.md":  {"version": 4,  "hash": "e3b0c442..."}
}
.relay/bases/9e26bf36...   <- the base content itself, cached for merging
```
The hash is of the **stored, `\n`-normalized** content (what the server keeps), not your file's bytes on disk.

## Pseudocode
```
class BaseTracker:
    __init__(project_root):
        self.bases = config.load(project_root, "bases.json", {})   # path -> {version, hash}

    get(path) -> {version, hash} or None
        None means "never synced": a new file

    content(path) -> text
        hash = self.bases[path].hash
        if .relay/bases/<hash> exists: return it
        otherwise fetch it from the server by hash (api_client), cache it, return it

    set(path, version, content):          # computes the hash itself
        save content to .relay/bases/<hash> first   # an extra cached blob is harmless
        self.bases[path] = {version, hash}
        config.save(project_root, "bases.json", self.bases)
        delete cached blobs no base points to any more

    remove(path):                                   # the file was deleted and that synced
        del self.bases[path]; save
```

## The order that makes crashes safe
**Rule: the base is never ahead of the file.** Write the file first, then update the base.

**A teammate's change arrives:**
```
1. merged = merge(base, mine, theirs)
2. data = encode_for_disk(merged)
3. loop_guard.expect_write(path, hash_bytes(data))
4. files.write_atomic(path, data)                       # the file changes
5. base_tracker.set(path, new_version, theirs)   # then the base
```
- **Crash between 4 and 5** (the file is new, the base is old): on restart, the file differs from its base, so it looks like *your* edit and gets published. The server merges it, sees the teammate's changes on **both** sides (they're already in main), so it's usually a clean merge with nothing lost. **It mostly fixes itself.**
- **The other order would be dangerous.** Base first, then crash before the file is written: the base says "new version" but the file is still old. The difference looks like you **deleted** your teammate's changes, and publishing it would undo their work.

**You save a file:**
```
1. send the file and its base version to the server
2. the server replies with the new version (and merged content, if others changed it too)
3. if merged: expect_write, then write_atomic the merged file
4. base_tracker.set(path, new_version, content)
```
- **Crash after 1, before 4:** the server has your change, but your base is old. On restart, the file still differs from its base, so it's published again. The server sees the same change on both sides, so it's usually clean and nothing is duplicated. **It mostly fixes itself.**
- **Better: a request id.** Each publish carries a random id. If the server already handled that id, it just replies with the original result, so a retry after a crash is exact. Add this in `sync.py`.

**Why only "mostly":** `merge.py` groups changes that touch or overlap. If your own unsent edit sits right next to the change being repaired, the group differs on both sides and shows a **false conflict**. Nothing is lost (the conflict flow holds your version), but it's an unneeded question. Crashes at exactly that moment are rare, and the request id removes the publish case.

## Startup scan: catching up after a restart
The daemon may have been off while you (or your agent) kept editing, or it crashed. So on start, before watching for new saves:
```
for each file in the project (skipping IGNORE / SECRET / TOO_BIG):
    base = get(path)
    if base is None:            -> a new file: handle it like a save
    elif hash_bytes(normalized file) != base.hash:
                                -> changed while the daemon was off: handle it like a save
for each path in bases with no file on disk:
                                -> deleted while the daemon was off: handle it like a delete
```
Then fetch anything teammates published while you were away. The same scan also repairs state after a crash, and after `bases.json` was damaged and started from empty (every file then looks new, and the server merges them against main).

## What's in it (written)
- `get(path) -> Base | None`: `Base(version, hash)`, or `None` for a never-synced file.
- `set(path, version, data, keep_content=True) -> hash`: computes the hash itself from `data`, so the hash and content can never disagree. `keep_content=False` for binary files: they're never merged, so only the hash is kept.
- `content(path) -> bytes`: from `.relay/bases/<hash>`, or fetched and cached. Checks the hash both ways: a damaged cache is fetched again, and wrong content from the server is refused.
- `remove(path)`, `paths()`.
- `scan(on_disk) -> Scan(new, changed, deleted)`: the startup comparison. The caller reads and hashes the files (skipping ignored ones); this only compares.
- `fetch` (get content by hash from the server) is **passed in**, because `api_client.py` doesn't exist yet, and so tests can count network calls.
- After every save, cached contents no base points to are deleted.

## Decisions
| Question | Decision | Why |
| --- | --- | --- |
| One base per file, or one for the whole folder? | **Per file.** | Files sync one at a time, and review mode (later) pulls changes one file at a time. |
| Where does base content come from? | **Cached in `.relay/bases/<hash>`**, fetched from the server if missing. | The bytes are at hand when the base is set, so caching is free, and merges don't need a network round trip. Stored by hash, so identical files share one copy. |
| Which hash? | **Of the normalized (`\n`) content.** | Matches what the server stores. The loop guard separately uses the exact bytes on disk. |
