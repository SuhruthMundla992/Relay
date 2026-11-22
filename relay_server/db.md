# db.py

**Status:** MVP.

## What it is
The connection to **Postgres** (the database: tables of rows such as users, projects and claims). Every other server file reads and writes data through here.

## What will go in it
- A **connection pool**: a set of open database connections reused across requests, because opening a fresh connection for every request is slow.
- A helper to run a block of code inside a **transaction** (a group of database steps that happen all together or not at all, with nothing else able to sneak in between). Claims and the ordered change log depend on this.

## Which library
Supabase hosts the Postgres database, and there are two ways to talk to it:
- The `supabase` Python client goes through Supabase's web API. It's easy, but it can't run a multi-step transaction.
- A direct Postgres connection with `asyncpg`, using `DATABASE_URL`. This supports transactions.

**Recommendation:** use the direct connection for data, and the `supabase` client only for auth and file storage.

The **async** in `asyncpg` means code can wait on the database without blocking the whole server, so one slow query doesn't freeze every other user's request. FastAPI is built around async.

## Talks to
Every feature file. The table definitions live in `migrations/`.
