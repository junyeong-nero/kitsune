# AGENTS.md

## Local resource budget

Plan implementation and verification around the maintainer’s Mac: Apple M2, 8 CPU cores (4 performance + 4 efficiency), and 8 GB of unified memory shared with the browser and other apps.

- **Implementation:** Keep concurrency and memory use bounded. Prefer incremental processing over retaining large DOM snapshots, screenshots, or entire result sets in memory. Do not assume all eight cores are available to Kitsune or hard-code this Mac’s limits into runtime defaults.
- **Verification:** Run focused tests first, then the broader suites required by `CONTRIBUTING.md`. Run resource-intensive jobs (especially real-browser suites, builds, and parallel agent tests) one at a time by default. Coordinate subagents so they do not launch competing heavy jobs.
- **Under load:** Check CPU and memory pressure before increasing parallelism or interpreting timing results. If the Mac starts swapping or tests time out under contention, reduce concurrency and rerun in isolation. Report any checks that remain incomplete; do not weaken assertions or skip required coverage to fit the machine.
