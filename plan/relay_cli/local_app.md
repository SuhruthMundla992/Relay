# local_app.py

**Status:** Written and tested (`tests/test_app.py`). Started with `relay app`.

## What it is
Relay without the terminal. `relay app` starts a small web server on **this computer only** (127.0.0.1) and opens a page in the browser. The page is in `relay_cli/app_page/index.html`: plain HTML, CSS and JavaScript, no build step.

**Why a local program and not a website:** a web page isn't allowed to make folders wherever it likes or keep running when its tab closes. So the page only shows things and sends button presses, and this program does the work, the same way Dropbox and Google Drive's desktop apps do.

## The welcome screen (Dec 21, 2026)
**Relay always opens on "Welcome to Relay", and only someone signed in gets past it** (the user's choice). `whichScreen()` in the page decides.

| Situation | The button |
| --- | --- |
| Signed out | **Sign in to get started** (Google), then the projects |
| Already signed in | **Continue as Alex**: one click, not Google again. "Use another account" is under it |
| A server without Google sign-in (testing) | **Open Relay**: there's nobody to sign in |
| The server can't be reached, signed out | Off, with the reason and its details one click away |

Being let in lasts for that browser tab: reloading it or coming back from Google doesn't ask again, and signing out does. A desktop pop-up (a conflict, someone asking to join) opens its project directly if the person is signed in. Before the first answer the page says "Opening Relay…", so no screen flashes.

## Where a project goes (changed Dec 21, 2026)
- **Each project is its own folder in the home folder** (`C:\Users\you\hello`), or wherever the person picks. It used to suggest a "Relay" folder to keep them in; the user found that confusing.
- **"Make a new folder" always means a new, empty one.** If the name is taken by a folder with files, Relay makes `hello (2)`. Before, making a project called "Documents" would have shared everything in Documents.
- The same project name in the same place twice is refused, so a double click doesn't make two.
- "Use a folder I already have" starts with an empty box, and refuses the home folder and anything it sits in.

## What the page can do
| Button | What happens here |
| --- | --- |
| New project | Asks the server to make the project, then makes or uses a folder, links it (`link_folder`) and starts syncing |
| Join with a code | Joins (signed in: asks the owner first), reads the project's name (`info`), makes or uses a folder, links it and starts syncing |
| Make a new folder / Use a folder I already have | New: `location/name` is created (a join picks `name (2)` if the folder already has files). Existing: the chosen folder itself becomes the project folder |
| Browse… | Opens the computer's own folder chooser (tkinter) |
| Start / Stop syncing | Starts or cancels `run_folder()` for that folder. Stopping sends what's pending first |
| Keep mine / Take theirs | Decides a conflict on a paused file, like `relay resolve` |
| Open | Opens the folder in File Explorer |
| Remove from Relay | Stops syncing and forgets the project. The folder and its files stay |
| Working now (in the project panel) | Shows the agents in the project: who, which agent, what it's doing, how long, and the files it holds with their task's plan (once per task). An agent not heard from lately is greyed. `GET /api/projects/{id}/team` asks the server's board with the project's key, only while the panel is open (every 5 s), so the page's 1.5 s refresh never reaches the server |
| Connect my coding agent (New project and Join forms) | Ticked by default with Claude Code; the last choice is remembered. After the folder is linked, `connect.py` writes each chosen agent's MCP settings file. One that fails doesn't stop the project or the others; the "ready" box lists the results. When joining waits for the owner, the choice is kept in joins.json and applied once let in |
| Coding agents (in the project panel) | Each agent, with ✓ Connected or a Connect button (`POST /api/projects/{id}/connect`) |
| Board (in the project panel) | The project's notes, the same short list agents get from `recall`, grouped: Needs you (questions for you, decisions waiting for a person's OK, flagged notes), Open work, Decisions, Facts (confirmed or not), Recently. Click a note to open it in full (text, answer, source, flags, links). `GET /api/projects/{id}/notes` and `/notes/{number}`, asked with the Working now refresh. Read-only for now: acting on notes needs an agent session on the server |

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

## Google sign-in
When the server has Google sign-in on (`GET /sign-in` says so), New project and Join need you signed in. Without it (a `dev_mode` server), plain codes work as before.

| Step | What happens |
| --- | --- |
| Sign in with Google | `POST /api/sign-in` makes a one-time `state` and a PKCE pair, and returns Supabase's `/auth/v1/authorize?provider=google` address. The page goes there |
| Google, then Supabase | Supabase sends the browser back to `http://127.0.0.1:{port}/sign-in/done/{state}?code=...` |
| Back here | Only a `state` this app made, used once, within 10 minutes. The code and the PKCE verifier become Supabase's access token, the server swaps that for an **account token**, and it's saved in `~/.relay/account.json` |
| Sign out | Tells the server to forget the token, and deletes `account.json`. Projects keep syncing (they use device tokens) |

- **Joining only asks.** The request is kept in `~/.relay/joins.json` with where the folder goes. Every 4 seconds the app checks: when the owner accepts, the folder is made, linked and syncing, with a pop-up "You're in demo". A decline shows too.
- **Owners** get a pop-up "Ben wants to join demo", and a card on the page with Let them in / Decline.
- PKCE (a random secret whose hash goes to Supabase first) means a code that comes back is useless to anyone who didn't start the sign-in.

**Setting it up (once):** the server's `.env` needs `SUPABASE_URL` and `SUPABASE_ANON_KEY`; run `002_accounts.sql`; and in Supabase → Authentication → URL Configuration, add `http://127.0.0.1:*/**` to the Redirect URLs (the app's port changes each start). Google must be on under Authentication → Providers.

## Pop-ups
- **On the screen** (`popup.py`): a conflict ("Conflict in app.py"), someone asking to join, your request answered. Clicking opens the page on that project.
- **On the page:** cards in the bottom right for each conflict waiting on you (Keep mine / Take theirs / Details) and each person asking to join. × hides a card until the page reloads.
- The page keeps its secret in `localStorage` for this address, so the browser coming back from Google, or a click on a pop-up, opens a working page.

## Not built yet
Server settings, sharing the server with other computers from the page (starting the Cloudflare tunnel), a combined version when resolving, `relay login` for the terminal commands.

## The ⋮ menu in a project's panel (Dec 18, 2026)
The panel's top right has a ⋮ menu (an orange dot on it when a restore waits for your OK):

| Item | What's in it | Who sees it |
| --- | --- | --- |
| **Settings** | Syncing on or off; whether your prompts are shared; coding agents, each with Connect or Disconnect; the folder; Remove from Relay | Everyone |
| **Version control** | Restores (approve, decline with a reason, cancel; the owner can approve for everyone who's away); file history: a dropdown of every file, its versions (View), and **Restore…** on an older version: **Restore for everyone** (preview, a "Why", then ask the team, or "Restore now" when it only undoes your own work) or **Open as a copy** (a folder next to the project that never syncs) | Everyone |
| **Owner settings** | Who settles decisions, days of history agents see, who approves restores; members and the join code | The owner; everyone in a project with no owner (made without Google sign-in) |

Undoing a whole prompt, task or the project is in the terminal (`relay restore prompt|task|project`) and the agents' `restore` tool, not on this page.

A restore waiting for your OK also shows as a card at the bottom right and a pop-up on the screen, once each (`check_restores`, every few seconds with the account check). The card hides while you're in that project's Version control.

The panel redraws every 1.5 s only when something changed, and never while you're typing in a box inside it (it used to take the cursor away mid-word). What you type is kept in the page's state.

Routes: `GET/POST /api/projects/{id}/settings`, `POST .../prompts`, `GET .../files`, `GET .../history?path=`, `GET .../old?path=&version=`, `POST .../copy`, `GET/POST .../restores`, `POST .../restores/{n}/answer`, `POST .../restores/{n}/cancel`, `POST .../disconnect`. The server's settings now say who owns the project and whether you may change them (`owner`, `you_can_change`); a restore says whether it waits for your answer (`for_you`).

**Switching accounts and signing out (Dec 21, 2026):** "Use another account" now has Google ask which account (`prompt=select_account`); before, Google could go straight back in with the same one. Both buttons show what's happening as soon as they're pressed ("Opening Google…", "Signing out…"). Signing out never touches projects: each has its own key and keeps syncing.
