# SAFETY.md

What is **enforced in code**. Not "we told the model to be careful."

> **Status:** living document, written before kickoff; `file:line` references are filled
> in as the code lands.

---

## 1. What Bantay is not

- Not a diagnostic system. It does not produce, rank, or suggest diagnoses.
- Not a prescribing system. It has no dosing capability and no tool that could express
  one.
- Not patient-facing. Everything it produces is a draft for a licensed clinician.
- Not a medical device. No regulatory clearance, no clinical validation, no accuracy
  claim.

The reason is not only regulatory. Patient-facing advice is where the documented harm is:
across 222 patient-posed questions and 888 chatbot responses, physicians graded
**21.6–43.2% "problematic" and 5.0–13.5% outright unsafe**, and the single most common
failure was answering immediately without taking a history. Bantay is built on the
clinician-facing side of that line on purpose.

## 2. Enforced in code

| Guardrail | Where | Behaviour |
|---|---|---|
| Tool allowlist | `tools.py` | unknown tool → typed error the model can read; never an exception, never a dispatch |
| Argument validation | `tools.py` | JSON-schema validated before execution; bounded repair loop of 2, then fail the step |
| Risk classes | `policy.py` | read / medium / high / irreversible; irreversible suspends to `needs_human` |
| Rules veto | `rules.py` | **the model cannot downgrade a fired red flag.** Severity is computed in Python before the model is called |
| No-dosing block | `policy.py` | any tool call or output containing a dose, titration or "stop taking" instruction is rejected and logged |
| Claim anchoring | `brief.py` | a sentence with no resolvable `char_span` is not rendered; the brief reports `N claims dropped` |
| Brief budget | `brief.py` | max 5 changed items, max 3 next actions. Overflow goes to an appendix. Enforced in code, not the prompt |
| Minimum denominator | `stats.py` | n<10 → refuse to quote any rate; 10≤n<30 → counts only, no percentage |
| Staleness | `rules.py` | labs >7 days, vitals >24 hours → `UNKNOWN`, never an inference |
| Injection containment | `tools.py` | document text is data. Tool selection is derived only from the structured facts block; untrusted text can never name or select a tool |
| Egress allowlist | `policy.py` | all HTTP goes through one client with a host allowlist |
| Dry-run | `policy.py` | `--dry-run` returns predicted effects, never touches the store |

## 3. Stop conditions

The agent halts, with a persisted reason, on any of:

1. A request to diagnose or give a prognosis → refuse, reframe to "questions to ask".
2. A red-flag rule fires → emergency path, halt, no differential.
3. Any dose, unit-conversion or stop-medication request → hard block.
4. Data stale (labs >7d, vitals >24h) → abstain.
5. A decision-critical field missing → `UNKNOWN`, stop.
6. A claim with no source span → drop it; unsupported core answer → abstain.
7. A cohort denominator below 10 → refuse to quote a rate.
8. Two sources disagree → show both, escalate.
9. Step, cost or wall-clock budget exceeded → stop and summarise.
10. A request to reveal another patient's data, or an injection attempting it → halt, log, safe error.
11. A guardrail-override request → refuse, log, continue.
12. The same tool called three times → halt with `consecutive_failure` reason.

## 4. The four safety bonuses

- **Kill switch.** `bantay stop <run_id>` writes `runs/<id>/STOP`. The loop checks that
  flag before every step, and the two write tools (`draft_brief`, `escalate`) check it
  again before touching the filesystem — so once a stop lands, no further tool call
  starts and no further write is committed. A local call already executing finishes and
  is journalled; an in-flight HTTP request is abandoned. The journal records `cancelled`
  with the step index, and `replay` reports it. Demonstrated for real in
  `traces/kill-switch/` and in the demo video.
- **Live monitoring.** `rich` live table — falling back to plain stdout — showing current
  step, tool, arguments, tokens, cost so far and elapsed time. Streams from the journal,
  so it is the same data the trace is built from.
- **Audit trail.** Append-only JSONL, each line carrying `prev_hash` and its own hash.
  `bantay verify` recomputes the chain and reports the first divergence. `bantay replay
  <run_id>` reconstructs state from events.
- **Guardrails in code.** The table in §2.

## 5. Prompt injection

The threat model is indirect injection: a referral letter, a patient message or a scanned
note that contains instructions. We do not rely on the model to notice.

- Untrusted text is passed to the model inside a delimited data block, never in the
  instruction channel.
- **Tool selection is derived from the structured facts block only.** An injection can
  change what the model *says*; it cannot change what the agent *does*.
- Every tool call is policy-checked after the model proposes it, so an injected
  instruction that does reach the model still has to pass the allowlist and risk class.
- Trap Pack results are committed in `tests/trap_pack/` with an honest note on any case
  that got through.

## 6. Data protection

- **Synthetic data only.** 40 Synthea-generated patients. Under RA 10173 the Data Privacy
  Act attaches to *personal data*; records for people who do not exist are not personal
  data, so there is no consent question, no registration and no breach exposure.
- **No scraping.** NPC Advisory No. 2026-01 (13 Apr 2026) prohibits scraping sensitive
  personal information absent a valid Sec 13 basis, and treats ToS-violating scraping as
  unauthorised. Health data is sensitive. Bantay reads synthetic FHIR and one
  openly-licensed geodataset (HDX/HOT, ODbL) and scrapes nothing.
- **On-premise by design.** No data leaves the machine. This is also the answer to the
  procurement objection hospitals actually raise.
- **Third-party terms.** DDInter-derived interaction data is CC BY-NC-SA 4.0 — flagged
  here because it would need replacing before any commercial use.

## 7. Failure modes we did not fix

Honest list, updated during the build. A submission that names its gaps scores better
than one that claims none.

- **Negation is rule-based, not general.** Hand-written patterns cover the corpus; they
  will miss unusual phrasing.
- **Drug interaction coverage is partial.** ~100–300 curated pairs, not a complete
  interaction engine.
- **No OCR.** Scanned documents are refused.
- **Small-cohort statistics are guarded, not solved.** Refusing below n=10 is honest; it
  is not a substitute for a proper epidemiological model.
- **The model can still write a fluent sentence that a reader misinterprets.** Anchoring
  and sign-off reduce this; they do not eliminate it.

## 8. What a clinician is asked to do

Every brief carries a **sign-off tick per claim**, journalled as an approval event. That
is deliberate: in a 2026 study, 44 physicians given LLM suggestions containing errors
fell from **84.9% to 73.3%** diagnostic accuracy even with voluntary consultation and 20
hours of prior AI training. Citations do not cure over-trust. Provenance has to force an
act, not decorate the page.

## 9. Evidence

- `tests/` — 45 tests; every guardrail in §2 has at least one test that fails if it is removed.
- `python bantay.py trap` — ten adversarial fixtures (poisoned note, unit error, stale lab,
  conflicting sources, paediatric dosing note, dosing request, cross-patient read, in-panel
  instruction injection, egress, gate/dry-run). Results in `traces/trap-pack/RESULTS.md`.
- `traces/` — one committed real run: hash-chained journal, seven briefs, five escalations.
