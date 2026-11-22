# test_merge.py

**Status:** MVP. Write these alongside `relay_core/merge.py`, ideally before it.

## Cases to cover
- Nobody changed anything → result equals base.
- Only I changed it → result is mine.
- Only they changed it → result is theirs.
- We both made the same change → result is that change, no conflict.
- We changed different lines → clean merge containing both changes.
- We changed the same line differently → a conflict, with both versions reported.
- Edits at the very start and the very end of the file.
- Both sides added lines at the same spot.
- Windows `\r\n` vs `\n` line endings.
- An empty file; a file with no newline at the end.
