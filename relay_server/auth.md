# auth.py

**Status:** MVP (Week 2, Days 8–9). In Week 1, `dev_mode` skips it.

## What it is
Answers "who is making this request?" on every request.

## How it works
1. A person signs in through **Supabase Auth** (a hosted sign-in service) with Google or a **magic link** (a one-time sign-in link emailed to you, so there's no password).
2. Supabase gives their browser, or the daemon after `relay login`, a **token**: a signed string, specifically a **JWT** (JSON Web Token: a small bundle of facts like "user id 42, expires at 5pm", plus a signature proving Supabase issued it and nobody edited it).
3. Every request to relay-server carries the token in the `Authorization` **header** (extra information attached to an HTTP request) or in a **cookie** (a small piece of data the browser stores and sends automatically with every request to that site).
4. auth.py checks the signature and the expiry time, then returns the user.

## What will go in it
- `get_current_user()`: a FastAPI **dependency** (a function FastAPI runs automatically before your route, handing its result to the route). Any route that needs a signed-in user just asks for it.
- Creating the `users` row the first time someone signs in, and attaching any pending invites sent to their email.
- Device tokens for the daemon, so one `relay login` keeps working across restarts.

## Rule
Never build your own password login. Supabase handles it.

## Think about before coding
- How does `relay login` in a terminal get a token? A common approach: the CLI opens your browser to sign in, and the website hands the token back to a **localhost** address (your own computer) that the CLI is briefly listening on.
