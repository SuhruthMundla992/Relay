# limits.py

**Status:** Written Dec 21, 2026.

## What it is
Caps how often one address may call a route. Used on `POST /sign-in` (20 a minute per address), because each sign-in makes the server ask Supabase. Joining has its own per-account count (`projects.CodeGuard`).

## How it knows who's calling
On Fly.io every request comes through Fly's proxy, so the connection's address is always Fly's. Fly names the real visitor in the `Fly-Client-IP` header, so that's used, but only when `FLY_APP_NAME` is set. Anywhere else the header could be made up.

## Limits of the limit
Counts live in memory, so they only work with **one machine** (fly.toml and `fly deploy --ha=false`). At most 10,000 addresses are remembered; past that the counts start over.
