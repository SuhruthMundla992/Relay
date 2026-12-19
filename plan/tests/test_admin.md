# test_admin.py

**Status:** Written Dec 19, 2026. Most cases use the real database (`pytest --db`).

Covers:
- the operator list (plain lower-case emails, nobody by default);
- the monitor's counts, typical and slow times, and errors;
- only the operator getting the stats: signed out, a made-up key and another account all get 404, and with nobody listed even the operator gets 404;
- the dev page never showing a secret file's contents or path, while still counting its project, people, laptop, stored bytes and sync;
- routes counted by their pattern, not real ids;
- the relay app serving the page, but refusing the data without its secret or a sign-in.
