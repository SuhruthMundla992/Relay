# test_conflicts.py

**Status:** MVP.

## Cases to cover
- A conflicting publish leaves the main version unchanged (first to arrive stays live) and opens one conflict record.
- The second person's file stays exactly as they wrote it, with no markers, and is held: their next save to it isn't published.
- Other files keep syncing while one file is held.
- Two conflicts close together produce one grouped notification.
- Either person can resolve; a third member can't.
- Both people resolve at the same moment: only the first counts.
- After resolving, everyone gets `conflict_resolved` with who chose what; all live-mode folders end up identical.
- Reopen puts the conflict back to open.
- A file containing conflict markers is never published.
- The advice package contains only the region and its surroundings, never the whole file, and is scrubbed.
- Open conflicts appear in the briefing of the people involved.
