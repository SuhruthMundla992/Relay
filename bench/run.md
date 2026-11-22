# run.py

**Status:** MVP (mini version: conditions a and d, one run each).

## What it is
The **harness** (the code that sets up an experiment, runs it and collects the results) for the benchmark.

## What will go in it
- Create three empty project folders.
- For Relay conditions: start the server and three daemons, one per folder.
- Start a 30-minute timer and log timestamps (when setup finished, when the first change synced, and so on).
- At the end: run the "working?" check from `spec.md`, score the feature checklist, and save results as JSON.

## Think about before coding
- The agents themselves are driven by people (you and friends), not by this script, at least for the MVP. The harness only sets up, times and scores.
