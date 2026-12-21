# test_claims.py

**Status:** Written. The database cases run with `pytest --db`.

Covers: a free file is granted and shows on the board; a taken one is refused with who has it, their plan and task; all or nothing (and claiming what's free afterwards); claiming your own again renews it, for the new task; two agents of one person still take turns; releasing some or all; ending a session frees everything; an offline session holds nothing until it comes back; 20 idle minutes free a claim, but the claimer syncing a change to the file keeps it in use (someone else's change doesn't); `project:structure` once; **50 sessions claiming one file at the same instant: exactly one wins**; two agents setting up the project at once; projects never mix; nobody can use someone else's session (404); an ended session can't claim (410); claiming counts as a heartbeat; bad paths refused; the routes over HTTP.

Claims and tasks: a claim's plan is its task's title and text, on one line, with a limit; claiming your own open task takes it; a task without a plan is refused until it's updated; the task must be yours (not a missing note, a question, a teammate's open task, a task taken by someone else, or a finished one); a teammate's task can be claimed for once taken; claiming links the task to its files; updating the plan shows on the board and to anyone refused, keeps the old plan, and renews the claim; only the task's holder can update it, with a real plan; finishing or dropping a task releases only its own files; the database refuses a new claim without a task.

`test_mcp_server.py` also runs two real `relay mcp` processes for two people: each posts a task and claims for it; one is refused with the other's plan, rethinks, and claims what's free; an updated plan shows on the board; release, quitting and finishing the task free files.

**Dec 21:** a claim names files a teammate just changed (also inside a claimed folder), but not your own changes, a refused claim, or a change over 15 minutes old.

**Dec 21:** a claim with a plan posts its task in the same step; refused, the plan stays and asking again uses the same task; a task with a new plan; a claim with neither, a too short plan or a teammate's task is refused and posts nothing.
