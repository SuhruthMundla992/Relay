# login.html

**Status:** MVP (Week 2).

## What it is
The sign-in page: a "Continue with Google" button, and an email box for a **magic link** (a one-time sign-in link emailed to you).

## How it works
Sign-in runs in the browser through **supabase-js** (Supabase's JavaScript library). Once signed in, the browser has a token; it's sent to relay-server, which stores it in a **cookie** (a small piece of data the browser keeps and sends with every request to that site), so later page loads know who you are.

## Think about before coding
- It's also used by `relay login`: the CLI opens this page, and after sign-in the page hands the token back to the CLI (see `plan/relay_server/auth.md`).
