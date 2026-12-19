# account.py

**Status:** Written Dec 19, 2026. Tested in `tests/test_login.py`; the page's sign-in is tested in `tests/test_app.py`.

## What it is
Google sign-in, shared by `relay login` and the relay app page (`local_app.py`, which used to have its own copy). It also holds who is signed in on this computer, in `~/.relay/account.json`: the server, the account's token, the email and the name. The token is never stored in a project folder.

## How `relay login` works
1. Asks the Relay server how it signs people in (`GET /sign-in`). A server without Google sign-in has nothing to sign in to.
2. Starts a tiny one-time web server on `127.0.0.1`, on a free port. Only one address answers: `/sign-in/done/<random state>`.
3. Opens Supabase's Google sign-in in the browser, with a PKCE challenge and that address as `redirect_to`. It also prints the address, in case the browser doesn't open. Supabase's **Redirect URLs** must allow `http://127.0.0.1:*/**`.
4. Google sends the browser back with a one-time code. The page says "you can close this tab", and the little server stops.
5. Swaps the code, plus the PKCE verifier that never left this computer, for Supabase's access token. Then it swaps that for the Relay server's own account token (`POST /sign-in`) and saves it.

## Why it's safe
- A code is useless without the verifier.
- The return address has a random state that's used only once.
- The little server only listens on this computer, turns away every other address, and stops after one sign-in or 10 minutes.
