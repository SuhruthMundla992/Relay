# conftest.py

**Status:** MVP.

## What it is
Shared setup for all tests. pytest loads this file automatically.

It holds **fixtures**: reusable setup pieces that pytest hands to any test that asks for them by name. For example, a test written as `def test_x(tmp_project):` automatically receives a fresh temporary project folder.

## Fixtures to add as needed
- `tmp_project`: an empty temporary folder that's deleted after the test.
- `server`: a relay-server running in the test, with a test database (or an in-memory fake).
- `three_daemons`: three daemons in three folders, connected to `server`. Used by the integration test.

## Written: database tests
- Run them with `pytest --db`. A plain `pytest` skips them and never touches the database.
- Each run makes a temporary schema (`test_` plus 12 random characters) and deletes it at the end. It never uses the `relay` schema.
- A run that is force-stopped may leave its schema behind. It's safe to delete.
- Uses `TEST_DATABASE_URL` if set, otherwise `DATABASE_URL`. Move to a separate test project before a team relies on Relay.

**Dec 21:** tests run with a fixed test data key, so stored files and prompts are sealed like on a real server.
