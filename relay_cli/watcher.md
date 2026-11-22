# watcher.py

**Status:** MVP.

## What it is
Notices every time a file in the project folder is created, changed, deleted or moved, and reports it to sync_engine.py.

## Why
Some agents will never call Relay's tools; they just write files. The watcher catches those saves anyway, so every change syncs no matter who made it.

## Library
**watchdog**: asks the operating system to tell the program when files change, instead of re-checking every file constantly.

## What will go in it
- Watch the project folder and all its subfolders.
- Skip ignored paths (`relay_core/ignore.py`).
- **Debounce:** editors and agents often fire several events for one save (write a temp file, rename it, touch it again). Wait ~100–300 ms for things to settle, then report one change per file.
- Pass each change to loop_guard.py, then to sync_engine.py.

## Think about before coding
- watchdog calls your code from its own **thread** (a separate line of execution running at the same time), but the rest of the daemon is async. How do you pass events between them safely? (Look up `loop.call_soon_threadsafe`.)
- This folder is inside OneDrive, which syncs files too and can fire extra events. Test with project folders outside OneDrive as well.
