# daemon.py

**Status:** MVP. Written and tested (`tests/test_integration.py`).

## What it is
Runs Relay for one folder: the watcher, the sync engine and live updates, together. `relay up` calls `run_folder`.

## What it does
- Reads which project the folder belongs to (`.relay/settings.json`) and this laptop's token (`login.json`).
- Refuses to start if Relay is already running for the folder.
- Connects the pieces: the watcher reports saves to the engine, and live updates go to the engine.
- On Ctrl+C: stops watching, sends what's pending (up to 15 seconds), then stops cleanly.
- Stops with a reason if the server says the token is unknown or the laptop isn't a member.
