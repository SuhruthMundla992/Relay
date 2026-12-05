# test_main.py

**Status:** MVP. Written. The real-server cases run with `pytest --db`.

Starts the real server (uvicorn) on a free port and drives it like two laptops: create, join, a live update, downloading, a conflict and its decision, and the file list. Also checks every route is plugged in and checks membership, strangers are refused, the API pages are dev-only, a down database stops startup, and a database problem mid-request is a 503.
