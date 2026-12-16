# test_claims.py

**Status:** Written. The database cases run with `pytest --db`.

Covers: a free file is granted and shows on the board; a taken one is refused with who has it, their plan and task; all or nothing (and claiming what's free afterwards); claiming your own again renews it with the new plan; two agents of one person still take turns; releasing some or all; ending a session frees everything; an offline session holds nothing until it comes back; 20 idle minutes free a claim, but the claimer syncing a change to the file keeps it in use (someone else's change doesn't); `project:structure` once; **50 sessions claiming one file at the same instant: exactly one wins**; two agents setting up the project at once; projects never mix; nobody can use someone else's session (404); an ended session can't claim (410); claiming counts as a heartbeat; bad paths refused; a claim without a real plan is refused (server, and by the database itself); the routes over HTTP.

`test_mcp_server.py` also runs two real `relay mcp` processes for two people: one is refused with the other's plan, rethinks, and claims what's free; release and quitting free files.
