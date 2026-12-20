# test_people.py

**Status:** Written Dec 20, 2026. Uses the real database (`pytest --db`), with a real server: Google sign-in on, dev mode off, acting as `relay_app`.

Covers:
- **Who sees what:** everyone sees who's in it; only the owner sees emails and everyone's laptops;
- **Owner-only:** only the owner removes people or deletes the project, and the owner can't remove herself or leave;
- **Removing someone:**
  - their live connection closes at once (4401), their key gets 401, and their agent's session ends;
  - they're gone from the lists;
  - their old accepted request doesn't bring them back. Asking again waits, and let back in they're the same member;
- **Laptops:**
  - a second laptop joins at once;
  - the live connection records the computer's name and when it connected;
  - revoking one cuts it off and leaves the other working;
- **Leaving;**
- **Deleting:** needs the code, cuts everyone off, and empties the owner's project list.

The terminal commands and the app page's routes are tested in `test_login.py`.
