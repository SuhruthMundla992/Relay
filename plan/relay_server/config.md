# config.py

**Status:** MVP. Written and tested (`tests/test_server_config.py`).

## What it is
Loads the server's settings from **environment variables** (named values set outside the code, so secrets never get written into source files). Locally they come from `.env`. A real environment variable wins over `.env`.

## Settings
| Setting | Variable | Notes |
| --- | --- | --- |
| `database_url` | `DATABASE_URL` | Required. Must be encrypted (`sslmode=require` or stronger) unless the database is on this laptop. |
| `dev_mode` | `RELAY_DEV_MODE` | Off unless set. Turns on joining with project codes (`projects.py`). |
| `fly_app` | `FLY_APP_NAME` | Set by Fly.io itself. Must be a Fly app name (lowercase letters, digits, dashes). Means "hosted on Fly": the public address becomes `https://<name>.fly.dev`, and request limits trust Fly's `Fly-Client-IP` header (see `limits.md`). |
| `public_url` | `RELAY_PUBLIC_URL` | Optional. The address people use, if not `<name>.fly.dev` (say, your own domain). Shown in the install scripts, so it must be a plain https address (no quotes, spaces or `$`). |
| `downloads` | `RELAY_DOWNLOADS` | The folder holding the Relay package laptops install (`downloads.md`). The Dockerfile sets it. Unset or blank: no downloads offered. |

The server won't start with a missing or broken address. Errors and printouts never show it, because it holds the password.

## Later
Supabase keys (with accounts), and limits such as a storage quota and how long claims last, are added with the features that use them.

**The data key (Dec 21, 2026):** `RELAY_DATA_KEY` (required outside dev mode) and `RELAY_OLD_DATA_KEYS` (comma-separated, only while changing the key). See `vault.md`.
