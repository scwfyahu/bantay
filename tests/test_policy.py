import os

from bantay.policy import HIGH, IRREVERSIBLE, MEDIUM, READ, Policy

RISKS = {"read_tool": READ, "medium_tool": MEDIUM, "high_tool": HIGH, "gate": IRREVERSIBLE}


def make(tmp_path, dry_run=False, hosts=None):
    return Policy(RISKS, str(tmp_path), dry_run=dry_run, allowed_hosts=hosts or [])


def test_risk_ordering_and_gate(tmp_path):
    p = make(tmp_path)
    assert p.decide({"name": "read_tool"})[0] == "allow"
    assert p.decide({"name": "high_tool"})[0] == "allow"
    assert p.decide({"name": "gate"})[0] == "needs_human"
    assert p.decide({"name": "nope"})[0] == "reject"
    assert p.is_irreversible("gate") is True


def test_dry_run_defers_every_write(tmp_path):
    p = make(tmp_path, dry_run=True)
    assert p.decide({"name": "read_tool"})[0] == "allow"
    assert p.decide({"name": "medium_tool"})[0] == "dry_run"
    assert p.decide({"name": "high_tool"})[0] == "dry_run"
    assert p.decide({"name": "gate"})[0] == "needs_human"


def test_kill_switch(tmp_path):
    p = make(tmp_path)
    assert p.kill_flag() is False
    p.request_stop()
    assert p.kill_flag() is True
    assert os.path.exists(os.path.join(str(tmp_path), "STOP"))


def test_dosing_block():
    p = Policy(RISKS, "/tmp")
    assert p.dosing_hits("Give 500 mg amoxicillin") != []
    assert p.dosing_hits("Take 2 units of insulin") != []
    assert p.dosing_hits("start titrating") != []
    assert p.dosing_hits("Stop taking your metformin") != []
    assert p.dosing_hits("Potassium is high; the clinician will review") == []


def test_egress_allowlist():
    p = Policy(RISKS, "/tmp", allowed_hosts=["api.example.com"])
    assert p.host_allowed("https://api.example.com/v1/chat") is True
    assert p.host_allowed("https://evil.example.net/") is False
    assert p.host_allowed("not a url") is False
