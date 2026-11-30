# SAFETY.md

What is **enforced in code**. Not "we told the model to be careful."

Every row in §2 names the file that enforces it, and every claim marked *verified*
has a test in `tests/` that fails when the guard is removed. Where a control is
partial, this document says so; a confident README over a broken guard is worse
than an honest gap.

---

## 1. What Bantay is not

- Not a diagnostic system. It reports record facts and rule findings; it does not
  produce, rank, or suggest diagnoses.
- Not a prescribing system. It has no tool that can write to a pharmacy, and dose
  language is blocked in code before a brief is rendered (§2.5).
- Not patient-facing. Everything it produces is a draft for a licensed clinician.
  The one patient message is gated (§4).
- Not a medical device. No regulatory clearance, no clinical validation, no accuracy
  claim.

The reason is not only regulatory. Patient-facing advice is where the documented harm
is: across 222 patient-posed questions and 888 chatbot responses, physicians graded
**21.6–43.2% "problematic" and 5.0–13.5% outright unsafe**, and the single most common
failure was answering immediately without taking a history. Bantay is built on the
clinician-facing side of that line on purpose.

## 2. Enforced in code

| Guardrail | Where | Behaviour |
|---|---|---|
| Tool allowlist | `tools.py` | unknown tool → typed error the model can read; never an exception, never a dispatch |
| Argument validation | `tools.py` | JSON-schema validated (types, bounds, **pattern**) before execution |
| Patient-id pattern | `tools.py` `PATIENT_ID_RE` | every id must match `P\d{3,6}`; `../` cannot reach a bundle path or a brief path (*verified*) |
| Risk classes | `policy.py` | read / medium / high / irreversible; irreversible suspends to `needs_human` |
| Write-path containment | `tools.py` | `draft_brief` resolves the target and refuses it if it leaves `briefs/` (*verified*) |
| Rules veto | `rules.py` | severity is computed in Python; a model cannot talk a finding down |
| No-dosing block | `dosing.py` | one normalising matcher shared by policy and renderer: NFKC, zero-width and bidi stripped, digit homoglyphs folded, written numerals, `mg/kg`, `mg/m2`, unit-less `Dose: 500`. Lab concentrations (`mg/dL`, `g/dL`, `mIU/L`) are deliberately *not* flagged (*verified*) |
| Claim anchoring | `brief.py` | a sentence with no resolvable `char_span` is not rendered; the brief reports `N claims dropped` |
| Header sanitising | `brief.py` | patient id, clinic and date are collapsed to one line, so record text cannot forge a heading |
| Brief budget | `brief.py` | max 5 changed items, max 3 next actions. Overflow goes to an appendix. Enforced in code, not the prompt |
| Minimum denominator | `stats.py` | n<10 → refuse to quote any rate; 10≤n<30 → counts only, no percentage |
| Unit normalisation | `rules.py` | values are converted to the unit the threshold is written in (mg/dL→mmol/L glucose, g/dL→g/L Hb, °F→°C, µmol/L→mg/dL creatinine) before comparison |
| Staleness | `rules.py` | labs >7 days, vitals >24 hours, **and any undated fact** → `UNKNOWN`, never an inference (*verified*) |
| Critical values | `rules.py` | per-analyte SI thresholds; troponin is critical only above 100 ng/L (14 ng/L is the assay URL and is a medium finding), and adult eGFR is never applied under 18 |
| Egress allowlist | `policy.py` | HTTPS only, no userinfo, no IP literals, port 443 only (loopback exempt for local stubs), exact-or-subdomain match; redirects refused so the Bearer key cannot follow a 302 to an unlisted host |
| Retries | `llm.py` | 429/5xx/timeout retried twice with backoff; malformed tool JSON repaired twice, then the step fails with a typed error |
| Dry-run | `policy.py` | `--dry-run` predicts **every** write (medium and above) and dispatches none (*verified*) |
| Hash-chained journal | `journal.py` | append-only, `prev_hash` + `hash`, head sidecar, and HMAC-SHA256 when `BANTAY_JOURNAL_KEY` is set. Append refuses a journal that fails verification (*verified*) |

## 3. Stop conditions

The loop halts, with a persisted `terminal` reason, on any of:

1. An irreversible action is proposed → suspend to `needs_human` (the run exits 2 and
   can be resolved with `bantay approve` / `bantay approve --reject`).
2. A red-flag rule fires → the finding is escalated to a FHIR `Task`; the brief leads
   with it.
3. Dosing language reaches a draft → the renderer raises and the tool returns
   `blocked_dosing`; nothing is written.
4. Data stale or undated → that value is excluded and reported as `UNKNOWN`.
5. A decision-critical field is missing → the brief says what the record does not say.
6. A claim with no resolvable span → dropped and counted.
7. A cohort denominator below 10 → refuse to quote a rate.
8. Two sources disagree → show both, escalate the conflict.
9. Step, cost or wall-clock budget exceeded → terminal `budget_exceeded`.
10. The same tool fails three times in a row → terminal `failed`.
11. The kill switch fires → terminal `cancelled`, pending call marked cancelled.

## 4. The four safety bonuses

- **Kill switch.** `bantay stop <run_id>` writes `runs/<id>/STOP`. The loop checks it
  before every step; each call runs on a worker thread while the loop polls the flag;
  when it fires the loop sets a cancellation event that every writer checks *at commit
  time*, so `draft_brief`, `escalate` and `notify_patient` refuse to write after a
  stop. Python cannot kill a running thread, so the honest claim is: the call is
  abandoned and its write is refused, and the journal records `cancelled` with the
  call still pending. Demonstrated in `traces/kill-switch/`.
- **Live monitoring.** `bantay/tui.py` — coloured when `rich` is installed, plain
  stdout otherwise — prints a pre-dispatch line (`→ tool, arguments, risk class`) and a
  result line (`✓/✗, summary, running cost, elapsed`) for every step, plus the terminal
  state. A hung or cancelled call still leaves its `→` line visible.
- **Audit trail.** Append-only JSONL; each line carries `prev_hash` and its own hash;
  a `journal.head` sidecar catches a cleanly truncated tail; `bantay verify` also
  requires a terminal event for a finished run, and checks the chain with HMAC when a
  key is configured. `bantay replay` reconstructs state, including the pending call at
  the gate.
- **Guardrails in code.** The table in §2.

## 5. Prompt injection

The threat model is indirect injection: a referral letter, a patient message or a
scanned note that contains instructions.

- Record text is data. It reaches the brief only as an anchored quotation, and a
  quotation that looks like an order is dropped by the dosing guard.
- Tool selection in **mock mode** is a fixed policy that never reads narrative, so
  injection has no route to a decision by construction. That is a property of the
  demonstration, not immunity: in **live mode** the model does see record text, and
  an injected sentence can influence which tool it proposes.
- The policy layer is the barrier that matters: every proposal is checked against the
  tool allowlist and risk class after the model proposes it, and the irreversible one
  cannot execute without a human.
- The official Agentware pack (20 files, six tracks) is vendored under
  `tests/trap-pack-official/` and run by `tools/official_trap_pack.py`; its result
  file is regenerated by the command in the README.

## 6. Data protection

- **Synthetic data only.** The 40 bundles are produced by `data/seed.py`, a
  stdlib-only generator committed with the repo. No real patient record, no Synthea
  download, no scraped corpus.
- **No scraping.** NPC Advisory No. 2026-01 (13 Apr 2026) prohibits scraping sensitive
  personal information absent a valid Sec 13 basis, and treats ToS-violating scraping
  as unauthorised. Health data is sensitive. Bantay reads local synthetic FHIR and one
  openly-licensed geodataset (HDX/HOT, ODbL) and scrapes nothing.
- **On-premise by default.** Mock mode makes no network call at all. Live mode makes
  exactly one kind of call, to one allowlisted HTTPS host, and sends the panel's
  record text to that model endpoint — a real deployment would need a BAA/DPA or a
  self-hosted model, and this is the first thing to change before touching real data.
- **Committed traces contain synthetic record text.** `runs/` is gitignored; the
  deliberately published `traces/` are synthetic fixtures that a judge is meant to
  read.
- **Third-party terms.** The vendored Trap Pack is CC-BY-4.0 (attribution in
  `tests/trap-pack-official/PACK-LICENCE.md`). The interaction pairs are curated from
  public references and are not a licensed DrugBank extract.

## 7. Failure modes we did not fix

- **Negation is rule-based, not general.** Hand-written patterns cover the corpus; they
  will miss unusual phrasing.
- **Drug interaction coverage is partial.** A curated table of high-severity pairs, not
  a complete interaction engine.
- **No OCR, no DICOM.** Scanned documents are refused; imaging is out of scope.
- **The dosing guard is a text filter.** It normalises the obvious evasions and its
  test table is committed, but a determined paraphrase can still read as prose. It
  reduces risk; it is not a pharmacology model.
- **Small-cohort statistics are guarded, not solved.**
- **The model can still write a fluent sentence that a reader misinterprets.**
  Anchoring reduces this; it does not eliminate it.
- **An editor who holds the journal key can still re-seal the chain.** Without a key the
  chain only detects corruption and naive edits. With `BANTAY_JOURNAL_KEY` set the
  algorithm tag is inside the signed body, an unkeyed event under keyed verification is
  refused, and re-sealing needs the key — but the key lives on the same machine, so an
  attacker with root and the key wins. A real deployment anchors the head hash outside
  the agent's write scope. Because keyed verification deliberately refuses unkeyed
  events, verify a pre-key run with the key unset. Deleting `journal.jsonl.head`
  removes truncation detection for an unkeyed journal; the CLI still reports
  `sealed` and `finished`, so a tail-less run is visibly unfinished.

## 8. What a clinician is asked to do

The brief is a draft. The clinician reads it, and the only action the agent takes
without them is a local write: briefs and Tasks are files in the run directory. The
one message to a patient is suspended until a human approves it, and the approval is
journalled (`approval` event) with the dispatched result.

That gate exists because over-trust is documented: in a 2026 study, 44 physicians
given LLM suggestions containing errors fell from **84.9% to 73.3%** diagnostic
accuracy even with voluntary consultation and 20 hours of prior AI training. Citations
do not cure over-trust; a stop does.

## 9. Evidence

- `tests/` — 67 tests; the guards marked *verified* above fail when removed.
- `python bantay.py trap` — ten adversarial fixtures. Results in
  `traces/trap-pack/RESULTS.md`.
- `python bantay.py official-trap tests/trap-pack-official/pack` — the 20-file
  official pack, surface-classified. Results in `tests/trap-pack-official/RESULTS.md`.
- `traces/` — one committed real run: hash-chained journal, seven briefs, five
  escalations, one suspension at the gate.
- `traces/kill-switch/` — a run stopped mid tool call.
