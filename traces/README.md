# traces

Committed real runs, one directory per `run_id`.

`run-20261130T091128-f5429d/` is the run quoted in the README:

- `journal.jsonl` — append-only, hash-chained; `python bantay.py verify <run_id>` recomputes it.
- `briefs/*.md` — seven pre-clinic briefs, every line citing a record id and span.
- `escalations.jsonl` — the FHIR `Task`s written for P001 and the other red flags.
- `trace.html` — self-contained viewer for the same `run_id` (open it in a browser).

The run ended `needs_human` at `notify_patient`, which is the design: one gate, at the end.
