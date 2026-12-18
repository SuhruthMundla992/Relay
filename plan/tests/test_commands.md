# test_commands.py

**Status:** MVP. Written. The real-server cases run with `pytest --db`.

Runs the commands the way a person types them: help, an unlinked folder, an unencrypted or stopped server, create, join, status, a wrong code, and resolving a paused file (including that the first decision stands). `relay connect` shows each file's change and asks first (no changes on "n"), connects several agents at once, says when there's nothing to change, and refuses unknown agents. `relay prompts` takes only on or off, and for real shows, turns off and turns on sharing.
