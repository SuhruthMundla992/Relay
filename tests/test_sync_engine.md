# test_sync_engine.py

**Status:** MVP (live mode). Mode tests come later.

## Cases to cover (from relay.md's Verification section)
- Your save gets published with the right base version.
- An incoming change for a file you haven't touched is written as-is.
- An incoming change while you have unpublished edits is merged, and your edits survive.
- Two saves arrive almost at once → applied in order, with nothing lost.
- Offline: saves are queued, then flushed in order on reconnect.
- Later: review mode puts incoming changes in Incoming; manual mode keeps drafts until publish.

## Technique
Use a **fake** server (a stand-in object that behaves like the server's API, without a network) so these stay fast unit tests.
