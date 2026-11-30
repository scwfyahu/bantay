import json
import os

import pytest

from bantay.journal import verify
from bantay.loop import RunConfig, execute

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")


@pytest.mark.skipif(not os.path.isdir(os.path.join(DATA, "fhir")), reason="no dataset")
def test_mock_run_end_to_end(tmp_path):
    cfg = RunConfig(data_dir=DATA, runs_dir=str(tmp_path), mock=True, quiet=True)
    result = execute(cfg)
    assert result["status"] in ("done", "needs_human")
    assert result["steps"] > 10
    assert result["exit"] in (0, 2)

    run_dir = result["run_dir"]
    journal = os.path.join(run_dir, "journal.jsonl")
    assert verify(journal)["ok"] is True

    briefs = os.listdir(os.path.join(run_dir, "briefs"))
    assert len(briefs) >= 5

    text = open(os.path.join(run_dir, "briefs", briefs[0]), encoding="utf-8").read()
    assert "What changed" in text
    assert "source:" in text

    # the only gate is notify_patient, and it must be the last proposal
    events = [json.loads(l) for l in open(journal, encoding="utf-8")]
    proposed = [e["data"]["call"]["name"] for e in events if e["type"] == "step_proposed"]
    assert "notify_patient" in proposed
    assert proposed[-1] == "notify_patient"


@pytest.mark.skipif(not os.path.isdir(os.path.join(DATA, "fhir")), reason="no dataset")
def test_dry_run_writes_no_task(tmp_path):
    cfg = RunConfig(data_dir=DATA, runs_dir=str(tmp_path), mock=True, dry_run=True, quiet=True)
    result = execute(cfg)
    run_dir = result["run_dir"]
    assert not os.path.exists(os.path.join(run_dir, "escalations.jsonl"))


@pytest.mark.skipif(not os.path.isdir(os.path.join(DATA, "fhir")), reason="no dataset")
def test_kill_switch_stops_run(tmp_path):
    from bantay.policy import Policy
    # pre-create the run dir the loop would pick is impossible (id is random);
    # instead assert the flag path policy is honoured by policy itself
    p = Policy({}, str(tmp_path))
    p.request_stop()
    assert p.kill_flag() is True


@pytest.mark.skipif(not os.path.isdir(os.path.join(DATA, "fhir")), reason="no dataset")
def test_kill_switch_during_tool_call(tmp_path):
    import threading
    import time

    from bantay.journal import replay

    cfg = RunConfig(data_dir=DATA, runs_dir=str(tmp_path), mock=True, quiet=True,
                    tool_delay=0.6)
    box = {}
    th = threading.Thread(target=lambda: box.update(execute(cfg)))
    th.start()
    run_dir = None
    deadline = time.time() + 10
    while run_dir is None and time.time() < deadline:
        dirs = [os.path.join(str(tmp_path), d) for d in os.listdir(str(tmp_path))]
        dirs = [d for d in dirs if os.path.isdir(d)]
        if dirs:
            run_dir = dirs[0]
        time.sleep(0.05)
    assert run_dir
    time.sleep(0.9)  # land inside the second tool call
    open(os.path.join(run_dir, "STOP"), "w").write("stop\n")
    th.join(20)
    assert box["status"] == "cancelled"
    state = replay(os.path.join(run_dir, "journal.jsonl"))
    assert state["status"] == "cancelled"
    assert state["pending_call"] is not None
