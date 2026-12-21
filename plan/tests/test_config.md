# test_config.py

**Status:** MVP. Written; 1 case runs on macOS/Linux only.

## Cases covered
- **load / save:** a missing file gives the default (a fresh copy); save then load; the file is indented JSON with sorted keys; saving overwrites (state, not history).
- **Damage:** broken JSON or non-UTF-8 bytes give the default, a warning, and a kept `.broken-<time>` copy.
- **Safety:** odd names (`../x.json`, `a/b.json`, `.hidden`, empty) are refused; no temp files are left in `.relay/tmp/`.
- **Login:** no token before joining; one token per project; joining again replaces it; a different server or an unencrypted address is refused (this laptop may use HTTP); the file is private (macOS/Linux).
- **One daemon per folder:** none running; a claim records pid, port and a 32-character token; a second claim is refused; a leftover from a crashed process doesn't block a new daemon; release removes the claim (twice is fine); a damaged `daemon.json` counts as not running.
- **Another server (Dec 20):** `check_same_server` refuses it before anything is saved.
