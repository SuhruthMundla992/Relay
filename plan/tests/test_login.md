# test_login.py

**Status:** Written Dec 19, 2026. The last case uses the real database (`pytest --db`).

Google and Supabase are never called. A pretend browser follows the sign-in address, and the server's `check_sign_in` maps pretend tokens to people.

Covers:
- the sign-in coming back to this computer with its code, with a wrong address on the same port turned away;
- a cancelled sign-in, which says why;
- a sign-in that never comes back, which stops waiting;
- signed-out commands, which say to run `relay login`;
- the whole story through the real server, from the terminal:
  - Ana signs in and makes a project; her token is never in the folder;
  - Ben asks to join and waits, and is let in;
  - Cara gives up waiting, and her request stays open. Ana sees it with `relay requests` and says no with `relay decline`. Cara asks again and hears the no;
  - Ben signs out, and the server forgets his account token too.
