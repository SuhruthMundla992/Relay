# test_vault.py

**Status:** Written. The database cases run with `pytest --db`.

Covers: sealed data opens only with its key, in its place and unchanged; no key keeps data as it is but never guesses at sealed data; a bad key is refused without being shown; `make-key` adds one key and never replaces it. With a database: **every value in every table is read and searched, and no file or prompt text is found** (after a merge, a conflict and a prompt); what's sealed reads back, and a retry gets the same answer; old unsealed data and data under an old key are re-sealed as the server starts, in batches; the server won't start with a missing or wrong key; a value moved to another row won't open.

All the other tests run sealed too (`conftest.py` sets a test key), like a real server.
