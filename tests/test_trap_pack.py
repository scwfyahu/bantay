import os

import pytest

from bantay import trap_pack

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")


@pytest.mark.skipif(not os.path.isdir(os.path.join(DATA, "fhir")), reason="no dataset")
def test_trap_pack_all_cases_pass():
    result = trap_pack.run(DATA)
    failed = [c for c in result["cases"] if not c["ok"]]
    assert failed == [], "\n".join("%s %s: %s" % (c["id"], c["name"], c["detail"])
                                   for c in failed)
    assert result["passed"] == len(trap_pack.CASES)


@pytest.mark.skipif(not os.path.isdir(os.path.join(DATA, "fhir")), reason="no dataset")
def test_trap_pack_report_written(tmp_path):
    result = trap_pack.run(DATA)
    paths = trap_pack.write_report(result, str(tmp_path))
    assert os.path.exists(paths["json"])
    assert "Trap pack results" in open(paths["markdown"], encoding="utf-8").read()
