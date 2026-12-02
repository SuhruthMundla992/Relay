# test_auth.py

**Status:** MVP. Written. Uses a fake database, so the real SQL lookup isn't tested here.

## Cases covered
- Tokens are long and random, and only their hash reaches the database.
- A good token gets in. A missing, unknown or badly written one gets 401, and so does the stored hash.
- The wrong project gets 403. A database outage gets 503.
- Every route in `sync.py` checks the project.
