# traces

Committed real runs, added at code freeze.

Each run is an append-only JSONL journal with hash chaining, so the sequence of
steps can be checked for tampering rather than trusted. Alongside it sits a
self-contained `trace.html` viewer for the same `run_id` as the demo video, so a
judge can read the run without installing anything or holding an API key.

**No runs are committed yet.** This directory is a placeholder until the freeze.
