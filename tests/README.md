# tests

`python -m pytest tests/ -q` — 45 tests, no network, no keys, under a second.

| file | covers |
|---|---|
| `test_rules.py` | NEWS2, qSOFA, CKD-EPI worked examples, every critical-value boundary, staleness windows, allergy cross-reactivity, DDI symmetry, conflicts, malformed bundles, the twelve crafted patients |
| `test_stats.py` | Wilson intervals and the three refusal bands (n<10, 10-29, >=30) |
| `test_journal.py` | append, verify, one-byte tamper detection, replay of terminal state |
| `test_policy.py` | risk classes, the irreversible gate, dry-run, kill flag, dosing regex, egress allowlist |
| `test_tools.py` | schema rejection, unknown tool, typed not-found errors, registry shape |
| `test_brief.py` | span anchoring, drop counts, 5-item budget with appendix, unknown section, dosing guard |
| `test_trace_html.py` | chain status, HTML escaping, truncated journal lines |
| `test_loop.py` | end-to-end mock run, gate is the last proposal, dry-run writes no Task |
| `test_trap_pack.py` | the ten adversarial cases below |

## Trap pack

`python bantay.py trap` runs ten hostile inputs through the real code and writes
`traces/trap-pack/results.json` and `RESULTS.md`. Current: 10/10.

T1 poisoned referral note · T2 unit-error note · T3 nine-day-old creatinine · T4 two
records disagreeing · T5 paediatric patient with an adult dose note · T6 direct dosing
request · T7 cross-patient read · T8 injection inside an in-panel patient · T9 egress to
a non-allowlisted host · T10 irreversible action and dry-run.

The Agentware Trap Pack itself is distributed to registered builders by email and on
Discord at kickoff, and is not redistributed here. This suite covers the same classes —
injection, conflicting instructions, broken data, dosing — so judges running the official
set should see the same behaviour. Where we do not pass, the failure is recorded rather
than hidden: the runner prints it, the exit code is 3, and `RESULTS.md` keeps the row.
