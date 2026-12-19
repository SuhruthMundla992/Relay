# test_security.py

**Status:** Written. Most cases use the real database (`pytest --db`).

Covers migration 012 and the server's own guards:
- every table has row-level security, with only the `relay_app_all` rule;
- `relay_app` can read and write rows but can't create or change tables, or create logins;
- a login granted access by mistake still sees no rows;
- the server refuses an admin login outside dev mode;
- dev mode only runs on this computer (`RELAY_HOST` 127.0.0.1, localhost or ::1);
- the outsider test.

**The outsider test.** It calls every project route with another project's laptop key, with a made-up key and with no key. It expects 403, 401 and 401. It also tries the live connection. It finds the routes on its own, so new routes are covered too. Any route without `{project_id}` must be listed by hand in `NOT_ABOUT_ONE_PROJECT`, so someone decides who may use it. Breaking the member check on purpose makes it fail at once.
