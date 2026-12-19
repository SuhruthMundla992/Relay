# admin.py

**Status:** Written Dec 19, 2026. Tested in `tests/test_admin.py`.

## What it is
The data for the operator's dev page: `GET /admin/stats`. The page itself is `relay_cli/app_page/admin.html`. Open it at `/admin` on the relay app page; it fetches the stats through the app with your account token.

## Who can see it
Only the Google accounts in `RELAY_ADMIN_EMAILS` (comma-separated, in the server's `.env`). Everyone else gets **404**, whether signed out, using a made-up key, or signed in as someone else, so the page's existence isn't given away. With the setting empty, nobody can see it.

## What it shows
- **Totals:** accounts, projects, linked laptops, agents active in the last 4 minutes, people waiting to join, open conflicts.
- **The last 24 hours:** syncs, prompts, notes and sign-ins, plus syncs per hour.
- **Storage:** the database's size against the free plan's 500 MB, and the biggest tables.
- **Projects** (up to 50): name, owner, people, laptops, bytes stored, last sync.
- **Recent activity:** sign-ups, projects made, join requests and answers, agent sessions started.
- **The server:** uptime, laptops connected right now, and each route's request count, typical and slow (95th percentile) time, and errors (from `monitor.py`).

## What it never shows
File contents, file paths, prompt text, note text or real ids. It shows counts, names and times only. A test checks this with a secret file.

## Later
- The per-project storage sum reads every stored file's size, which will get slow with lots of data.
- The request numbers are kept in memory and reset when the server restarts. With more than one server copy, each counts its own.
