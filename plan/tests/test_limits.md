# test_limits.py

**Status:** Written Dec 21, 2026. Needs no database.

Covers waiting after too many calls from one address (others aren't held up), memory staying small, trusting `Fly-Client-IP` only on Fly, and `POST /sign-in` answering 429 after 20 tries a minute.
