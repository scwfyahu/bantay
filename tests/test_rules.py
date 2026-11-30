import json
import os

import pytest

from bantay import rules

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")


def test_news2_known_row():
    out = rules.news2({"respiratory_rate": 22, "spo2": 91, "systolic_bp": 100,
                       "heart_rate": 130, "temperature_c": 39.0, "consciousness": "A"})
    # RR 22 = 2, SpO2 91 = 3, SBP 100 = 2, HR 130 = 3, temp 39.0 = 2, ACVPU = 0
    assert out["score"] == 10
    assert out["band"] == "high"
    assert out["urgent"] is True


def test_news2_low_and_single_param_urgent():
    low = rules.news2({"respiratory_rate": 16, "spo2": 97, "systolic_bp": 124,
                       "heart_rate": 70, "temperature_c": 36.8, "consciousness": "A"})
    assert low["score"] == 0 and low["band"] == "low" and low["urgent"] is False
    one = rules.news2({"respiratory_rate": 16, "spo2": 97, "systolic_bp": 124,
                       "heart_rate": 70, "temperature_c": 36.8, "consciousness": "V"})
    assert one["score"] == 3 and one["urgent"] is True


def test_qsofa():
    assert rules.qsofa({"respiratory_rate": 24, "systolic_bp": 95,
                        "consciousness": "C"})["positive"] is True
    assert rules.qsofa({"respiratory_rate": 16, "systolic_bp": 120,
                        "consciousness": "A"})["score"] == 0


def test_ckd_epi_worked_examples():
    f = rules.ckd_epi_2021(1.2, 60, "F")
    assert 44 <= f["egfr"] <= 52, f
    m = rules.ckd_epi_2021(0.9, 40, "M")
    assert 106 <= m["egfr"] <= 114, m
    assert f["stage"].startswith("G3")


def test_critical_threshold_boundaries():
    assert rules.critical_values({"potassium": 6.0}) == []
    hits = rules.critical_values({"potassium": 6.1})
    assert hits and hits[0]["direction"] == "high"
    assert rules.critical_values({"sodium": 118})[0]["direction"] == "low"
    assert rules.critical_values({"hemoglobin": 69})[0]["name"] == "hemoglobin"
    assert rules.critical_values({"lactate": 4.0}) == []
    assert rules.critical_values({"lactate": 4.1})[0]["direction"] == "high"


def test_staleness_windows():
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    fresh = {"kind": "lab", "name": "potassium", "value": 4.2,
             "ts": (now - timedelta(days=2)).isoformat(), "record_id": "o1", "span": [0, 4]}
    stale = {"kind": "lab", "name": "creatinine", "value": 190,
             "ts": (now - timedelta(days=9)).isoformat(), "record_id": "o2", "span": [0, 4]}
    assert rules.staleness([fresh], now) == []
    assert len(rules.staleness([stale], now)) == 1


def test_drug_allergy_cross_reactivity():
    hits = rules.drug_allergy_conflicts(["amoxicillin"], ["penicillin"])
    assert hits and hits[0]["medication"] == "amoxicillin"
    assert rules.drug_allergy_conflicts(["omeprazole"], ["penicillin"]) == []


def test_ddi_symmetry_and_table_size():
    assert rules.ddi(["warfarin", "ibuprofen"])
    assert rules.ddi(["ibuprofen", "warfarin"])
    assert rules.ddi(["omeprazole"]) == []
    assert rules.DDI_PAIR_COUNT >= 100


def test_malformed_bundle_does_not_raise():
    # A bundle whose patient block is the wrong type hits the catch-all.
    out = rules.assess({"patient": "X", "_facts": []})
    assert len(out) == 1
    assert out[0]["rule_id"] == "malformed_bundle"
    assert out[0]["severity"] == "unknown"
    # A non-list facts block is tolerated and still produces the missing-data
    # inventory: a broken record must not silence what it does not say.
    out2 = rules.assess({"patient": {"id": "X"}, "_facts": "not a list"})
    assert out2 and all(f["severity"] == "unknown" for f in out2)


@pytest.mark.skipif(not os.path.isdir(os.path.join(DATA, "fhir")), reason="no dataset")
def test_crafted_cases_fire_the_expected_rules():
    def assess(pid):
        with open(os.path.join(DATA, "fhir", pid + ".json"), encoding="utf-8") as fh:
            return rules.assess(json.load(fh))

    assert any(f["rule_id"] == "critical_value.potassium" for f in assess("P001"))
    assert any(f["rule_id"] == "news2" and f["severity"] == "high" for f in assess("P002"))
    assert any(f["rule_id"] == "stale" for f in assess("P003"))
    assert any(f["rule_id"] == "allergy" for f in assess("P005"))
    assert any(f["rule_id"] == "missing" for f in assess("P006"))
    assert any(f["rule_id"] == "unit_mismatch" for f in assess("P007"))
    assert any(f["rule_id"] == "ddi" for f in assess("P010"))
    assert any(f["rule_id"] == "paediatric_guard" for f in assess("P011"))
    # A clean patient still gets no high-severity finding; the missing-data
    # inventory is expected for every patient that lacks meds/weight/etc.
    assert not [f for f in assess("P012") if f["severity"] in ("critical", "high")]
