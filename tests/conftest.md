# conftest.py

**Status:** MVP.

## What it is
Shared setup for all tests. pytest loads this file automatically.

It holds **fixtures**: reusable setup pieces that pytest hands to any test that asks for them by name. For example, a test written as `def test_x(tmp_project):` automatically receives a fresh temporary project folder.

## Fixtures to add as needed
- `tmp_project`: an empty temporary folder that's deleted after the test.
- `server`: a relay-server running in the test, with a test database (or an in-memory fake).
- `three_daemons`: three daemons in three folders, connected to `server`. Used by the integration test.
