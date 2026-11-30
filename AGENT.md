# AGENT.md

**Track:** Open Track
**Pitch:** An agent that watches a patient panel overnight and leaves every doctor a
brief before clinic — escalating what can't wait and stopping at the sign-off line.
**Models:** any OpenAI-compatible endpoint. Default recommended: Google Gemini 3.8 Flash
(free tier, no credit card). Also tested against DeepSeek and against a local
OpenAI-compatible gateway. `MOCK_LLM=1` replaces the model with a deterministic replay
layer — no key, no network.

---

## 1. Why no framework

The whole agent is four concepts: a loop, a journal, a tool registry, and a policy
engine. That is roughly 600 lines. LangGraph, the OpenAI Agents SDK and Pydantic AI
each bring a state schema, a persistence model and an opinion about control flow that
we would have to work around to get the two things we actually need — journal-before-effect
and a kill switch whose cancellation is checked by every writer at commit time.

The reference we followed is `mini-SWE-agent`'s `agents/default.py`: about 190 lines
with step, cost and wall-time limits, a consecutive-failure counter, and a trajectory
dump. That is the right size for this problem.

## 2. The loop

```
state = new_run()                             # one invocation = one run
while True:
    if steps > MAX_STEPS or cost > MAX_COST or now > DEADLINE:  -> terminal
    if kill_flag_present():                                     -> cancelled
    turn  = planner.next_call(history)         # mock FSM or live model
    call  = validate(turn.tool_call)           # schema + allowlist + policy
    journal.append(DECISION, risk, decision, reason)
    if policy.class_of(call) == IRREVERSIBLE:  -> suspended (call journalled)
    journal.append(STEP_PROPOSED, call, idem=hash(run_id, seq), cost)
    result = execute(call)                     # on a worker thread, kill-polled
    journal.append(STEP_RESULT | STEP_ERROR, result, cost)
```

A suspended run is resolved deliberately, not by restarting the loop:
`bantay approve <run_id>` verifies the chain, journals an `approval` event, dispatches
the pending call into a sandbox outbox and appends a terminal event. `--reject`
cancels it. Crash recovery is *not* automatic: a killed process leaves a journal with
no terminal event, `verify` says so, and `replay` reports `unfinished` rather than
pretending the run completed.

Terminal states are persisted with a reason, never just a status:
`done | failed | needs_human | budget_exceeded | cancelled`.

### The four invariants

1. **Journal before effect.** The proposal, including its idempotency key, is written
   before the side effect, and every write tool re-checks the kill flag at commit. A
   killed process can still leave a proposal with no result; `replay` reports it as
   pending and `verify` refuses to call the run sealed.
2. **Budgets live in the loop, not the prompt.** Steps, cost, wall-clock deadline, and a
   consecutive-failure cap of 3 per tool. A model cannot be trusted to respect these
   in context.
3. **Allowlist and schema at the executor.** An unknown tool returns a typed error the
   model can read, never an exception. Arguments are validated before dispatch.
4. **Deterministic rules outrank the model.** The rules engine runs first, in Python, and
   nothing the model emits can downgrade a fired red flag.

### Error taxonomy

Classified at the boundary, not described in a prompt:

| Class | Examples | Behaviour |
|---|---|---|
| transient | 429, 5xx, timeout | retried twice with exponential backoff, then raised |
| malformed tool JSON | fence, prose around braces, single quotes | repaired twice, then the step fails with a typed error |
| terminal | 4xx, schema failure, policy denial | not retried; the typed error is fed back into history, and counts toward the 3-failure cap |
| empty answer | no tool call and no text | treated as a failure, never as "panel complete" |

Retrying terminal errors is how an agent burns a budget in ninety seconds.

## 3. Tools

One verb per tool. Every tool declares a JSON schema and a risk class.

| Tool | Risk | Writes | Notes |
|---|---|---|---|
| `list_appointments(window)` | read | — | |
| `get_patient_record(patient_id)` | read | — | |
| `get_observations(patient_id, since)` | read | — | |
| `get_prior_brief(patient_id)` | read | — | the diff baseline |
| `assess_rules(patient_id)` | read | — | **pure Python, no model** |
| `cohort_outcomes(procedure_id, hospital_id)` | read | — | aggregate only; refuses below n=10 |
| `find_facility(lat, lon, needs)` | read | — | HDX geodata, haversine |
| `search_records(query)` | read | — | SQLite FTS5 over ingested corpus |
| `draft_brief(patient_id, sections)` | medium | local file | |
| `escalate(patient_id, reason, severity)` | high | **FHIR `Task`** | writeback, not a page |
| `notify_patient(patient_id, message)` | **irreversible** | outbound | **the one approval gate** |

**Why `escalate` is autonomous and `notify_patient` is not.** Escalating a critical
laboratory result at 03:00 has to be automatic or the product is pointless. It writes a
`Task` into a sandboxed record, which is reversible and auditable. Messaging a real
person is neither. So there is exactly one gate, on the one irreversible action, at the
end of the chain.

## 4. Permissions

Risk classes are enforced in `policy.py`, not in the system prompt.

- `READ` — always permitted.
- `MEDIUM` — permitted; writes only inside the run directory.
- `HIGH` — permitted; every call is journalled with an idempotency key and is reversible
  in the sandbox.
- `IRREVERSIBLE` — suspends the run into `needs_human`. The exact proposed call is
  journalled in a `suspended` event; `bantay approve` journals the approval and
  dispatches it to the sandbox outbox, `bantay approve --reject` cancels it.

`--dry-run` returns the *predicted* effect of every writing tool (`predicted`, tool,
target, payload hash) and dispatches none — medium risk included, which the first
implementation got wrong.

## 5. Grounding and output

Claims are generated as a table before any prose: `claim_id, text, record_id, field,
char_span, timestamp, author, source_class`. Prose renders from the table. A claim whose
span does not resolve against the record is **not rendered**, and the brief states how
many were dropped.

`source_class` is one of `patient_record | guideline | trial | drug_label |
computed_rule | synthesised`. We show the class and the recency, never a model
confidence percentage — confidence numbers from LLMs are not calibrated and invite
over-trust.

## 6. Design decisions worth arguing about

| Decision | Alternative | Why we chose this |
|---|---|---|
| Own clinical scores (~150 lines) | `pip install medcalc` | medcalc is MIT and its numerics are verified, but it **crashes on import** unless `mcp<2` is pinned, is one 5,512-line file with no tests, and has no qSOFA. We keep it out of the dependency graph and check our scores against published worked examples in `tests/test_rules.py` instead. |
| Hand-written negation rules (~30) | `negspaCy` | negspaCy works, but pulls spaCy and a ~100 MB model, which breaks the 15-minute setup promise. "No history of MI" must not read as "MI", so we handle the cases the corpus actually contains and document the gap. |
| Curated DDI table | RxNav / DrugBank | RxNav's interaction endpoint returns **404**; it is gone. DrugBank academic downloads are paused. A curated 100–300 pair CSV is honest; a dead API call is not. |
| Own append-only JSONL trace | Langfuse / Phoenix / Logfire | Logfire's UI is closed-source, Langfuse is NOASSERTION after EE carve-outs, Phoenix is Elastic-2.0. Our JSONL is 60 lines, greppable after a crash, and hash-chained. |
| No `fhir.resources` | typed FHIR models | Read-only access over local JSON. Dict-walking with `fhirpathpy`-style helpers is enough; the dependency would buy validation we do not need. |
| SQLite + FTS5 | Postgres + pgvector | FTS5 is in the standard library. A judge should not install a database to run a demo. |

## 7. Repository

```
bantay/
  bantay/loop.py        the loop, budgets, terminal states
  bantay/journal.py     append-only event log, hash chain, replay
  bantay/tools.py       registry, schema validation, allowlist
  bantay/policy.py      risk classes, dry-run, kill switch, egress allowlist
  bantay/dosing.py      one normalising dose-language guard (policy + renderer)
  bantay/rules.py       NEWS2, qSOFA, CKD-EPI, critical values, staleness
  bantay/stats.py       Wilson intervals, minimum-denominator refusal
  bantay/brief.py       claim table → prose, anchor-or-drop renderer
  bantay/ingest.py      walk → extract → chunk → SQLite FTS5
  bantay/tui.py         live monitor
  bantay/trace_html.py  self-contained trace viewer
  data/fhir/            40 synthetic patients, generated by data/seed.py
  data/outcomes/        synthetic cohort outcomes
  data/facilities/      HDX Metro Manila facilities
  traces/               committed real runs
  tests/                rules, eval suite, trap pack
```
