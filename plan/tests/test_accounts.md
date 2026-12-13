# test_accounts.py

Tests for `relay_server/accounts.py`. Supabase is never called: each test swaps in its own `check_sign_in`, with fresh people (the database is shared by the run).

- Without a database: sign-in is off until both Supabase settings are there; Supabase must be https; only Google accounts with an email count; Supabase's answers (good, unknown, broken) are read correctly.
- With `--db`: sign in, `/me`, sign out; a code only asks and only the owner decides; nobody else can see or answer a request; a second laptop is the same member; account and device tokens don't mix; a decline stands and you can ask again; wrong codes and projects without an owner; too many wrong codes stop only that account.
