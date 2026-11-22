# Benchmark app spec

**Status:** To write (Day 14).

This file will hold the app spec that the three agents build. It's the "assignment" handed to every agent in every condition, so it must stay identical across runs.

## What a good spec needs
- Small enough for 30 minutes, big enough that three agents must split it (e.g. a to-do app with a backend API, a frontend and tests).
- Natural places to split the work, plus a few shared pieces (a data model, a config file) where collisions *will* happen. Those collisions are the point.
- At least one decision agents could make differently (which database, which framework), to test the context bank.
- A clear check for "working": a command that passes or fails, e.g. `pytest` plus a smoke test (a quick check that the app starts and its main page loads).
- A feature checklist to score "features finished".
