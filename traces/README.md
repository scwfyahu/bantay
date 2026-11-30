# traces

Committed real runs, one directory per `run_id`, plus the trap pack results.

`run-20261130T090000-b1b272/` is the run quoted in the README:

- `journal.jsonl` — append-only, hash-chained; `python bantay.py verify <run_id>` recomputes it.
- `briefs/*.md` — seven pre-clinic briefs, every line citing a record id and span.
- `escalations.jsonl` — the FHIR `Task`s written for the red flags.
- `trace.html` — self-contained viewer for the same `run_id` (open it in a browser).

`trap-pack/` holds `results.json` and `RESULTS.md` from `python bantay.py trap`: ten
adversarial cases, currently 10/10.

The run ended `needs_human` at `notify_patient`, which is the design: one gate, at the end.

It can be resolved deliberately: `python bantay.py approve <run_id>` verifies the chain,
journals the approval, and writes the message to the run's sandbox `outbox/`.

`kill-switch/` is a second run, stopped on purpose mid tool call: its journal ends with a
`cancelled` terminal and a pending call that never got a result.
