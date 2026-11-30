"""Tests for bantay.trace_html: self-contained render, escaping, chain, warnings."""
from __future__ import annotations

import hashlib
import json

from bantay.trace_html import render

GENESIS = "0" * 64


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def event(seq: int, type_: str, data: dict, prev_hash: str) -> dict:
    record = {
        "seq": seq,
        "ts": f"2026-11-30T06:00:0{seq}.000Z",
        "type": type_,
        "run_id": "run-test-0001",
        "data": data,
        "prev_hash": prev_hash,
    }
    record["hash"] = hashlib.sha256(canonical(record).encode("utf-8")).hexdigest()
    return record


def write_journal(path, count: int = 4) -> list[dict]:
    payloads = [
        ("run_start", {"mode": "mock", "panel": "tomorrow"}),
        (
            "step_proposed",
            {
                "call": {
                    "name": "get_patient_record",
                    "args": {
                        "patient_id": "P007",
                        "note": "<script>alert('xss')</script>",
                    },
                },
                "idem": "abc123",
            },
        ),
        ("step_result", {"summary": "loaded <b>record</b>", "cost_usd": 0.0021}),
        ("terminal", {"status": "done", "reason": "briefs drafted", "steps": 1, "cost_usd": 0.0021}),
    ]
    events: list[dict] = []
    prev = GENESIS
    with open(path, "w", encoding="utf-8") as handle:
        for seq in range(count):
            type_, data = payloads[seq]
            record = event(seq, type_, data, prev)
            events.append(record)
            handle.write(canonical(record) + "\n")
            prev = record["hash"]
    return events


def test_render_self_contained_and_chain_ok(tmp_path) -> None:
    journal = tmp_path / "journal.jsonl"
    write_journal(journal, 4)
    (tmp_path / "briefs").mkdir()
    (tmp_path / "briefs" / "P007.md").write_text("# brief\n", encoding="utf-8")

    out = tmp_path / "trace.html"
    returned = render(str(journal), str(out), title="Bantay run")

    assert returned == str(out)
    assert out.exists()
    document = out.read_text(encoding="utf-8")

    assert "chain OK (4 events)" in document
    assert "run-test-0001" in document
    assert "done" in document
    assert "briefs drafted" in document
    assert "P007.md" in document
    assert "<details" in document
    assert "step_proposed" in document
    assert "get_patient_record" in document

    # No external assets: no http(s) links, no src/href to remote resources.
    assert "http://" not in document
    assert "https://" not in document

    # Injection payload must be escaped everywhere it appears.
    assert "<script>alert" not in document
    assert "&lt;script&gt;alert" in document
    assert "&lt;b&gt;record&lt;/b&gt;" in document


def test_truncated_line_warns_but_still_renders(tmp_path) -> None:
    journal = tmp_path / "journal.jsonl"
    write_journal(journal, 3)
    with open(journal, "a", encoding="utf-8") as handle:
        handle.write('{"seq": 3, "ts": "2026-11-30T06:00:03.000Z", "type": "term')

    out = tmp_path / "trace.html"
    render(str(journal), str(out))

    document = out.read_text(encoding="utf-8")
    assert "Journal warnings" in document
    assert "malformed JSON" in document
    assert "chain OK" not in document
    assert "chain DIVERGED" in document
    assert "step_proposed" in document
