# deep_tests/

A second, much deeper test suite for the hosting work. **GitHub Actions never runs it**: pyproject's `testpaths` is `tests/`, and CI runs plain `pytest`. Run it by hand before a release or after touching hosting, downloads or the install scripts.

```
python -m pytest deep_tests -q
```

Optional: set `DEEP_LAPTOP_PYTHON` to the Python of a Relay install made WITHOUT the server parts (for example one made with `uv tool install relay-...whl`), to check laptops never need them. Without it, those two tests are skipped.

## Files
| File | What it hunts for |
| --- | --- |
| `test_deep_downloads.py` | Path tricks on `/download`, odd download folders, bad public addresses, made-up Host headers |
| `test_deep_limits.py` | Window edges, Retry-After, floods of parallel sign-ins, spoofed proxy headers, memory |
| `test_deep_server_choice.py` | `relay use-server`: order of choices, bad addresses, damaged or hand-edited `server.json` |
| `test_deep_install_scripts.py` | **Runs** both install scripts with pretend `uv`, `curl` and `relay` (nothing is installed) |
| `test_deep_packaging.py` | What's in the package, and that laptop code needs no server parts |
| `test_deep_deploy_files.py` | fly.toml, Dockerfile, .dockerignore (what Docker would be sent) and building from only that |
| `test_deep_real_server.py` | A real uvicorn server on a real socket: raw Host headers, junk, 100 people at once |

## Bugs it found (Dec 21, 2026), all fixed
1. An empty `RELAY_DOWNLOADS` meant "the folder the server started in".
2. `RELAY_PUBLIC_URL` and `FLY_APP_NAME` weren't checked, so a bad one went straight into the install scripts.
3. The Windows script changed the person's PowerShell window (`$ErrorActionPreference` and its variables stayed behind after `iex`).
4. A damaged or hand-edited `server.json` crashed Relay, or made it send tokens over plain http.
5. A made-up Host header was written into the Get Relay page and scripts.
6. The scripts said "installed" (Windows) or stopped silently (Mac and Linux) when `relay use-server` refused to switch.
