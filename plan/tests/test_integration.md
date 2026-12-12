# test_integration.py

**Status:** MVP. Written and passing: three folders, three running copies of Relay, one real server.

## What it does
Starts one server and three daemons in three temporary folders, then runs scripted edits: different files, the same file on different lines, and near-simultaneous saves. After everything settles, it checks that all three folders are **byte-identical** (every file exactly the same, down to each byte).

## Later
Once the sync modes exist: one daemon per mode (live, review, manual). After everyone pulls and publishes, all three folders must still match.

## Think about before coding
- "After everything settles" is hard to detect. Wait until every daemon reports the same project version and has nothing queued, rather than sleeping a fixed number of seconds. Fixed sleeps make **flaky tests** (tests that pass or fail at random depending on timing).
