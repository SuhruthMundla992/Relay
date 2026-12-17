# test_scrub.py

**Status:** Written (Dec 17, 2026): 30 cases, all with made-up keys in the real formats.

## Cases to cover
- A value from `.env` in a prompt → replaced.
- A short `.env` value (like `1` or `true`) → **not** replaced everywhere.
- API key formats (`sk-...`, `ghp_...`, `AKIA...`) → replaced.
- A private key block → replaced in full.
- `postgres://user:password@host/db` → the password is removed.
- An ordinary prompt with no secrets → unchanged.
- The result reports how many secrets were removed.
- A value inside another `.env` value is removed once.
- Values after secret words (`password=`, `API_KEY:`, "my password is").
- Long random strings (a webhook secret, a bare token).
- Kept: file paths, URLs, commit hashes, UUIDs, snake_case and kebab-case names, camelCase names with a digit, dates.
- An already removed secret isn't counted twice; several secrets are all counted.
