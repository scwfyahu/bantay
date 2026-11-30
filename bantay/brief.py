"""Claim table -> cited pre-clinic brief.

The brief is assembled from a table of claims, never from free prose.  A claim
is rendered only when its ``char_span`` resolves inside the narrative record it
names *and* at least one content word of the claim text occurs inside that
span.  Everything else is dropped and counted.

The renderer is deliberately dumb and deterministic: no clock, no randomness,
no model call.  Budgets (5 changed items, 3 actions) are enforced here in code.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from . import dosing

__all__ = ["anchor_ok", "render_brief", "blocked_dose_text"]

# --------------------------------------------------------------------------
# Anchoring
# --------------------------------------------------------------------------

_STOPWORDS = frozenset(
    """a an and are as at be been being but by for from had has have he her his
    i if in into is it its of on or our she that the their them they this to was
    were will with patient patients pt noted note value values result results lab
    labs today new no not""".split()
)

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9'\u2019-]{2,}")

def _content_tokens(text: Any) -> set[str]:
    """Lower-cased content words (3+ letters, stopwords removed)."""
    if not isinstance(text, str):
        return set()
    out: set[str] = set()
    for match in _TOKEN_RE.finditer(text):
        token = match.group(0).lower()
        if token not in _STOPWORDS:
            out.add(token)
    return out


def anchor_ok(claim: dict, bundle: dict) -> bool:
    """True when a claim's span resolves and its text is grounded in that span.

    Checks, in order: the record exists in ``bundle["_narrative"]``; the span is
    a two-element pair of non-negative ints with ``0 <= start < end <= len``;
    and the claim text and the span slice share at least one content word
    (case-insensitive).  Any malformed input is simply not anchorable.
    """
    if not isinstance(claim, dict) or not isinstance(bundle, dict):
        return False
    narrative = bundle.get("_narrative")
    if not isinstance(narrative, dict):
        return False
    record_id = claim.get("record_id")
    if not isinstance(record_id, str) or record_id not in narrative:
        return False
    record_text = narrative[record_id]
    if not isinstance(record_text, str):
        return False
    span = claim.get("char_span")
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        return False
    start, end = span
    if isinstance(start, bool) or isinstance(end, bool):
        return False
    if not isinstance(start, int) or not isinstance(end, int):
        return False
    if start < 0 or end <= start or end > len(record_text):
        return False
    claim_tokens = _content_tokens(claim.get("text"))
    if not claim_tokens:
        return False
    return bool(claim_tokens & _content_tokens(record_text[start:end]))


# --------------------------------------------------------------------------
# Dosing guard
# --------------------------------------------------------------------------


def blocked_dose_text(markdown: str) -> list[str]:
    """Return every line of ``markdown`` that reads as a drug order or dose.

    Delegates to :mod:`bantay.dosing` so this renderer and the policy layer can
    never drift apart again.  The check is deliberately conservative: a false
    positive costs a sentence, a false negative puts a dose in a document that
    says it never doses.
    """
    if not isinstance(markdown, str):
        return []
    offending: list[str] = []
    for line in markdown.splitlines():
        if dosing.has_dose(line):
            offending.append(line)
    return offending


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

_ACTION_LIMIT = 3
_CHANGED_LIMIT = 5


def _as_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _one_line(value: Any) -> str:
    """Collapse whitespace so one item cannot leak extra markdown lines."""
    return " ".join(_as_str(value).split())


def _first_present(mapping: dict, keys: Iterable[str]) -> str:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _severity(finding: dict) -> str:
    return _as_str(finding.get("severity")).lower()


def _is_staleness(finding: dict) -> bool:
    rule_id = _as_str(finding.get("rule_id")).lower()
    return "stale" in rule_id or "staleness" in rule_id


def _claim_line(claim: dict) -> str:
    text = _one_line(claim.get("text"))
    record_id = _as_str(claim.get("record_id")) or "unknown"
    timestamp = _as_str(claim.get("timestamp")) or "unknown"
    return f"- {text} [source: {record_id} @{timestamp}]"


def _sources_of(finding: dict) -> str:
    """Record ids behind a rule finding, so a rule line is cited too."""
    ids = []
    for ev in finding.get("evidence") or []:
        if isinstance(ev, dict):
            rid = _as_str(ev.get("record_id"))
            if rid and rid not in ids:
                ids.append(rid)
    return " [src: %s]" % ", ".join(ids) if ids else " [rule: %s]" % (
        _as_str(finding.get("rule_id")) or "rule")


def _finding_severity_rank(finding: dict) -> int:
    return {"critical": 0, "high": 1, "medium": 2}.get(_severity(finding), 3)


def render_brief(
    bundle: dict,
    claims: list[dict],
    findings: list[dict],
    prev_brief: str | None = None,
) -> tuple[str, dict]:
    """Render the pre-clinic brief and a rendering report.

    Sections are fixed: What changed / Why it matters / What to do next /
    (Unknowns) / Sources / (Appendix).  ``rendered`` counts every anchored claim
    placed in the document (the five-item budget plus the appendix); ``dropped``
    counts claims whose span did not resolve, and ``dropped_claims`` lists their
    ids.  ``prev_brief`` is accepted as the diff baseline for callers but does
    not change the deterministic output.
    """

    bundle = bundle if isinstance(bundle, dict) else {}
    patient = bundle.get("patient") if isinstance(bundle.get("patient"), dict) else {}
    appointment = bundle.get("_appointment") if isinstance(bundle.get("_appointment"), dict) else {}

    patient_id = _one_line(patient.get("id")) or "unknown"
    patient_name = _one_line(patient.get("name"))
    if patient_name:
        patient_id = "%s (%s)" % (patient_id, patient_name)
    clinic = _first_present(
        appointment,
        (
            "clinic",
            "clinic_name",
            "location",
            "department",
            "facility",
            "site",
            "provider",
            "provider_name",
        ),
    ) or "Clinic"
    clinic = _one_line(clinic)
    date = _first_present(
        appointment,
        (
            "date",
            "appointment_date",
            "scheduled_for",
            "start",
            "start_time",
            "when",
            "datetime",
            "time",
        ),
    ) or "date TBD"
    date = _one_line(date)

    if not isinstance(claims, list):
        claims = []
    if not isinstance(findings, list):
        findings = []

    anchored: list[dict] = []
    dropped_claims: list[str] = []
    for index, claim in enumerate(claims):
        if isinstance(claim, dict) and anchor_ok(claim, bundle):
            anchored.append(claim)
        else:
            claim_id = ""
            if isinstance(claim, dict):
                claim_id = _as_str(claim.get("claim_id"))
            dropped_claims.append(claim_id or f"claim-{index}")

    # ---- What changed -----------------------------------------------------
    facts = bundle.get("_facts") if isinstance(bundle.get("_facts"), list) else []
    prior = prev_brief if isinstance(prev_brief, str) else None
    if prior:
        novel = [c for c in anchored
                 if _one_line(c.get("text")) and _one_line(c.get("text")) not in prior]
        revised = len(anchored) - len(novel)
        changed = [_claim_line(claim) for claim in novel[:_CHANGED_LIMIT]]
        if not changed:
            changed = ["- No changes since the last review (%d item%s unchanged)."
                       % (revised, "" if revised == 1 else "s")]
    else:
        changed = [_claim_line(claim) for claim in anchored[:_CHANGED_LIMIT]]
        if not changed:
            changed = (["- No clinical data on record for this visit; nothing to compare."]
                       if not facts else ["- No changes since last review."])
    heading = ("## What changed since the last review" if prior
               else "## What changed (first review of this record)")

    # ---- Why it matters ---------------------------------------------------
    urgent = sorted(
        (finding for finding in findings
         if isinstance(finding, dict)
         and _severity(finding) in ("high", "critical", "medium")),
        key=_finding_severity_rank,
    )
    why: list[str] = []
    for finding in urgent[:_ACTION_LIMIT]:
        message = _one_line(finding.get("message")) or _as_str(finding.get("rule_id")) or "Finding"
        why.append(f"- [{_severity(finding)}] {message}{_sources_of(finding)}")
    if not why:
        why = ["- No high-severity findings."]

    # ---- What to do next --------------------------------------------------
    actionable: list[dict] = []
    seen_rules: set[str] = set()
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        severity = _severity(finding)
        if _as_str(finding.get("rule_id")) == "missing":
            continue  # absent data belongs in Unknowns, not in the action list
        if (severity not in ("critical", "high", "medium", "unknown")
                and not _is_staleness(finding)):
            continue
        rule_id = _as_str(finding.get("rule_id"))
        key = rule_id or _one_line(finding.get("message"))
        if key in seen_rules:
            continue
        seen_rules.add(key)
        actionable.append(finding)
    actionable.sort(key=_finding_severity_rank)
    actions: list[str] = []
    for finding in actionable[:_ACTION_LIMIT]:
        message = _one_line(finding.get("message")) or _as_str(finding.get("rule_id")) or "Review finding"
        severity = _severity(finding)
        if severity == "critical":
            actions.append(f"- Escalate now: {message}{_sources_of(finding)}")
        elif severity == "high":
            actions.append(f"- Act today: {message}{_sources_of(finding)}")
        else:
            actions.append(f"- Resolve: {message}{_sources_of(finding)}")
    if not actions:
        actions = ["- No urgent actions; routine review."]

    # ---- Unknowns (conditional) ------------------------------------------
    unknown_findings = [
        finding for finding in findings
        if isinstance(finding, dict)
        and (_severity(finding) == "unknown" or _is_staleness(finding))
    ]

    # ---- Sources ----------------------------------------------------------
    record_counts: dict[str, int] = {}
    class_counts: dict[str, int] = {}
    for claim in anchored:
        record_id = _as_str(claim.get("record_id")) or "unknown"
        source_class = _as_str(claim.get("source_class")) or "unspecified"
        record_counts[record_id] = record_counts.get(record_id, 0) + 1
        class_counts[source_class] = class_counts.get(source_class, 0) + 1

    source_lines: list[str] = []
    for record_id in sorted(record_counts):
        n = record_counts[record_id]
        per_class: dict[str, int] = {}
        for claim in anchored:
            if (_as_str(claim.get("record_id")) or "unknown") == record_id:
                source_class = _as_str(claim.get("source_class")) or "unspecified"
                per_class[source_class] = per_class.get(source_class, 0) + 1
        breakdown = ", ".join(f"{name}: {count}" for name, count in sorted(per_class.items()))
        source_lines.append(f"- {record_id} ({n} claim{'s' if n != 1 else ''}) — {breakdown}")
    if class_counts:
        summary = ", ".join(f"{name} {count}" for name, count in sorted(class_counts.items()))
        source_lines.append(f"- source classes: {summary}")
    if not source_lines:
        source_lines = ["- No cited claims."]

    # ---- Assemble ---------------------------------------------------------
    blocks: list[str] = [
        f"# Pre-clinic brief — {patient_id} — {clinic} {date}",
        heading + "\n" + "\n".join(changed),
        "## Why it matters\n" + "\n".join(why),
        "## What to do next\n" + "\n".join(actions),
    ]
    if unknown_findings:
        unknown_lines = [
            f"- {_one_line(finding.get('message')) or 'Unknown'} "
            f"({_as_str(finding.get('rule_id')) or 'unknown'}){_sources_of(finding)}"
            for finding in unknown_findings
        ]
        blocks.append("## Unknowns\n" + "\n".join(unknown_lines))
    blocks.append("## Sources\n" + "\n".join(source_lines))

    overflow = anchored[_CHANGED_LIMIT:]
    if overflow:
        blocks.append(
            "## Appendix — additional items\n" + "\n".join(_claim_line(claim) for claim in overflow)
        )

    blocks.append(f"{len(dropped_claims)} claims dropped (no resolvable source)")
    blocks.append(
        "Draft for clinician review. Generated by Bantay from the cited records; "
        "not a medical device, no diagnostic claim, not a substitute for clinical "
        "judgement.")

    markdown = "\n\n".join(blocks) + "\n"

    offending = blocked_dose_text(markdown)
    if offending:
        raise ValueError("dosing language")

    report = {
        "rendered": len(anchored),
        "dropped": len(dropped_claims),
        "dropped_claims": dropped_claims,
    }
    return markdown, report
