# test_app.py

**Status:** Written and passing.

## What it does
Presses the Relay page's buttons by sending exactly what the page sends, with FastAPI's `TestClient`. Each test gets its own `RELAY_HOME`, so it never touches the real `login.json` or project list.

- **Without a server:** the secret and Host checks, a new computer's empty list, `RELAY_SERVER`, names Windows can't use, relative paths, a server that isn't running (and that no folder is left behind), using a folder that doesn't exist, and refusing the whole home folder.
- **Starting the server:** a stand-in server (a few lines of Python answering `/health`) replaces `relay-server`, so tests never start the real one. They cover starting and stopping it, a server that won't start explaining why in its own words, never starting a server on another computer, opening and closing Relay, and refusing to stop a server Relay didn't start.
- **With the real server (`pytest --db`):** create, stop and start, refusing a second project in the same folder, joining from a "second computer" (a second `RELAY_HOME`), the `name (2)` folder when the name is taken, joining twice, removing (the folder stays), using folders you already have, and a wrong code.
