# test_permissions.py

**Status:** MVP (Week 2).

## Cases to cover
- The owner can do everything.
- An editor can read, publish and invite, but can't delete the project.
- A stranger (no share) gets **403 Forbidden** on everything, including opening the WebSocket.
- A pending invite gives no access until it's accepted.
- A removed person loses access immediately.
- Later: a viewer can download but can't publish.
