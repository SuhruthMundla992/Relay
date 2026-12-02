# test_database.py

**Status:** MVP. Written; 36 cases. Run with `pytest --db`.

Covers, on real Postgres: connections and rollback, blobs, token lookup, publishing, retries, conflicts, the row lock, catching up, the tables' own rules, and the HTTP routes.
