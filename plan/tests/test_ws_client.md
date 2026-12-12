# test_ws_client.py

**Status:** MVP. Written. Most cases use a tiny stand-in hub; one uses the real server (`pytest --db`).

Covers the live address, refusing an unencrypted server, catching up on every connect, handing over changes and decisions, telling the person about a new conflict, ignoring unknown messages, reconnecting, the waits between tries, stopping on refusals, never following a redirect, and a change reaching another laptop live through the real server.
