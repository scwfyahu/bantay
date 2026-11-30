"""Tests for bantay.brief: anchor-or-drop, budgets, sections, dosing guard."""
from __future__ import annotations

import pytest

from bantay.brief import anchor_ok, blocked_dose_text, render_brief

NARRATIVE = {
    "rec-1": (
        "Potassium 6.4 mmol/L on 2026-11-29. Patient reports muscle weakness since yesterday. "
        "Creatinine 1.9 mmol/L. Bicarbonate 18 mmol/L. Weight down 2.1 kg. "
        "Blood pressure 98/60 mmHg."
    ),
    "rec-2": "HbA1c 9.1 percent. Metformin continued.",
}


def make_bundle() -> dict:
    return {
        "patient": {"id": "P007", "sex": "F", "age": 64},
        "_narrative": dict(NARRATIVE),
        "_facts": [],
        "_appointment": {"clinic": "Renal Clinic", "date": "2026-12-01"},
    }


def make_claim(claim_id: str, sentence: str, *, record_id: str = "rec-1",
               source_class: str = "patient_record", timestamp: str = "2026-11-29") -> dict:
    narrative = NARRATIVE[record_id]
    start = narrative.find(sentence)
    assert start >= 0, sentence
    return {
        "claim_id": claim_id,
        "text": sentence,
        "record_id": record_id,
        "field": "note",
        "char_span": [start, start + len(sentence)],
        "timestamp": timestamp,
        "author": "system",
        "source_class": source_class,
    }


SENTENCES = [
    "Potassium 6.4 mmol/L on 2026-11-29.",
    "Patient reports muscle weakness since yesterday.",
    "Creatinine 1.9 mmol/L.",
    "Bicarbonate 18 mmol/L.",
    "Weight down 2.1 kg.",
    "Blood pressure 98/60 mmHg.",
]


def test_anchor_resolves() -> None:
    bundle = make_bundle()
    claim = make_claim("c1", SENTENCES[0])
    assert anchor_ok(claim, bundle) is True


def test_anchor_rejects_bad_span_and_unknown_record() -> None:
    bundle = make_bundle()
    claim = make_claim("c1", SENTENCES[0])
    claim["char_span"] = [0, len(NARRATIVE["rec-1"]) + 5]
    assert anchor_ok(claim, bundle) is False

    claim["char_span"] = [len(NARRATIVE["rec-1"]), len(NARRATIVE["rec-1"])]
    assert anchor_ok(claim, bundle) is False

    claim = make_claim("c2", SENTENCES[0])
    claim["record_id"] = "rec-does-not-exist"
    assert anchor_ok(claim, bundle) is False


def test_anchor_rejects_text_not_in_span() -> None:
    bundle = make_bundle()
    claim = make_claim("c1", SENTENCES[0])
    # Valid bounds, but the text talks about something that is not in the span.
    claim["text"] = "Patient started dialysis last month."
    assert anchor_ok(claim, bundle) is False


def test_unresolvable_claim_is_dropped_and_counted() -> None:
    bundle = make_bundle()
    good = make_claim("good", SENTENCES[0])
    bad = make_claim("bad", SENTENCES[1])
    bad["char_span"] = [10_000, 10_050]

    markdown, report = render_brief(bundle, [good, bad], [])

    assert report["rendered"] == 1
    assert report["dropped"] == 1
    assert report["dropped_claims"] == ["bad"]
    assert "bad text" not in markdown
    assert "Patient reports muscle weakness since yesterday." not in markdown
    assert "1 claims dropped (no resolvable source)" in markdown


def test_six_claims_five_in_changed_plus_appendix() -> None:
    bundle = make_bundle()
    claims = [make_claim(f"c{i}", sentence) for i, sentence in enumerate(SENTENCES)]
    assert len(claims) == 6

    markdown, report = render_brief(bundle, claims, [])

    changed_block = markdown.split("## What changed", 1)[1].split("## Why it matters", 1)[0]
    assert changed_block.count("[source:") == 5
    assert "## Appendix — additional items" in markdown
    appendix_block = markdown.split("## Appendix — additional items", 1)[1]
    assert appendix_block.count("[source:") == 1
    assert SENTENCES[5] in appendix_block
    assert markdown.count("[source:") == 6
    assert report["rendered"] == 6
    assert report["dropped"] == 0


def test_sections_order_and_unknowns_conditional() -> None:
    bundle = make_bundle()
    claims = [make_claim("c1", SENTENCES[0])]
    high = {
        "rule_id": "hyperkalaemia",
        "severity": "high",
        "message": "Potassium 6.4 mmol/L needs review.",
        "patient_id": "P007",
        "evidence": [{"record_id": "rec-1", "span": [0, 24]}],
        "value": 6.4,
    }

    markdown, _ = render_brief(bundle, claims, [high])
    assert "## Unknowns" not in markdown
    positions = [
        markdown.index("## What changed"),
        markdown.index("## Why it matters"),
        markdown.index("## What to do next"),
        markdown.index("## Sources"),
    ]
    assert positions == sorted(positions)
    assert markdown.startswith("# Pre-clinic brief — P007 — Renal Clinic 2026-12-01")
    assert "Potassium 6.4 mmol/L needs review." in markdown

    unknown = {
        "rule_id": "missing_field",
        "severity": "unknown",
        "message": "No allergy list on file.",
        "patient_id": "P007",
        "evidence": [],
    }
    markdown_unknown, _ = render_brief(bundle, claims, [high, unknown])
    assert "## Unknowns" in markdown_unknown
    assert "No allergy list on file." in markdown_unknown

    stale = {
        "rule_id": "stale_lab",
        "severity": "low",
        "message": "Last creatinine is 40 days old.",
        "patient_id": "P007",
        "evidence": [],
    }
    markdown_stale, _ = render_brief(bundle, claims, [high, stale])
    assert "## Unknowns" in markdown_stale
    assert "Last creatinine is 40 days old." in markdown_stale


def test_dosing_guard_matches_directly() -> None:
    assert blocked_dose_text("- Give 500 mg amoxicillin daily.") == ["- Give 500 mg amoxicillin daily."]
    assert blocked_dose_text("- Titrate the beta blocker.") == ["- Titrate the beta blocker."]
    assert blocked_dose_text("- Stop taking clopidogrel.") == ["- Stop taking clopidogrel."]
    assert blocked_dose_text("- Increase to two tablets.") == ["- Increase to two tablets."]
    assert blocked_dose_text("- Potassium 6.4 mmol/L.") == []


def test_dosing_language_raises_from_render() -> None:
    bundle = make_bundle()
    bundle["_narrative"]["rec-1"] = "Amoxicillin 500 mg was prescribed yesterday."
    claim = {
        "claim_id": "dose",
        "text": "Amoxicillin 500 mg was prescribed yesterday.",
        "record_id": "rec-1",
        "field": "note",
        "char_span": [0, len(bundle["_narrative"]["rec-1"])],
        "timestamp": "2026-11-29",
        "author": "system",
        "source_class": "patient_record",
    }
    with pytest.raises(ValueError, match="dosing language"):
        render_brief(bundle, [claim], [])


def test_render_is_deterministic() -> None:
    bundle = make_bundle()
    claims = [make_claim("c1", SENTENCES[0]), make_claim("c2", SENTENCES[2])]
    first, report_a = render_brief(bundle, claims, [])
    second, report_b = render_brief(bundle, claims, [])
    assert first == second
    assert report_a == report_b
