# test_scrub.py

**Status:** MVP.

## Cases to cover
- A value from `.env` in a prompt → replaced.
- A short `.env` value (like `1` or `true`) → **not** replaced everywhere.
- API key formats (`sk-...`, `ghp_...`, `AKIA...`) → replaced.
- A private key block → replaced in full.
- `postgres://user:password@host/db` → the password is removed.
- An ordinary prompt with no secrets → unchanged.
- The result reports how many secrets were removed.
