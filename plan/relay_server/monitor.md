# monitor.py

**Status:** Written Dec 19, 2026.

A middleware in `main.py` times every HTTP request and records it under its **route pattern**, like `GET /projects/{project_id}/changes`, never the real ids. It records the count, the latest 500 times (giving the typical and 95th percentile times), errors (500 or more), and the latest 20 errors. It's kept in memory since the server started and shown on the dev page (`admin.md`). The live connection (`/ws/...`) isn't an HTTP request, so it isn't counted here; the hub reports how many laptops are connected instead.
