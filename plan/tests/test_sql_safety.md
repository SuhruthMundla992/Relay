# test_sql_safety.py

**Status:** Written. No database needed.

Guards against SQL injection by reading the server's code. Every value must go to the database in a numbered slot (`$1`, `$2`, ...). SQL may only be built from fixed text: module constants that are plain literals (like `TIDIED`), and `active(...)` called with slot names only. The test fails on:
- an f-string that puts anything else into SQL;
- SQL built with `%`, `.format()` or `+` with a value.

Two self-checks make sure it catches each bad pattern and allows the fixed pieces. A count makes sure it can't pass by finding nothing.

Not covered: SQL built up over several lines with `+=`. Don't write SQL that way.
