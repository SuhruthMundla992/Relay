# downloads.py

**Status:** Written Dec 21, 2026.

## What it is
How people get Relay without cloning the repo. The hosted server offers:

| Address | What it sends |
| --- | --- |
| `/` | Goes to `/get` for now. The website will have its own front page |
| `/get` | The Get Relay page: one command for Windows, one for Mac and Linux, then "run `relay app`" |
| `/install.ps1` | The Windows install script |
| `/install.sh` | The Mac and Linux install script (always sent with Unix line ends) |
| `/download/<package>.whl` | The Relay package. Only that one file: any other name is refused |

None of these need signing in: people use them before they have Relay.

## What the install script does
1. Installs **uv** if it's missing. uv brings its own Python, so nobody needs Python first.
2. `uv tool install` the package from this server.
3. `relay use-server <this server>`, so Relay talks to it from then on.

The scripts and page live in `relay_server/install/` with `__SERVER__` and `__PACKAGE__` blanks, filled in on each request. The server's address is `public_url` (see `config.md`, which checks it's a plain https address), else the request's own address, but only if its Host header is a plain host name (otherwise 400). The page's blanks are HTML-escaped.

The Windows script runs inside `& { }`, so `irm ... | iex` leaves the person's PowerShell settings as they were. Both scripts say so plainly if `relay use-server` refused to switch (this computer's projects are on another server).

## Where the package comes from
The Dockerfile builds it from the same code as the server and puts it in `RELAY_DOWNLOADS`. So laptops always get the version the server runs.

## Later
- A real installer (.exe) needs a code-signing certificate (Windows blocks unsigned apps).
- The package installs a `relay-server` command too; it only works with the server's extra parts. Harmless.
