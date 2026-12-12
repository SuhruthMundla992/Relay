# test_api_client.py

**Status:** MVP. Written. The real-server cases run with `pytest --db`.

Covers what each failure becomes, the token on every request, never following a redirect, refusing an unencrypted server, every request against the real server, refusals from it, a stopped server, and two laptops' sync engines syncing through the real server (new file, merge, conflict and decision).
