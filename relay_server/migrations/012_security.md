# 012_security.sql

**Status:** Written (Dec 18, 2026). **Not run on Supabase yet.** Run it after `011_restores.sql`, as the database's admin (`postgres`).

## Why
Until now the server logged in as `postgres`, Supabase's admin. That login can skip row-level security, make logins, copy the whole database and read every schema, including Supabase's own sign-in tables. A server broken into while logged in as it would hand over everything. Row-level security was also off on all of Relay's tables.

What was already safe (audit, Dec 18): Supabase's public roles (`anon`, `authenticated`, `service_role`) have no access to the `relay` schema, so its web API can't read Relay's data, and connections are encrypted.

## What it adds
1. **`relay_app`**, a login just for the server: it reads and writes rows in Relay's tables (and uses their sequences), nothing else. It can't change tables, make logins, read other schemas, skip row-level security, or copy the database. Created without a password (`NOLOGIN`), so no password is ever in this file.
2. **Default rights:** tables a later migration adds (as the admin) get the same rights for `relay_app`.
3. **Row-level security on every table**, with one rule, `relay_app_all`: `relay_app` sees and changes every row. Every other non-admin login sees no rows, even if it's granted access by mistake later. The server still decides who may see what; this is the safety net.

**A later migration that adds a table** must also turn on row-level security and add the `relay_app_all` rule. `tests/test_security.py` fails if any table is missing either.

Tables are named through `current_schema()`, never `relay.`, so the tests' throwaway schemas get the same rules and a test never touches the real tables (`tests/conftest.py` counts 6 rewritable `relay` mentions).

## Switching the server over (after running it)
1. In Supabase's SQL editor, as the admin, give `relay_app` a password (pick a long random one; it never goes in a file in the repo):
   `ALTER ROLE relay_app LOGIN PASSWORD '...';`
2. Change the server's `DATABASE_URL` to log in as it. On Supabase's pooler the user name is `relay_app.<project ref>`, for example
   `postgresql://relay_app.<ref>:<password>@aws-1-us-east-2.pooler.supabase.com:5432/postgres?sslmode=require`.
3. Keep the admin's address only on your own computer, for running migrations, never on the hosted server.
4. Change the admin (`postgres`) password in Supabase, since the old one sat in `.env` for months of test runs.

**The server checks this:** outside dev mode it won't start if its login has admin powers (`relay_server/main.py`, `AdminLogin`).

## Tests
`RELAY_DB_ROLE=relay_app` makes the server act as `relay_app` after connecting (`SET ROLE`). Every test sets it, so all server tests run with a real server's rights. The tests' database login (local Postgres, or GitHub's) must be allowed to act as `relay_app`, which a superuser is.
