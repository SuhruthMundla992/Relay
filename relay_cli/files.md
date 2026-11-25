# files.py

**Status:** MVP. Written and tested (`tests/test_files.py`, 14 cases).

## What it is
How the daemon writes a file on your laptop safely: when a teammate's change arrives, or when a merge produces a new version. `merge()` only builds the new text in memory; this is the part that puts it on disk.

## The four problems it solves
| Problem | Fix |
| --- | --- |
| **Half-written files.** A crash mid-write leaves a broken file. | Write a **temporary file** first, then **swap** it into place with `os.replace`. A swap is **atomic** (all-or-nothing): anyone reading the file sees the old version or the new one, never half of each. |
| **Line endings.** Merged text uses `\n`; your file may use Windows `\r\n`. | Check the existing file and convert back to its style. New files get `\n`. Write **raw bytes**, because Python's text mode silently turns `\n` into `\r\n` on Windows. |
| **Locked files.** On Windows, an editor, antivirus or OneDrive can hold a file open for a moment, so the swap fails. | Retry a few times, waiting a little longer each time (0.05s, 0.1s, 0.2s, ...). If it's still locked, give up and leave the old file untouched. |
| **Malicious paths.** A path like `../../Documents/x` would write outside your project. | `project_path()` refuses anything outside the project folder, absolute paths, and the daemon's own `.relay/` folder. |

## Functions
- `project_path(root, rel_path) -> Path`: turns `"src/app.py"` into a real path, or raises `ValueError` if it would escape the project.
- `encode_for_disk(target, text) -> bytes`: the exact bytes to write, in the file's existing line-ending style.
- `write_atomic(root, target, data)`: writes the bytes to `.relay/tmp/`, forces them to disk (`fsync`), keeps the file's permissions, and swaps them into place.

## Why "prepare" and "write" are separate steps
The **loop guard** must know what the daemon is about to write *before* it writes. Otherwise the watcher sees the write, thinks it's your save, and sends it back to the server. So `sync_engine.py` does: get the bytes, tell `loop_guard.py` their hash, then write.

## Why the temp file lives in `.relay/tmp/`
- `.relay/` is on the ignore list, so the watcher never reacts to temp files.
- It's inside the project folder, so it's on the same drive as the target. `os.replace` can't swap across drives.

## Words used
- **Atomic:** happens completely or not at all, with no in-between state anyone can see.
- **fsync:** tells the operating system "actually put these bytes on the disk now," instead of keeping them in memory to write later.

## Talks to
Used by `sync_engine.py`. Uses nothing else from Relay.

## Still to think about
- The user is typing in the same file in their editor at the moment the daemon writes it. Most editors notice the change and reload, or ask. Test this with VS Code and Cursor.
- Deleting a file (a teammate deleted it): needs the same path check, plus a decision on whether to keep a backup in `.relay/`.
