# local_app.py

**Status:** Written and tested (`tests/test_app.py`). Started with `relay app`.

## What it is
Relay without the terminal. `relay app` starts a small web server on **this computer only** (127.0.0.1) and opens a page in the browser. The page is in `relay_cli/app_page/index.html`: plain HTML, CSS and JavaScript, no build step.

**Why a local program and not a website:** a web page isn't allowed to make folders wherever it likes or keep running when its tab closes. So the page only shows things and sends button presses, and this program does the work, the same way Dropbox and Google Drive's desktop apps do.

## What the page can do
| Button | What happens here |
| --- | --- |
| New project | Asks the server to make the project, then makes or uses a folder, links it (`link_folder`) and starts syncing |
| Join with a code | Joins, reads the project's name (`info`), makes or uses a folder, links it and starts syncing |
| Make a new folder / Use a folder I already have | New: `location/name` is created (a join picks `name (2)` if the folder already has files). Existing: the chosen folder itself becomes the project folder |
| Browse… | Opens the computer's own folder chooser (tkinter) |
| Start / Stop syncing | Starts or cancels `run_folder()` for that folder. Stopping sends what's pending first |
| Keep mine / Take theirs | Decides a conflict on a paused file, like `relay resolve` |
| Open | Opens the folder in File Explorer |
| Remove from Relay | Stops syncing and forgets the project. The folder and its files stay |

- **Every folder syncs in this one program**, each as its own asyncio task, the way `tests/test_integration.py` runs three folders. When Relay opens, every known project starts syncing.
- **`~/.relay/folders.json`** lists the projects linked from the app (id, name, code, folder). The token still lives only in `login.json`.
- **The page asks for the state every 1.5 seconds** (`GET /api/state`) and redraws only what changed.
- **Server:** the one `login.json` already uses, else `RELAY_SERVER`, else this computer's own server. There's no settings screen yet.

## Starting the server (`LocalServer`)
- **When the server is this computer** (`127.0.0.1:8000`, where `relay-server` always listens) and it isn't answering `/health`, Relay starts it as a background program (`python -m relay_server.main`, no extra window). It does this when Relay opens, and before Create or Join.
- **Only a server Relay started is stopped by Relay:** when you close Relay (folders stop first, so pending changes reach it), or with Stop server on the page. A server started with `relay-server` in a terminal is used as it is and left alone.
- **If it won't start** (say the database is paused, or `.env` is missing), the page shows the server's own last lines. It keeps them in memory, without the page's own `/health` checks.
- A server on another computer (a tunnel address, a hosted server) is never started here: the page says whoever hosts it has to.

## Safety
- It listens on 127.0.0.1, so other computers can't reach it.
- **A secret made fresh each start** is in the link `relay app` opens, after the `#` (so it never appears in a request line). The page sends it with every button press, and requests without it are refused. Without this, any website open in the browser could press the buttons.
- **The Host header must be 127.0.0.1 or localhost** with the right port. This stops "DNS rebinding", where another website points its own name at 127.0.0.1.

## Not built yet
Server settings, sharing the server with other computers from the page (starting the Cloudflare tunnel), a combined version when resolving, and Google sign-in.
