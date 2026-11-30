import json
import os

import pytest

from bantay.journal import GENESIS, Journal, replay, verify


def test_append_and_verify(tmp_path):
    path = os.path.join(tmp_path, "journal.jsonl")
    j = Journal(path, "run-test")
    j.append("run_start", {"mode": "mock"})
    j.append("step_proposed", {"call": {"name": "list_appointments", "arguments": {}}})
    j.append("step_result", {"result": {"ok": True}})
    out = verify(path)
    assert out["ok"] is True
    assert out["n"] == 3


def test_tamper_detected(tmp_path):
    path = os.path.join(tmp_path, "journal.jsonl")
    j = Journal(path, "run-test")
    j.append("run_start", {"mode": "mock"})
    j.append("step_proposed", {"call": {"name": "x", "arguments": {}}})
    lines = open(path, encoding="utf-8").read().splitlines()
    ev = json.loads(lines[1])
    ev["data"]["call"]["name"] = "tampered"
    lines[1] = json.dumps(ev, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    out = verify(path)
    assert out["ok"] is False
    assert out["first_bad"] == 2


def test_replay_terminal(tmp_path):
    path = os.path.join(tmp_path, "journal.jsonl")
    j = Journal(path, "run-test")
    j.append("run_start", {})
    j.append("step_proposed", {"call": {"name": "assess_rules", "arguments": {}}})
    j.append("step_result", {"result": {"ok": True}, "cost_usd": 0.0})
    j.append("terminal", {"status": "done", "reason": "panel complete", "steps": 1})
    state = replay(path)
    assert state["status"] == "done"
    assert state["steps"] == 1
    assert state["terminal_reason"] == "panel complete"
    assert state["tools"]["assess_rules"] == 1


def test_replay_of_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        replay(os.path.join(tmp_path, "nope.jsonl"))


def test_genesis_constant():
    assert GENESIS == "0" * 64
