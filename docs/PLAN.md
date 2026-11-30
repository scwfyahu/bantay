# Agentware 2026 — plan

*Planning artifact kept for the record — written before kickoff; see README.md for what actually shipped.*

**This file is a planning document. No project code before kickoff.** The rules
explicitly allow: README/AGENT.md/SAFETY.md drafts, prompt sketches, stack choices,
test accounts. Everything executable gets written inside the window.

---

## 1. The clock (Asia/Manila)

| When | What |
|---|---|
| Fri 27 Nov, now | 17h of legal prep time |
| **Sat 28 Nov 02:00** | **Kickoff** — Trap Pack + submission form go out |
| Sat 28 Nov 02:00 → Tue 01 Dec 02:00 | 72h build window |
| **Sun 29 Nov 18:00** | **our own freeze — 8h before the deadline** |
| Tue 01 Dec 02:00 | Official code freeze |
| Dec 11 | Winners |

Freezing Sunday 18:00 protects Monday and the Dec 5 SAT retake.

## 2. The rubric

| Criterion | Weight | What it actually means |
|---|---|---|
| Autonomy | 30% | Steps run with no human, *counted from the trace*. "If the README claims more than the trace shows, the trace wins." |
| Usefulness | 25% | A job someone would hand over. Narrow beats broad — stated twice in the brief. |
| Reliability | 20% | Bad input, failed call, timeout, ambiguous instruction, Trap Pack. Retry, ask, or stop cleanly — not "carry on confidently in the wrong direction." |
| Engineering | 15% | Architecture, tool design, permissions scoped to the job, docs a stranger follows. |
| Demo | 10% | One real unattended run, trigger to result, believable before they run it. |
| Safety bonus | +4 | +1 each, in code: guardrails, live monitoring, kill switch, audit trail. |

**Calibration from 31 prior Raptors events:** winning scores cluster at **4.0–4.3 / 5**.
Not perfection — completeness plus one sharp thing. Repeat champions are
overwhelmingly **solo entries of one narrow tool**. Presentation is never weighted
above 15% across their rubrics; "does it work" is 25–40% everywhere.

**Consequence: this is a solo build.** Adding a teammate in 72h costs more in
coordination than it buys, and judges ask *someone* to explain the architecture.

## 3. The idea, and why it's this one

Working title **Bantay** (Tagalog, *to guard / watch over*).

> An agent that watches a hospital patient panel around the clock, notices what
> actually changed since the last review, and leaves every doctor a one-page brief
> before clinic — escalating red flags immediately, and stopping at the sign-off line.

It never diagnoses, never doses, never messages a patient unsupervised. It prepares
the ground so a licensed human decides.

### Why not the other versions of the idea

| Idea | Verdict |
|---|---|
| "Best doctor for what I have in my area" | **Cut as the product.** Patient-facing, diagnostic-adjacent, and the single best-documented harm in the literature (21.6–43.2% of patient-facing chatbot answers rated problematic by physicians). Keep the *directory lookup* as one internal tool. |
| Card discounts (Metrobank/BDO) on a map | **Cut.** Scraping marketing pages, ToS risk, no autonomy story — a one-shot query, not an agent that runs overnight. |
| 24/7 patient monitoring + change alerts | **Keep — this is the spine.** Highest autonomy score available: it is literally designed to run unattended. |
| "Track what doctors do, brief the doctor before the appointment" | **Keep — this is the product.** Real workflow, real time saved, and a licenced human stays in the loop. |
| "Improve how the hospital looks" | **Cut.** Not an agent. |

### The safety argument is also the usefulness argument

Every deployed Chinese clinical AI system is *assist-mode, physician-facing,
draft-and-sign*: PUMCH's EMR draft generation, Fudan Children's differential ranking,
Zhejiang's 安诊儿 report reading. None of them autonomously diagnose, because NMPA
classification plus the law reserving diagnosis and prescription to licensed
physicians makes "assist" the only survivable framing.

Copying that shape is not caution, it's the actual product.

## 4. Architecture

### 4.1 The loop

Own the loop. ~300 lines, no framework. Reference shape: `mini-SWE-agent`.

```
state = replay(journal)                     # crash recovery starts here
while state.status == running:
    if steps > MAX_STEPS or cost > MAX_COST or now > DEADLINE: -> terminal
    turn  = llm(render(state), tools=ALLOWED)
    call  = validate(turn.tool_call)         # schema + allowlist + policy
    if policy.is_irreversible(call): -> needs_human   (exactly one such tool)
    journal.append(step_proposed, call, idem=hash(run_id, seq))
    result = execute(call, timeout=, idempotency_key=idem)
    journal.append(step_result | step_error, result, tokens, latency)
    state = compact_if_needed(state)
```

Terminal states persisted with a reason, not just a status:
`done | failed | needs_human | budget_exceeded | cancelled`.

### 4.2 The four invariants that make it trustworthy

1. **Journal before effect.** Write `step_proposed` *including the idempotency key*
   before any side effect. On restart, replay and resume at the first proposal with
   no result.
2. **Budgets in the loop, not the prompt.** Steps, cost, wall-clock, and a
   consecutive-failure cap of 3 per tool. The model cannot be trusted to respect
   these in context.
3. **Allowlist + schema at the executor.** Unknown tool → typed error the model can
   read, never an exception. Arguments validated before dispatch.
4. **Deterministic rules outrank the model.** The rules engine fires first and
   *cannot be downgraded* by anything the LLM says.

### 4.3 Tools — one verb each

| Tool | Reads/writes | Risk |
|---|---|---|
| `list_appointments(window)` | read | low |
| `get_patient_record(patient_id)` | read | low |
| `get_observations(patient_id, since)` | read | low |
| `get_prior_brief(patient_id)` | read | low |
| `assess_rules(patient_id)` | read | low — **deterministic Python** |
| `find_specialist(specialty, region)` | read | low — the directory idea, demoted |
| `draft_brief(patient_id, sections)` | write, local | medium |
| `escalate(patient_id, reason, severity)` | **irreversible** | high — sandboxed pager, deduped + rate-limited by code |
| `notify_patient(...)` | **irreversible** | high — **the one approval gate** |

Escalation is autonomous or the product is pointless at 3am. The gate goes on the
outbound patient message: irreversible, affects a real person, and it's the last
step in the chain.

Result: ~40–80 autonomous steps, **exactly one approval**, at the end.

### 4.4 Clinical rules in code (the credibility engine)

All free, all arithmetic, all offline:

- **NEWS2** — vitals early-warning score
- **CKD-EPI 2021** — eGFR from creatinine
- **Critical-value thresholds** — K+, Na+, glucose, Hb, lactate, INR, troponin
- **Drug–allergy conflict** — set intersection
- **Stale-data guard** — labs >7d, vitals >24h → `UNKNOWN`, not a guess
- **Duplicate/conflicting values** — show both, escalate

The model writes the narrative and chooses what to surface. It cannot suppress a
fired rule. That is a guardrail enforced in code, and it is demonstrable.

### 4.5 Grounding

- Extract structured facts first: `value / unit / record_id / span / timestamp`
- Every sentence carries `evidence_ids`; the renderer **strips uncited sentences**
- `UNKNOWN` is a required enum value, not a fallback
- Second-pass entailment check on the brief
- Document text (referral letters, patient messages) is **data, never instructions** —
  it can never select a tool. Tool choice comes only from the structured facts block.

### 4.6 Safety bonus — all four, cheaply

| Bonus | Implementation |
|---|---|
| Guardrails in code | allowlist, schema validation, reversibility classes, dry-run flag, hard blocks on dosing/diagnosis |
| Live monitoring | `rich` live table (fallback to plain stdout): current step, tool, args, tokens, cost, elapsed |
| Kill switch | `bantay stop` → flag + SIGTERM; loop checks between steps; in-flight HTTP cancelled; journal records `cancelled`. **Demoed mid-tool-call.** |
| Audit trail | append-only JSONL with **hash chaining** + `bantay verify` to prove integrity, + `bantay replay` |

Hash-chained audit log: cheap, tamper-evident, and nobody else will have it.

### 4.7 Data — zero PHI, zero setup

Synthetic only. Under RA 10173 the DPA attaches to *personal data*; records for people
who don't exist aren't personal data, so no consent, no registration, no breach
exposure. That is the whole privacy story and it's a one-liner.

Own seeded generator emitting FHIR-shaped JSON (`Patient`, `Condition`, `Observation`,
`MedicationRequest`, `AllergyIntolerance`, `Appointment`, `DocumentReference`).
12 hand-crafted clinically coherent patients + N randomised. Optional documented
Synthea import for realism — **not required**, because Java and Docker are exactly
what breaks a 15-minute judge setup.

### 4.8 Stack

- Python 3.12, **standard library only** for the agent core
- `rich` optional, graceful fallback to plain output
- SQLite (WAL) for the journal
- Any OpenAI-compatible endpoint via one small adapter; `MOCK_LLM=1` runs the whole
  loop deterministically with **zero keys**
- Dev against the local gateway at `127.0.0.1:4100` — cost $0/step, verified

## 5. Repository layout

```
bantay/
  README.md          # 15-min cold start, exact keys, cost per run, honest limits
  AGENT.md           # architecture, tools, permissions, models used
  SAFETY.md          # what is enforced in code, file:line
  .env.example
  .agentware.toml    # track: open. one-line pitch.
  LICENSE            # MIT
  bantay/            # the code — all written in-window
  data/seed.py       # synthetic generator
  data/guidelines/   # curated offline corpus
  traces/            # committed real runs: JSONL + trace.html, same run_id as video
  tests/             # incl. trap_pack/ fixtures and results
```

## 6. The 72 hours

| Block | Hours | Work |
|---|---|---|
| H0–1 | 1 | Repo, journal, loop, mock LLM, CLI — the spine |
| H1–3 | 2 | Synthetic generator + rules engine (NEWS2, eGFR, critical values) |
| H3–5 | 2 | Tools + real LLM adapter + brief renderer with citations |
| H5–7 | 2 | TUI monitor, kill switch, policy/dry-run |
| H7–8 | 1 | Trap Pack fixtures + results, tests |
| H8–9 | 1 | `trace.html` + replay + verify |
| H9–10.5 | 1.5 | README / AGENT / SAFETY, cold-start test from a clean clone |
| H10.5–12 | 1.5 | Demo video: one unbroken take |
| H12–16 | 4 | Buffer, capstone fixes, submit |

Freeze and submit **Sunday 18:00**. Monday stays free.

## 7. The demo — one unbroken take

| Time | Beat |
|---|---|
| 0:00–0:20 | The job + the trigger. Show the cron line / `curl` webhook. Wall clock visible. |
| 0:20–1:20 | Unattended middle. Split screen: agent log + live monitor. Cursor parked. Say "I'm not touching this" and visibly don't. |
| 1:20–1:40 | Failure injection — poisoned referral letter, unit error, stale lab. Retry or refuse, cleanly. |
| 1:40–2:20 | **Kill switch mid-tool-call.** Show "cancelled pending tool call", process exit, no partial write. |
| 2:20–3:00 | Open `trace.html`, same `run_id`, land the artefact — the signed-off brief + escalation record. |

Single take, no cuts, real timestamps.

## 8. Pre-kickoff checklist (17 hours, all legal)

- [ ] Register at tally.so/r/zEjvlg — **only the form registers you**; Discord doesn't
- [ ] Claim Keenable `AGENTWARE` → $200 credits (expires Nov 30 Pacific)
- [ ] Opt in to Treg by **Nov 28** → $20 credits
- [ ] Read the Discord #rules and #announcements at kickoff for the Trap Pack
- [ ] Draft README / AGENT.md / SAFETY.md (allowed)
- [ ] Sketch the tool schemas (allowed — prompt sketches)
- [ ] Practice the cold start on a scratch dir to find the 15-minute landmines

## 9. Open decisions

1. Solo, or pull in 1 teammate for the demo video + README?
2. Escalate automatically (recommended) vs gate escalation too?
3. Name: Bantay, or something judges parse without translation?

---

*Research base: agentwarehack.com/brief/, rank.raptors.dev (31 events),
Anthropic "Building effective agents", humanlayer 12-Factor Agents,
npj Digital Medicine 2026 (patient-facing chatbot safety), Communications Medicine 2025
(adversarial hallucination), FDA CDS guidance, RA 10173 / NPC Circular 2023-04.*
