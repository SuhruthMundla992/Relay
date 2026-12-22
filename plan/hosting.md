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
| `.github/workflows/deploy.yml` | Deploys from GitHub when you press Run workflow: makes the app the first time, deploys one machine |

## Steps (you do these; nothing is deployed for you)
flyctl can't run on this computer: Windows Smart App Control blocks it (and it stays on). So flyctl runs on GitHub's computers instead, from `.github/workflows/deploy.yml` (decided Dec 21, 2026).

1. Make a Fly.io account (Free plan). Add a billing alert at $10.
2. In the Fly website, make a token: Account, Access Tokens. Copy it.
3. In GitHub, the repo's Settings, Secrets and variables, Actions:
   - **Secret** `FLY_API_TOKEN`: the token.
   - **Variable** `FLY_APP`: the app's name (lowercase letters, digits, dashes). It becomes `https://<name>.fly.dev`.
4. Actions tab, Deploy, Run workflow (on main). The first run makes the app; its deploy fails because the server has no secrets yet. That's expected.
5. In the Fly website, your app, Secrets, add (each typed by you, never put in a file or in GitHub):
   - `DATABASE_URL` (the `relay_app` login, as in `.env`)
   - `RELAY_DATA_KEY`
   - `SUPABASE_URL` and `SUPABASE_ANON_KEY`
   - `RELAY_ADMIN_EMAILS` (optional)
6. Run Deploy again. It deploys one machine and keeps it at one.
7. Open `https://<name>.fly.dev/health`, then `/get`.
8. Google sign-in from `relay app` keeps working as it is: it comes back to the page on each laptop, not to the server. Once the website has its own sign-in, add its address in Supabase (Authentication, URL configuration).

Never set `RELAY_DEV_MODE` on Fly: the server refuses to start with it while listening beyond this computer.

## Testing
The regular tests run on GitHub. A deeper suite (`deep_tests/`, see its README) runs only by hand: `python -m pytest deep_tests -q`.

## Updating
Run Deploy again on the Actions tab. Laptops get the new package by running the install command again.
