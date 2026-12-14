# test_sessions.py

**Status:** Written. The database cases run with `pytest --db`.

Covers starting a session and seeing it on the board, two agents for one person, missed heartbeats showing offline and a heartbeat bringing it back, long-silent sessions leaving the board, changing `doing`, ending (and ending twice), a heartbeat after ending (410), nobody touching someone else's session (404 either way), boards never mixing projects, times coming from the database clock, and the whole flow over HTTP including strangers and other projects. `test_api_client.py` also runs the four client methods against the real server.
