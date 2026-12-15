# test_claims.py

**Status:** MVP.

## Cases to cover
- Claiming a free file → GRANTED.
- Claiming a file another session holds → DENIED, saying who holds it and their intent.
- Re-claiming your own file → renews it rather than failing.
- Release, then someone else claims → GRANTED.
- **TTL expiry** (TTL: time to live, how long a claim lasts): a claim with no heartbeat for 5 minutes frees itself.
- **The race:** 50 sessions claim the same file at the same instant → exactly one wins. This is what proves the transaction works. Run it against real Postgres, because a fake won't reproduce real **concurrency** (many things happening at the same time).
- Later: overlap rules for symbols and folders (claiming `auth.py` blocks `auth.py::login`, and the other way round).
