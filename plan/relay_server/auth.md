# auth.py

**Status:** MVP. Written and tested (`tests/test_auth.py`, `tests/test_database.py`).

## What it is
Answers "who is making this request?" on every request.

## For the MVP: one token per member per laptop
- Creating or joining a project makes a token: 32 random bytes. The laptop gets the token; the database keeps only its SHA-256 hash.
- Every request sends `Authorization: Bearer <token>`.
- `current_member`: who sent this? `project_member`: are they in the project in the URL? **Every project route uses `project_member`**, so the check is in one place.
- The WebSocket will use `member_for_token` once, when it connects.

| Problem | Answer |
| --- | --- |
| No token, or an unknown one | 401 |
| Real token, wrong project | 403 |
| Database is down | 503, so an outage never looks like a bad token |

## Keeping the token safe
- **While it travels:** TLS (HTTPS) encrypts it. Cloudflare Tunnel provides HTTPS; `auth.py` doesn't do it. The daemon refuses unencrypted addresses (`relay_cli/config.py`).
- **In the database:** only the hash is stored.
- **Run the server on `127.0.0.1` only**, so the outside world can reach it only through the tunnel.

## Limits for now
- Anyone with the join code can join, under any name.
- Joining again makes a second member.
- Guesses at join codes aren't limited yet.

## Later: accounts (Supabase Auth, email login)
### How it works
1. A person signs in through **Supabase Auth** (a hosted sign-in service) with Google or a **magic link** (a one-time sign-in link emailed to you, so there's no password).
2. Supabase gives their browser, or the daemon after `relay login`, a **token**: a signed string, specifically a **JWT** (JSON Web Token: a small bundle of facts like "user id 42, expires at 5pm", plus a signature proving Supabase issued it and nobody edited it).
3. Every request to relay-server carries the token in the `Authorization` **header** (extra information attached to an HTTP request) or in a **cookie** (a small piece of data the browser stores and sends automatically with every request to that site).
4. auth.py checks the signature and the expiry time, then returns the user.

### What will go in it
- `get_current_user()`: a FastAPI **dependency** (a function FastAPI runs automatically before your route, handing its result to the route). Any route that needs a signed-in user just asks for it.
- Creating the `users` row the first time someone signs in, and attaching any pending invites sent to their email.
- Device tokens for the daemon, so one `relay login` keeps working across restarts.

### Rule
Never build your own password login. Supabase handles it.

### Think about before coding
- How does `relay login` in a terminal get a token? A common approach: the CLI opens your browser to sign in, and the website hands the token back to a **localhost** address (your own computer) that the CLI is briefly listening on.
