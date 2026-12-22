# Hosting

**Status:** Setup written Dec 21, 2026. Not deployed yet.

## The choice (decided Dec 21, 2026)
- **Fly.io, Free plan.** It includes $5 of usage a month; one machine costs at most about $3.69. When the $5 runs out it moves to the paid plan, so it's not a hard cap: set a billing alert.
- **One machine** (shared CPU, 512 MB), in Chicago (`ord`), close to the Supabase database in Ohio. It sleeps when nobody is connected.
- **One machine only.** Live updates and request limits live in its memory. It also means an attack can't add machines to the bill.
- **Supabase stays** the database. No Fly database.
- **The server also serves the website** and the Get Relay downloads (`relay_server/downloads.py`).

## Files
| File | What it does |
| --- | --- |
| `Dockerfile` | Builds the Relay package (for laptops) and the server. Fly builds it on its own computers, so no Docker is needed here |
| `.dockerignore` | Only the code goes in: never `.env`, tests or local files |
| `fly.toml` | Fly's settings: region, machine size, sleeping, the `/health` check |
| `.gitattributes` | Keeps `install.sh` with Unix line ends |

## Steps (you do these; nothing is deployed for you)
1. Make a Fly.io account (Free plan). Add a billing alert at $10.
2. Install flyctl: `iwr https://fly.io/install.ps1 -useb | iex`, then `fly auth login`.
3. In the repo folder: `fly launch --no-deploy --copy-config`. Pick a name (it becomes `https://<name>.fly.dev`); say no to any database it offers.
4. Set the secrets (each is typed by you, never put in a file):
   - `fly secrets set DATABASE_URL=...` (the `relay_app` login, as in `.env`)
   - `fly secrets set RELAY_DATA_KEY=...`
   - `fly secrets set SUPABASE_URL=... SUPABASE_ANON_KEY=...`
   - `fly secrets set RELAY_ADMIN_EMAILS=...` (optional)
5. Deploy: `fly deploy --ha=false`. Check `fly scale count 1` shows one machine.
6. Open `https://<name>.fly.dev/health`, then `/get`.
7. Google sign-in from `relay app` keeps working as it is: it comes back to the page on each laptop, not to the server. Once the website has its own sign-in, add its address in Supabase (Authentication, URL configuration).

Never set `RELAY_DEV_MODE` on Fly: the server refuses to start with it while listening beyond this computer.

## Testing
The regular tests run on GitHub. A deeper suite (`deep_tests/`, see its README) runs only by hand: `python -m pytest deep_tests -q`.

## Updating
`fly deploy --ha=false` again. Laptops get the new package by running the install command again.
