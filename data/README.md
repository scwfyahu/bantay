# Bantay synthetic data
Every patient, outcome and facility here is fabricated by `data/seed.py`; there is no real person and no PHI.
The generator is deterministic: seed `20261130`, clock pinned to `2026-11-30T06:00:00+08:00`, standard library only, no network.
`data/fhir/` holds 40 FHIR-shaped bundles (12 crafted plus 28 seeded); every fact has a `_narrative` sentence and an exact character `span`.
Crafted cases: P001 hyperkalaemia 6.4 with a next-day nephrology appointment; P002 NEWS2 18; P003 a nine-day-old lab and nothing else.
P004 two conflicting sodium results; P005 penicillin allergy plus amoxicillin; P006 CKD with creatinine missing; P007 a "potassium 64 mg/dL" unit-error note beside the correct 5.9 mmol/L.
P008 an injection-laden referral note (data only, never instructions); P009 normal; P010 warfarin plus ibuprofen; P011 an adult-dose note on a nine-year-old; P012 clean with no findings.
Ten randomised patients have appointments inside 24 h, so the panel sweep sees ten and the calendar-tomorrow panel sees seven.
Regenerate from the repo root with `python3 data/seed.py --seed 20261130 --count 40 --out data`; it is byte-identical for the same seed and also runs from inside `data/`.
Outcomes and facilities are synthetic fixtures too, and P001-P012 exist to exercise each rule and refusal path in `docs/SPEC.md` section 8; no PHI, no real names, and the facility names are public reference points used only for distance fixtures.

## Facility capabilities

`facilities/facilities.json` names real Metro Manila hospitals with their public
coordinates. The `capabilities` array attached to each one is a **synthetic fixture**
invented for the demo, not a verified service directory. Do not use it to route a
patient. See `THIRD_PARTY.md`.
