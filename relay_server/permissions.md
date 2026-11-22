# permissions.py

**Status:** MVP (Owner and Editor). Viewer role later.

## What it is
Answers "is this user allowed to do this to this project?"

## Roles
- **Owner:** everything, including deleting and transferring the project.
- **Editor:** read, write, publish, and invite others (if the owner allows it).
- **Viewer** (later): read and download only. Their agents can read but not publish.

## What will go in it
- `get_role(user, project) -> Role | None`, from `projects.owner_id` and the `shares` table.
- `require(user, project, action)`: raises an error if the role doesn't allow the action. The server replies **403 Forbidden** (the standard HTTP response meaning "you're signed in, but not allowed to do this").
- One table mapping each action (read, publish, share, delete, ...) to the roles allowed to do it.

## Rule
Check on **every** request, including when a WebSocket connects. Never rely on the website or the daemon hiding a button: anyone can send requests to the server directly.
