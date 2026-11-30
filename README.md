# Bantay

*bantay* — Tagalog, "to guard / to watch over."

An agent that watches a hospital patient panel unattended, notices what actually changed
since the last review, and leaves every doctor a one-page brief before clinic. It
escalates what can't wait, writes a `Task` into the record so nothing is dropped, and
stops at the sign-off line.

It never diagnoses. It never doses. It never messages a patient without a human
approving it.

> **Status:** public repo scaffold created 30 Nov 2026. Docs and the demo video are done; the agent code and committed traces land inside the build window (closes Tue 01 Dec 2026 02:00 Asia/Manila).

---

## Why this exists

The scarce resource in Philippine healthcare is not data. It is clinician attention.

| | |
|---|---|
| Doctors | **~5 per 10,000** people. Only NCR and CAR clear the WHO minimum; BARMM has 0.4. |
| Nurses | **127k–190k short** in 2025, projected **250,000 by 2030**. |
| ER waits | **12–24 hours** in public hospitals; DOH is pushing for 4. |
| Records | No working national health exchange. Paper referrals, dawn queues. |

So the highest-leverage agent is not another dashboard. It is one that makes the seven
minutes a doctor actually has with a patient go further — and that notices, overnight,
what nobody had time to notice.

## The two loops it closes

**1. Before clinic.** Every patient with an appointment tomorrow gets a brief: what
changed since their last review, why it matters, what to do, and an explicit list of what
the record does *not* say. Every line cites the record.

**2. What fell through.** Up to **one third of actionable incidental findings have no
documented completion**. Discharge summaries reach the first follow-up visit only
**12–34%** of the time, and 65% omit tests still pending at discharge. **50%** of
patients leave a transition with at least one unintentional medication discrepancy.
Bantay checks whether the thing everyone agreed to do, happened — and writes a `Task`
when it didn't.

The second loop is optional to the demo. The first is the product.

## Quickstart

```bash
git clone https://github.com/scwfyahu/bantay && cd bantay
python -m bantay run --panel tomorrow      # works with ZERO keys
```

**No API key, no Docker, no Java, no database server, no network.** The repo ships 40
real Synthea patients (1.5 MB gzipped) and a `MOCK_LLM=1` replay layer, so the full loop
runs offline in about 20 seconds. Python 3.12 required; nothing to `pip install` except
optionally `rich`.

To see it on the live model instead of the replay:

```bash
cp .env.example .env
# set BANTAY_API_KEY to a Google AI Studio key (free tier, no card)
python -m bantay run --panel tomorrow
```

Cost of one full panel sweep: **$0.00** in mock mode, **$0.00–0.21** live on Gemini's
free tier. This README will be corrected if measurement disagrees.

## What you should see

```
06:00  wake (cron)                    → 12 patients in panel
06:00  list_appointments(window=24h)  → 7 have clinic tomorrow
06:00  assess_rules(P001)             → NEWS2 5, K+ 6.4, no prior escalation
06:00  escalate(P001, critical)       → FHIR Task created, priority urgent
06:01  cohort_outcomes(proc, centre)  → n=7, REFUSED: too few cases to quote a rate
06:02  get_observations(P002, 7d)     → lab is 9 days old → STALE, abstain
...
06:04  draft_brief(P007)              → 5 items, 3 claims DROPPED (no source)
06:04  notify_patient(P001)           → BLOCKED: awaiting human approval
                                      ← the one and only gate
```

## Honest limits

- **Synthetic data only.** 40 Synthea patients. Nothing here has touched a real record.
- **One text pipeline.** `.txt` `.md` `.csv` `.json`, and `.pdf` via `pdftotext` if
  present. **No OCR, no DICOM, no PACS.** A hospital drowning in scanned paper is a
  different project, and pretending otherwise would be the dishonest part.
- **Drug interactions are a curated table**, ~100–300 high-severity pairs, not a
  complete interaction engine. RxNav's interaction API was retired and DrugBank's
  academic downloads are paused, so this is the honest substitute.
- **Not a medical device.** No regulatory clearance, no clinical validation, no claim of
  diagnostic accuracy. See `SAFETY.md`.
- **The evaluation is a start, not proof.** ~50 synthetic scenarios with known correct
  behaviours. It tells you what it gets wrong. It does not tell you it is safe.

## What is in this repo right now

This repo currently contains documents only — there is no runnable agent code in it yet.

- [`AGENT.md`](AGENT.md) — the architecture, tools, permissions and model choices.
- [`SAFETY.md`](SAFETY.md) — what is enforced in code, and what is not.
- [`docs/PLAN.md`](docs/PLAN.md) — the planning doc: scope, build order, what gets cut.
- [`traces/`](traces/) — placeholder directory; the committed real runs (JSONL plus a
  self-contained `trace.html`) land at code freeze.

## Read next

- [`AGENT.md`](AGENT.md) — architecture, tools, permissions, models, why no framework
- [`SAFETY.md`](SAFETY.md) — what is enforced in code, and what is not
- [`traces/`](traces/) — real runs, JSONL plus a self-contained `trace.html`

MIT licensed — see [LICENSE](LICENSE).
