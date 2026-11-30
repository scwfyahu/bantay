"""Regression tests for the hardening pass.

Each test here exists because a reviewer broke the thing it covers: a dose that
slipped past the guard, a patient id that walked out of the run directory, a
journal that verified after its tail was cut, a dry run that wrote, a gate that
could not be approved.
"""
import json
import os
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bantay import dosing, tools
from bantay.brief import blocked_dose_text
from bantay.journal import GENESIS, Journal, JournalError, replay, verify
from bantay.loop import RunConfig, execute, resume
from bantay.policy import Policy

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")
CLOCK = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)


# --------------------------------------------------------------------------
# dosing guard
# --------------------------------------------------------------------------
BYPASSES = [
    "Warfarin 5O0 mg nightly",
    "Amox 500\u200bmg PO TID",
    "Amox 500\u2011mg PO TID",
    "Give amoxicillin five hundred milligrams three times daily",
    "Paracetamol 15 mg/kg PO q6h prn",
    "Prednisone dose: 500 taper over 5 days",
    "Dose: 500",
    "Amox 500 m.g. PO",
    "Pred 40mgs daily",
    "Amoxicillin 500-1000 mg daily",
    "Titrate the beta blocker",
    "Stop taking aspirin",
]

LAB_VALUES = [
    "Sodium 140 mg/dL",
    "Creatinine 1.2 mg/dL",
    "Glucose 98 mg/dL",
    "Haemoglobin 9.2 g/dL",
    "TSH 2.1 mIU/L",
    "eGFR 38 mL/min/1.73m2",
    "BP 140/90 mmHg",
    "Weight 68 kg",
]


def test_dosing_guard_catches_obfuscated_orders():
    missed = [text for text in BYPASSES if not dosing.has_dose(text)]
    assert missed == []


ORDERS = ["Potassium 40 mEq IV", "Give 20 mmol bicarbonate",
          "Amoxicillin 500 TID", "500 mL IV bolus"]
CONCENTRATIONS = ["Sodium 140 mmol/L", "Potassium 4.1 mmol/L",
                  "Platelets 240 k/uL", "500 mL intake", "Urine output 40 mL/hr"]

PROSE = [
    "Take two weeks off work.",
    "She was given three days of bed rest.",
    "Start two weeks before clinic.",
    "The patient has had this for six months.",
]

LAB = ["eGFR 38 mL/min/1.73m2", "Urine output 40 mL/hr", "Sodium 140 mmol/L"]


def test_dosing_guard_ignores_ordinary_prose():
    hits = [text for text in PROSE if dosing.has_dose(text)]
    assert hits == []


def test_dosing_guard_ignores_rates_and_concentrations():
    hits = [text for text in LAB + CONCENTRATIONS if dosing.has_dose(text)]
    assert hits == []


def test_mmol_and_meq_orders_are_caught():
    missed = [text for text in ORDERS if not dosing.has_dose(text)]
    assert missed == []


def test_dosing_guard_lets_lab_values_through():
    false_positives = [text for text in LAB_VALUES if dosing.has_dose(text)]
    assert false_positives == []


def test_both_guards_agree():
    """The policy layer and the renderer must use the same matcher."""
    for text in BYPASSES:
        assert Policy.dosing_hits(text) != []
        assert blocked_dose_text(text) != []
    for text in LAB_VALUES:
        assert Policy.dosing_hits(text) == []
        assert blocked_dose_text(text) == []


# --------------------------------------------------------------------------
# patient ids cannot walk out of the run directory
# --------------------------------------------------------------------------
def _ctx(tmp_path, **kw):
    return tools.Context(run_id="r", run_dir=str(tmp_path), data_dir=DATA,
                         now=CLOCK, policy=Policy(tools.RISKS, str(tmp_path)), **kw)


def test_patient_id_traversal_is_rejected(tmp_path):
    ctx = _ctx(tmp_path)
    for bad in ["../../etc/passwd", "P001/../../x", "P001\n", "p001", ""]:
        out = tools.dispatch(ctx, "get_patient_record", {"patient_id": bad})
        assert out["ok"] is False


def test_brief_path_stays_inside_run_dir(tmp_path):
    ctx = _ctx(tmp_path)
    out = tools.dispatch(ctx, "draft_brief",
                         {"patient_id": "../escape", "claims": []})
    assert out["ok"] is False
    assert not os.path.exists(os.path.join(str(tmp_path), "..", "escape.md"))


def test_undated_fact_does_not_collapse_assessment():
    from bantay import rules
    bundle = {"patient": {"id": "P900", "age": 70, "sex": "M"},
              "_facts": [{"kind": "vital", "name": "systolic_bp", "value": 88,
                          "record_id": "v1", "span": [0, 4]}]}
    out = rules.assess(bundle)
    assert out
    assert all(f["rule_id"] != "malformed_bundle" for f in out)
    assert any("no timestamp" in f["message"] for f in out)


def test_creatinine_mg_per_litre_converts():
    from bantay.rules import creatinine_mgdl
    assert creatinine_mgdl({"value": 10, "unit": "mg/L"}) == 1.0
    assert creatinine_mgdl({"value": 88.4, "unit": "umol/L"}) == 1.0
    assert creatinine_mgdl({"value": 1.0, "unit": "mg/dL"}) == 1.0


def test_thousands_per_ul_is_not_a_critical_platelet_count():
    from bantay import rules
    bundle = {"patient": {"id": "P901", "age": 60, "sex": "F"}, "_facts": [
        {"kind": "lab", "name": "platelets", "value": 240, "unit": "k/uL",
         "ts": "2026-11-29T00:00:00Z", "record_id": "l1", "span": [0, 3]}]}
    out = rules.assess(bundle, CLOCK)
    assert not [f for f in out if f["rule_id"] == "critical_value.platelets"]


# --------------------------------------------------------------------------
# journal
# --------------------------------------------------------------------------
def test_keyed_chain_rejects_resealed_history(tmp_path):
    path = os.path.join(tmp_path, "journal.jsonl")
    j = Journal(path, "run-k", key="s3cret")
    j.append("run_start", {"mode": "mock"})
    j.append("terminal", {"status": "done"})
    assert verify(path, key="s3cret")["ok"] is True
    assert verify(path, key="wrong")["ok"] is False
    assert verify(path)["ok"] is False  # a keyed journal cannot be certified unkeyed


def test_truncated_tail_is_detected(tmp_path):
    path = os.path.join(tmp_path, "journal.jsonl")
    j = Journal(path, "run-t")
    j.append("run_start", {})
    j.append("terminal", {"status": "done"})
    lines = open(path, encoding="utf-8").read().splitlines()
    open(path, "w", encoding="utf-8").write("\n".join(lines[:-1]) + "\n")
    out = verify(path)
    assert out["ok"] is False
    assert "truncat" in out["reason"]


def test_verify_requires_terminal_for_a_finished_run(tmp_path):
    path = os.path.join(tmp_path, "journal.jsonl")
    j = Journal(path, "run-u")
    j.append("run_start", {})
    assert verify(path)["ok"] is True
    assert verify(path, require_terminal=True)["ok"] is False


def test_append_refuses_a_tampered_journal(tmp_path):
    path = os.path.join(tmp_path, "journal.jsonl")
    j = Journal(path, "run-v")
    j.append("run_start", {})
    raw = open(path, encoding="utf-8").read().replace('"run_start"', '"run_st4rt"')
    open(path, "w", encoding="utf-8").write(raw)
    with pytest.raises(JournalError):
        Journal(path, "run-v")


# --------------------------------------------------------------------------
# dry run and the gate
# --------------------------------------------------------------------------
@pytest.mark.skipif(not os.path.isdir(os.path.join(DATA, "fhir")), reason="no dataset")
def test_dry_run_writes_neither_briefs_nor_tasks(tmp_path):
    result = execute(RunConfig(data_dir=DATA, runs_dir=str(tmp_path), mock=True,
                               dry_run=True, quiet=True, now=CLOCK))
    run_dir = result["run_dir"]
    assert not os.path.exists(os.path.join(run_dir, "escalations.jsonl"))
    assert not os.path.isdir(os.path.join(run_dir, "briefs"))
    events = [json.loads(line) for line in
              open(os.path.join(run_dir, "journal.jsonl"), encoding="utf-8")]
    assert any(e["type"] == "step_result" and e["data"].get("dry_run") for e in events)


@pytest.mark.skipif(not os.path.isdir(os.path.join(DATA, "fhir")), reason="no dataset")
def test_gate_can_be_approved_and_writes_the_outbox(tmp_path):
    result = execute(RunConfig(data_dir=DATA, runs_dir=str(tmp_path), mock=True,
                               quiet=True, now=CLOCK))
    assert result["status"] == "needs_human"
    out = resume(result["run_dir"], DATA, approve=True, now=CLOCK)
    assert out["status"] == "done"
    outbox = os.path.join(result["run_dir"], "outbox")
    assert os.listdir(outbox)
    assert verify(os.path.join(result["run_dir"], "journal.jsonl"),
                  require_terminal=True)["ok"] is True


@pytest.mark.skipif(not os.path.isdir(os.path.join(DATA, "fhir")), reason="no dataset")
def test_gate_can_be_declined(tmp_path):
    result = execute(RunConfig(data_dir=DATA, runs_dir=str(tmp_path), mock=True,
                               quiet=True, now=CLOCK))
    out = resume(result["run_dir"], DATA, approve=False, now=CLOCK)
    assert out["status"] == "cancelled"
    assert not os.path.isdir(os.path.join(result["run_dir"], "outbox"))


@pytest.mark.skipif(not os.path.isdir(os.path.join(DATA, "fhir")), reason="no dataset")
def test_escalations_are_deduped_not_appended_twice(tmp_path):
    ctx = _ctx(tmp_path)
    first = tools.dispatch(ctx, "escalate",
                           {"patient_id": "P001", "reason": "critical potassium", "severity": "critical"})
    second = tools.dispatch(ctx, "escalate",
                            {"patient_id": "P001", "reason": "critical potassium", "severity": "critical"})
    assert first["ok"] and second["ok"]
    assert second["data"]["deduped"] is True
    rows = open(os.path.join(str(tmp_path), "escalations.jsonl"), encoding="utf-8").read().splitlines()
    assert len(rows) == 1


# --------------------------------------------------------------------------
# model path: usage becomes cost, redirects are refused
# --------------------------------------------------------------------------
class _UsageStub(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        payload = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": "done"}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.mark.skipif(not os.path.isdir(os.path.join(DATA, "fhir")), reason="no dataset")
def test_live_usage_becomes_cost(tmp_path, monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _UsageStub)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("BANTAY_API_KEY", "k")
        monkeypatch.setenv("BANTAY_BASE_URL", "http://127.0.0.1:%d" % port)
        monkeypatch.setenv("BANTAY_MODEL", "m")
        monkeypatch.setenv("MOCK_LLM", "0")
        monkeypatch.setenv("BANTAY_PRICE_PER_1K_USD", "0.01")
        monkeypatch.setenv("BANTAY_ALLOWED_HOSTS", "127.0.0.1")
        result = execute(RunConfig(data_dir=DATA, runs_dir=str(tmp_path), mock=False,
                                   quiet=True, now=CLOCK))
        assert result["status"] == "failed"  # answered without doing any work
        events = [json.loads(line) for line in
                  open(os.path.join(result["run_dir"], "journal.jsonl"), encoding="utf-8")]
        terminal = [e for e in events if e["type"] == "terminal"][-1]
        assert terminal["data"]["cost_usd"] > 0
    finally:
        server.shutdown()
        server.server_close()


def test_non_loopback_http_is_refused(tmp_path):
    p = Policy({}, str(tmp_path), allowed_hosts=["api.example.com"])
    assert p.host_allowed("http://api.example.com/v1") is False
    assert p.host_allowed("https://api.example.com/v1") is True
    assert p.host_allowed("https://api.example.com:8443/v1") is False
    assert p.host_allowed("https://user:pw@api.example.com/v1") is False
    assert p.host_allowed("https://192.0.2.10/v1") is False  # IP literals are never egress
    assert p.host_allowed("https://127.0.0.1/v1") is False   # loopback must be listed too
    local = Policy({}, str(tmp_path), allowed_hosts=["127.0.0.1"])
    assert local.host_allowed("http://127.0.0.1:5000/v1") is True


# --------------------------------------------------------------------------
# dotenv
# --------------------------------------------------------------------------
def test_dotenv_strips_comments_quotes_export_and_bom(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("bantay_cli", os.path.join(HERE, "bantay.py"))
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    env = tmp_path / ".env"
    env.write_text('\ufeffexport A="one"\nB=two   # trailing\nC=three\n', encoding="utf-8")
    for key in ("A", "B", "C"):
        os.environ.pop(key, None)
    loaded = cli.load_dotenv(str(env))
    assert loaded == 3
    assert os.environ["A"] == "one"
    assert os.environ["B"] == "two"
    assert os.environ["C"] == "three"
