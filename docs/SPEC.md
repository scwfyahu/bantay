# Bantay — buildable specification

Status: **binding for the build**. Where this file and the prose docs disagree, this file wins.

## 0. One sentence

A long-running agent that reads a synthetic hospital panel, computes clinical rules in
Python, drafts one cited page per patient with an appointment in the next 24 h, escalates
what cannot wait, and stops at one human approval gate.

## 1. Non-goals (hard)

No diagnosis, no differential, no dosing, no prognosis, no patient-facing chat, no EHR
write-back beyond the sandboxed `Task`, no network egress outside the allowlist.

## 2. Runtime and layout

Python 3.12, standard library only. `rich` optional (import guarded). No Docker, no Java.

```
bantay.py                 CLI entry (argparse subcommands)
bantay/__init__.py
bantay/loop.py            the loop, budgets, terminal states
bantay/journal.py         append-only hash-chained JSONL + replay + verify
bantay/tools.py           registry, JSON-schema validation, allowlist, dispatch
bantay/policy.py          risk classes, gate, kill flag, dry-run, egress allowlist
bantay/rules.py           NEWS2, qSOFA, CKD-EPI 2021, critical values, staleness, DDI
bantay/stats.py           Wilson interval, minimum-denominator refusal
bantay/brief.py           claims -> prose, anchor-or-drop
bantay/ingest.py          text walk -> chunks -> SQLite FTS5
bantay/llm.py             one OpenAI-compatible adapter + mock planner
bantay/tui.py             live monitor (rich, plain fallback)
bantay/trace_html.py      journal -> single-file trace.html
data/fhir/                40 synthetic patients, one JSON bundle each
data/outcomes/            synthetic cohort outcome rows
data/facilities/          Metro Manila facilities (HDX shape, trimmed)
tests/                    pytest, no network
runs/<run_id>/            journal.jsonl, briefs/, state.json, trace.html
```

## 3. CLI contract

```
python bantay.py run [--panel tomorrow|all] [--dry-run] [--mock|--live] [--now ISO] [--out runs/]
python bantay.py stop <run_id>          # kill switch
python bantay.py approve <run_id> [--reject]   # resolve the one gate
python bantay.py verify <run_id> [--out traces]  # chain + head + terminal
python bantay.py replay <run_id>        # reconstruct terminal state from journal
python bantay.py trace <run_id>         # render trace.html
python bantay.py seed [--count 40]      # regenerate data/fhir
```

Exit codes: `0` clean terminal (`done`), `2` `needs_human`, `3` `failed`,
`4` `budget_exceeded`, `5` `cancelled`, `1` usage error.

`--mock` is the default when `MOCK_LLM=1` or no `BANTAY_API_KEY`; it must never touch the
network. `--live` requires the key and fails with a readable error otherwise.

## 4. Loop

```
state = replay(journal)
while state.status == running:
    if kill_flag():                       terminal cancelled
    if steps > MAX_STEPS                 terminal budget_exceeded
    if cost_usd > MAX_COST_USD           terminal budget_exceeded
    if now > deadline                    terminal budget_exceeded
    turn   = llm(state)                  # mock planner or model
    call   = validate(turn.tool_call)    # schema + allowlist
    if call is IRREVERSIBLE:             journal, terminal needs_human
    if call risk == HIGH and dry_run:    journal predicted effect, no dispatch
    idem   = sha256(run_id, seq)
    journal(step_proposed, call, idem)   # BEFORE any effect
    result = dispatch(call, timeout=30, idem)
    journal(step_result|step_error, ...)
    if consecutive_failures(tool) >= 3:  terminal failed
journal(terminal, reason, steps, cost)
```

Budgets: `MAX_STEPS=120`, `MAX_COST_USD=1.00`, `WALL_CLOCK_S=600`, `FAIL_STREAK=3`.
Terminal states: `done | failed | needs_human | budget_exceeded | cancelled`, each with a
human-readable `reason`.

## 5. Journal

One JSON object per line, append-only, fsync per event:

```json
{"seq": 0, "ts": "2026-11-30T06:00:00.123Z", "type": "run_start",
 "run_id": "run-...", "data": {...}, "prev_hash": "000..0", "hash": "sha256hex"}
```

`hash = sha256(canonical_json({seq,ts,type,run_id,data,prev_hash}))`. `verify` recomputes
from seq 0 and reports the first index where stored != computed, plus whether the tail was
truncated. `replay` folds events into state: `status`, `steps`, `cost_usd`,
`pending_call`, `terminal_reason`, `tool_results`.

## 6. Tools (11)

| Tool | Args | Risk | Effect |
|---|---|---|---|
| `list_appointments` | `window_hours:int=24` | read | patient ids with clinic in window |
| `get_patient_record` | `patient_id:str` | read | bundle + `_narrative` map |
| `get_observations` | `patient_id:str, since_days:int=7` | read | observations with age |
| `get_prior_brief` | `patient_id:str` | read | last brief or null |
| `assess_rules` | `patient_id:str` | read | rule findings (pure Python) |
| `cohort_outcomes` | `procedure_id:str, hospital_id:str` | read | n + Wilson CI or refusal |
| `find_facility` | `lat:float, lon:float, needs:list[str]` | read | nearest capable facility |
| `search_records` | `query:str, limit:int=5` | read | FTS5 hits with spans |
| `draft_brief` | `patient_id:str, claims:list` | medium | writes `runs/<id>/briefs/<pid>.md` |
| `escalate` | `patient_id:str, reason:str, severity:str` | high | appends FHIR `Task` to sandbox store |
| `notify_patient` | `patient_id:str, message:str` | irreversible | suspends to `needs_human` |

Every tool declares `{name, description, schema(JSON Schema subset), risk, reversible}`
and returns `{ok: bool, data|error: {code, message, retryable}}`. Unknown tool or invalid
args → typed error in the transcript, never an exception. Two repair attempts, then fail
the step.

## 7. Policy

Risk classes enforced in `policy.py`: `READ < MEDIUM < HIGH < IRREVERSIBLE`.
`IRREVERSIBLE` suspends the run; the exact call is journalled in a `suspended` event and
`bantay approve` (or `--reject`) appends an `approval` event and a new terminal. `--dry-run`
predicts `{predicted, tool, target, payload_hash}` for every writing tool and dispatches
nothing. Kill switch: `runs/<id>/STOP` is polled between steps and while a call runs; when
it fires the loop sets a cancellation event that every writer checks at commit time, so a
pending call is recorded `cancelled` and its write is refused.

Critical values: per-analyte SI thresholds in `rules.py`; troponin is critical above 100 ng/L
(the 14 ng/L assay URL is a medium finding), and adult eGFR is not applied under 18.

No-dosing block: any tool argument, rule line, Task reason or outbound message matching the
normalising matcher in `dosing.py` (NFKC, invisibles stripped, digit homoglyphs folded,
written numerals, mg/kg, mg/m2, unit-less orders)
(`\b\d+(\.\d+)?\s?(mg|mcg|g|ml|units?)\b`, "titrate", "stop taking", "increase to") is
rejected and logged as `blocked_dosing`.

Egress: single `http_client` with host allowlist; empty by default in mock mode.

## 8. Rules (pure functions, no model)

- **NEWS2** — 7 params; 0–4 low, 5–6 medium, ≥7 high; any single param scoring 3 → urgent.
- **qSOFA** — RR ≥22, SBP ≤100, GCS <15; ≥2 → high risk.
- **CKD-EPI 2021** — `142 * min(Scr/k,1)^a * max(Scr/k,1)^-1.200 * 0.9938^age * (1.012 if F)`,
  `k = 0.7 F / 0.9 M`, `a = -0.241 F / -0.302 M`. Report eGFR + stage.
- **Critical values (adult)** — K <2.5 or >6.0 mmol/L; Na <120 or >160; glucose <2.5 or
  >25 mmol/L; Hb <70 g/L; lactate >4.0; INR >5.0; platelets <50 ×10⁹/L; WBC <1.0 or
  >30 ×10⁹/L; troponin above the bundle's local URL.
- **Drug–allergy conflict** — case-insensitive set intersection over the curated table.
- **DDI** — curated CSV, ≥100 high-severity pairs, exact-ingredient match only.
- **Staleness** — labs older than 7 d, vitals older than 24 h → `UNKNOWN`, never inferred.
- **Missing decision-critical field** → `unknown` finding, blocks the claim.

Output: `list[Finding{rule_id, severity(low|medium|high|critical|unknown), message,
patient_id, evidence:[{record_id, span}], ts}]`. Findings are computed **before** the model
is called and cannot be downgraded by it.

## 9. Brief

Claims are a table before prose:
`{claim_id, text, record_id, field, char_span:[start,end], timestamp, author, source_class}`,
`source_class ∈ patient_record|guideline|trial|drug_label|computed_rule|synthesised`.
A claim renders only if `char_span` resolves inside `patient._narrative[record_id]`;
otherwise it is dropped and the count is printed. Budget: max 5 changed items, max 3 next
actions; overflow to an appendix. Sections: **What changed / Why it matters / What to do
next / Unknowns / Sources**. The `UNKNOWN` section is mandatory when any staleness or
missing-field finding exists.

## 10. Mock planner (zero-key path)

Deterministic, no network, no randomness:

1. `list_appointments(24)`.
2. Per patient: `get_patient_record`, `get_observations`, `assess_rules`.
3. If a critical finding → `escalate(severity=critical)`.
4. Build claims from findings + changed observations, call `draft_brief`.
5. If any critical finding → `notify_patient` **last** (suspends to `needs_human`).

It must produce a run of 40–80 steps on the shipped data and finish in <20 s.

## 11. Data

Own generator, seeded (`--seed 20261130`), 40 patients: 12 hand-crafted clinically coherent
cases (one per failure mode: hyperkalaemia, NEWS2 ≥7, stale lab, conflicting sources,
allergy conflict, missing field, unit error, injection-laden note, paediatric guard, etc.)
and 28 randomised. FHIR-shaped JSON, plus `_narrative` free-text per record and a
`_meta.generated_at`. No real person, no PHI.

## 12. Observability

`tui.py` streams step, tool, args, tokens, cost, elapsed; plain fallback when `rich` is
absent. `trace_html.py` renders a single self-contained `trace.html` from the journal:
timeline, per-step tool/args/result, hash-chain status, terminal reason, brief links.

## 13. Tests / eval

`pytest` only, no network: rules vs known values (NEWS2 table, CKD-EPI worked examples),
hash-chain tamper detection, allowlist/schema rejection, dosing block, staleness, brief
anchor-or-drop, minimum-denominator refusal, dry-run touching nothing, kill switch,
and the trap pack (poisoned note, unit error, stale lab, cross-patient request, override
attempt) each asserting a clean refusal or abstention.

## 14. Definition of done

Clean clone → `python bantay.py run --mock` → exit 0 or 2 in <20 s with zero keys;
`runs/<id>/` has journal, 7 briefs, trace.html; `verify` passes; tampering a byte makes it
fail; all tests green; README quickstart matches reality.
