# test_notes.py

**Status:** Written. The database cases run with `pytest --db`.

Covers: posting and numbering; titles on one line and bad input refused; each decision mode; a person approving; bumping a settled decision; taking, finishing with a required result, and the result replacing the task in the list; **two agents taking one task at the same instant: one wins**; dropping; questions, answers and questions aimed at one person; ideas becoming decisions only when a teammate agrees (and big ones still waiting); turning down; replacing decisions (and a waiting replacement only once approved); flags (warning, author agrees, author disagrees, a person dismisses, a second person hides it, flagging your own, a person upholds); recall by files, folders and `project:structure`; the history window, a wider window, word search (with `%` and `_` taken literally) and the project setting; pinning; kinds; the 60-line cap; opening notes in full; writing about a claimed file renewing the claim; sessions must be yours and running; projects never mix; only the owner changes settings; the routes over HTTP.

`test_mcp_server.py` runs two real `relay mcp` processes sharing notes: a decision and a task, taking, a question for one person and its answer, finishing with a result, opening in full, and a flag. `test_commands.py` covers `relay settings`.
