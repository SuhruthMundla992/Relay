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

## Decided: Supabase Postgres through `asyncpg`
- **Data:** a direct Postgres connection with `asyncpg` and `DATABASE_URL`. Use Supabase's **session** connection string (or the direct one), not the "transaction pooler" on port 6543: that pooler breaks `asyncpg`'s prepared statements (or set `statement_cache_size=0`).
- **Auth and Storage from Supabase:** not used in the MVP (project codes; blobs in a table). They come with accounts on Days 8–9.
- **Tests:** a separate database in `TEST_DATABASE_URL` (a second free Supabase project, e.g. `relay-test`, or Postgres installed locally). Database tests are **skipped** when it isn't set, so the rest of the suite still runs anywhere. The publish decision itself (`sync.judge`) is tested without any database.

## Decided: tables live in their own `relay` schema
A schema is a folder of tables inside the database. Supabase puts a public web API (reachable with the anon key, which is meant to be public) on top of the `public` schema. Relay never uses that API, because every read and write goes through our server, which checks membership. So the tables go in a `relay` schema, which isn't on Supabase's "exposed schemas" list and can't be reached from the web API at all.
- **Why not `public` plus Row Level Security:** every table would need RLS switched on, and forgetting it on one future table (`sessions`, `claims`, ...) would expose it. With the `relay` schema there's nothing to forget.
- **How:** the migration starts with `CREATE SCHEMA IF NOT EXISTS relay;`. `main.py` creates `Database(url, schema="relay")`, which sets each connection's `search_path`, so SQL keeps saying `projects`, not `relay.projects`.
- **Tests** use the same knob with a throwaway schema per run (e.g. `test_a8f3`), dropped afterwards.
- **Do not** add `relay` to Supabase's exposed schemas (Settings → API).
- **Cost:** in the dashboard's Table Editor, pick `relay` from the schema dropdown.

## Pseudocode
```
pool = None

async def open():   pool = await asyncpg.create_pool(settings.database_url, min_size=1, max_size=10)
async def close():  await pool.close()

transaction():      # usage: async with db.transaction() as tx: await tx.fetchrow(...)
    take a connection from the pool; BEGIN
    on success: COMMIT; on any error: ROLLBACK and re-raise
    give the connection back
```
Every query lives in the feature files as plain SQL with `$1, $2` placeholders (never string formatting: that's how SQL injection happens).

## Talks to
Every feature file. The table definitions live in `migrations/`.
