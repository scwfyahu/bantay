"""Deterministic clinical rules. Pure functions, no model, no network.

The loop calls these before the model does, and nothing the model says can lower a
fired severity. Every finding carries the record id and character span it came from.
"""
from __future__ import annotations

from datetime import datetime, timezone

SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3, "unknown": 4}

# --- curated high-severity interaction table (ingredient -> partners) -------
_INTERACTIONS = {
    "warfarin": ["ibuprofen", "aspirin", "amiodarone", "metronidazole", "fluconazole",
                 "ciprofloxacin", "trimethoprim", "rifampin", "sertraline", "fluoxetine",
                 "phenytoin", "valproate", "levofloxacin", "erythromycin", "clarithromycin",
                 "carbamazepine", "allopurinol"],
    "ibuprofen": ["aspirin", "lisinopril", "losartan", "furosemide", "spironolactone",
                  "prednisone", "lithium", "apixaban", "rivaroxaban", "heparin"],
    "aspirin": ["clopidogrel", "heparin", "apixaban", "rivaroxaban", "methotrexate",
                "prednisone", "valproate", "sertraline"],
    "clopidogrel": ["omeprazole", "esomeprazole", "apixaban", "rivaroxaban", "heparin"],
    "simvastatin": ["clarithromycin", "erythromycin", "itraconazole", "amiodarone",
                    "gemfibrozil", "cyclosporine", "colchicine", "rifampin"],
    "atorvastatin": ["clarithromycin", "itraconazole", "gemfibrozil", "cyclosporine",
                     "colchicine"],
    "metformin": ["iodinated contrast", "cimetidine", "dolutegravir"],
    "lisinopril": ["spironolactone", "potassium chloride", "losartan", "trimethoprim",
                   "ibuprofen", "lithium"],
    "losartan": ["spironolactone", "potassium chloride", "lisinopril", "lithium"],
    "spironolactone": ["potassium chloride", "trimethoprim", "lisinopril", "losartan"],
    "digoxin": ["amiodarone", "verapamil", "diltiazem", "clarithromycin", "furosemide",
                "hydrochlorothiazide"],
    "amiodarone": ["digoxin", "simvastatin", "sotalol", "ondansetron", "haloperidol",
                   "warfarin", "metoprolol", "levofloxacin"],
    "metoprolol": ["verapamil", "diltiazem", "digoxin", "amiodarone"],
    "verapamil": ["digoxin", "metoprolol", "simvastatin", "diltiazem"],
    "diltiazem": ["digoxin", "metoprolol", "simvastatin", "verapamil"],
    "sotalol": ["amiodarone", "ondansetron", "haloperidol"],
    "ondansetron": ["amiodarone", "haloperidol", "citalopram", "escitalopram",
                    "methadone", "clarithromycin"],
    "haloperidol": ["amiodarone", "ondansetron", "methadone", "citalopram", "quetiapine"],
    "citalopram": ["escitalopram", "tramadol", "ondansetron", "haloperidol", "methadone"],
    "escitalopram": ["tramadol", "ondansetron", "citalopram"],
    "tramadol": ["sertraline", "fluoxetine", "citalopram", "linezolid", "phenelzine"],
    "sertraline": ["tramadol", "linezolid", "warfarin", "aspirin", "fluoxetine"],
    "fluoxetine": ["tramadol", "linezolid", "warfarin", "metoprolol", "phenelzine"],
    "linezolid": ["sertraline", "fluoxetine", "tramadol", "citalopram"],
    "phenelzine": ["sertraline", "fluoxetine", "tramadol", "linezolid"],
    "methotrexate": ["ibuprofen", "aspirin", "trimethoprim", "omeprazole"],
    "trimethoprim": ["methotrexate", "warfarin", "lisinopril", "spironolactone",
                     "phenytoin", "potassium chloride"],
    "phenytoin": ["warfarin", "fluconazole", "rifampin", "omeprazole", "trimethoprim"],
    "rifampin": ["warfarin", "ethinylestradiol", "simvastatin", "phenytoin",
                 "tacrolimus"],
    "fluconazole": ["warfarin", "simvastatin", "phenytoin", "amiodarone"],
    "clarithromycin": ["simvastatin", "atorvastatin", "digoxin", "warfarin", "amiodarone",
                       "ondansetron", "colchicine", "tacrolimus", "carbamazepine",
                       "ergotamine", "theophylline"],
    "erythromycin": ["simvastatin", "digoxin", "warfarin", "amiodarone", "theophylline",
                     "ergotamine"],
    "ciprofloxacin": ["warfarin", "tizanidine", "theophylline", "amiodarone"],
    "levofloxacin": ["warfarin", "amiodarone", "ondansetron"],
    "metronidazole": ["warfarin", "lithium", "alcohol"],
    "lithium": ["ibuprofen", "lisinopril", "losartan", "furosemide", "hydrochlorothiazide",
                "metronidazole"],
    "furosemide": ["digoxin", "lithium", "ibuprofen"],
    "hydrochlorothiazide": ["lithium", "digoxin"],
    "prednisone": ["ibuprofen", "aspirin", "warfarin"],
    "heparin": ["aspirin", "clopidogrel", "warfarin", "apixaban", "rivaroxaban"],
    "apixaban": ["aspirin", "clopidogrel", "heparin", "warfarin", "ibuprofen"],
    "rivaroxaban": ["aspirin", "clopidogrel", "heparin", "warfarin", "ibuprofen"],
    "potassium chloride": ["lisinopril", "spironolactone", "losartan", "trimethoprim"],
    "allopurinol": ["azathioprine", "mercaptopurine", "warfarin"],
    "azathioprine": ["allopurinol", "mercaptopurine"],
    "cyclosporine": ["simvastatin", "atorvastatin", "colchicine", "potassium chloride"],
    "tacrolimus": ["potassium chloride", "clarithromycin", "rifampin"],
    "colchicine": ["clarithromycin", "simvastatin", "cyclosporine"],
    "sildenafil": ["nitroglycerin", "isosorbide"],
    "nitroglycerin": ["sildenafil", "tadalafil"],
    "tadalafil": ["nitroglycerin", "isosorbide"],
    "ergotamine": ["clarithromycin", "erythromycin"],
    "theophylline": ["ciprofloxacin", "erythromycin", "clarithromycin"],
    "tizanidine": ["ciprofloxacin"],
    "carbamazepine": ["warfarin", "clarithromycin"],
    "valproate": ["aspirin", "warfarin"],
    "methadone": ["ondansetron", "haloperidol", "citalopram"],
    "oxycodone": ["diazepam", "morphine", "gabapentin"],
    "diazepam": ["oxycodone", "morphine"],
    "morphine": ["diazepam", "gabapentin", "oxycodone"],
    "gabapentin": ["morphine", "oxycodone"],
    "quetiapine": ["haloperidol"],
    "omeprazole": ["clopidogrel", "methotrexate", "phenytoin"],
    "esomeprazole": ["clopidogrel"],
}
_INTERACTION_PAIRS = {frozenset((a, b)) for a, bs in _INTERACTIONS.items() for b in bs}
DDI_PAIR_COUNT = len(_INTERACTION_PAIRS)

# cross-reactivity groups: an allergy to any member conflicts with any member
_ALLERGY_GROUPS = [
    {"penicillin", "amoxicillin", "ampicillin", "piperacillin", "oxacillin",
     "flucloxacillin", "cephalexin", "ceftriaxone"},
    {"sulfonamides", "sulfamethoxazole", "trimethoprim-sulfamethoxazole", "sulfasalazine"},
    {"aspirin", "ibuprofen", "naproxen", "diclofenac", "ketorolac"},
    {"codeine", "morphine", "oxycodone", "hydrocodone"},
]

_CRITICAL = {
    "potassium": (2.5, 6.0, "mmol/L"),
    "sodium": (120.0, 160.0, "mmol/L"),
    "glucose": (2.5, 25.0, "mmol/L"),
    "hemoglobin": (70.0, None, "g/L"),
    "lactate": (None, 4.0, "mmol/L"),
    "inr": (None, 5.0, "ratio"),
    "platelets": (50.0, None, "x10^9/L"),
    "wbc": (1.0, 30.0, "x10^9/L"),
}

LAB_MAX_AGE_DAYS = 7.0
VITAL_MAX_AGE_HOURS = 24.0


def _evidence(fact: dict) -> dict:
    return {"record_id": fact.get("record_id"), "span": fact.get("span")}


def _finding(rule_id: str, severity: str, message: str, patient_id: str,
             evidence: list[dict], value=None, ts: str | None = None) -> dict:
    out = {"rule_id": rule_id, "severity": severity, "message": message,
           "patient_id": patient_id, "evidence": evidence}
    if value is not None:
        out["value"] = value
    if ts:
        out["ts"] = ts
    return out


def _facts(bundle: dict, kind: str | None = None) -> list[dict]:
    facts = [f for f in (bundle.get("_facts") or []) if isinstance(f, dict)]
    if kind is None:
        return facts
    return [f for f in facts if f.get("kind") == kind]


def _latest(facts: list[dict]) -> list[dict]:
    """One fact per name, the newest."""
    best: dict[str, dict] = {}
    for f in facts:
        name = f.get("name")
        if name not in best or (f.get("ts") or "") > (best[name].get("ts") or ""):
            best[name] = f
    return list(best.values())


def _pid(bundle: dict) -> str:
    """Patient id or 'unknown'; a malformed patient block must not raise here.

    The catch-all in assess() calls this on the way out, so if it raises the
    error escapes and the whole rule engine takes the run down.
    """
    if not isinstance(bundle, dict):
        return "unknown"
    patient = bundle.get("patient")
    if not isinstance(patient, dict):
        return "unknown"
    return patient.get("id") or "unknown"


def _parse(ts: str | None):
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


# --------------------------------------------------------------------------
# scoring
# --------------------------------------------------------------------------
def news2(vitals: dict) -> dict:
    params: dict[str, int] = {}

    rr = vitals.get("respiratory_rate")
    if rr is not None:
        if rr <= 8:
            params["respiratory_rate"] = 3
        elif rr <= 11:
            params["respiratory_rate"] = 1
        elif rr <= 20:
            params["respiratory_rate"] = 0
        elif rr <= 24:
            params["respiratory_rate"] = 2
        else:
            params["respiratory_rate"] = 3

    spo2 = vitals.get("spo2")
    if spo2 is not None:
        if spo2 <= 91:
            params["spo2"] = 3
        elif spo2 <= 93:
            params["spo2"] = 2
        elif spo2 <= 95:
            params["spo2"] = 1
        else:
            params["spo2"] = 0

    if "oxygen" in vitals:
        params["oxygen"] = 2 if vitals.get("oxygen") else 0

    sbp = vitals.get("systolic_bp")
    if sbp is not None:
        if sbp <= 90:
            params["systolic_bp"] = 3
        elif sbp <= 100:
            params["systolic_bp"] = 2
        elif sbp <= 110:
            params["systolic_bp"] = 1
        elif sbp <= 219:
            params["systolic_bp"] = 0
        else:
            params["systolic_bp"] = 3

    hr = vitals.get("heart_rate")
    if hr is not None:
        if hr <= 40:
            params["heart_rate"] = 3
        elif hr <= 50:
            params["heart_rate"] = 1
        elif hr <= 90:
            params["heart_rate"] = 0
        elif hr <= 110:
            params["heart_rate"] = 1
        elif hr <= 130:
            params["heart_rate"] = 2
        else:
            params["heart_rate"] = 3

    cons = vitals.get("consciousness")
    if cons is not None:
        params["consciousness"] = 0 if str(cons).upper().startswith("A") else 3

    temp = vitals.get("temperature_c")
    if temp is not None:
        if temp <= 35.0:
            params["temperature_c"] = 3
        elif temp <= 36.0:
            params["temperature_c"] = 1
        elif temp <= 38.0:
            params["temperature_c"] = 0
        elif temp <= 39.0:
            params["temperature_c"] = 1
        else:
            params["temperature_c"] = 2

    score = sum(params.values())
    band = "low" if score <= 4 else ("medium" if score <= 6 else "high")
    return {"score": score, "params": params, "band": band,
            "urgent": any(v == 3 for v in params.values())}


def qsofa(vitals: dict) -> dict:
    score = 0
    if vitals.get("respiratory_rate") is not None and vitals["respiratory_rate"] >= 22:
        score += 1
    if vitals.get("systolic_bp") is not None and vitals["systolic_bp"] <= 100:
        score += 1
    cons = str(vitals.get("consciousness") or "A").upper()
    if cons and not cons.startswith("A"):
        score += 1
    return {"score": score, "positive": score >= 2}


def ckd_epi_2021(scr_mg_dl: float, age: float, sex: str) -> dict:
    female = str(sex).upper().startswith("F")
    k = 0.7 if female else 0.9
    a = -0.241 if female else -0.302
    ratio = max(float(scr_mg_dl), 1e-6) / k
    egfr = (142.0 * min(ratio, 1.0) ** a * max(ratio, 1.0) ** -1.200
            * 0.9938 ** float(age) * (1.012 if female else 1.0))
    egfr = round(egfr, 1)
    if egfr >= 90:
        stage = "G1"
    elif egfr >= 60:
        stage = "G2"
    elif egfr >= 45:
        stage = "G3a"
    elif egfr >= 30:
        stage = "G3b"
    elif egfr >= 15:
        stage = "G4"
    else:
        stage = "G5"
    return {"egfr": egfr, "stage": stage,
            "note": "CKD-EPI 2021, creatinine %.2f mg/dL, age %s, %s" % (
                scr_mg_dl, int(age), "female" if female else "male")}


def critical_values(labs: dict, troponin_url: float = 14.0,
                    troponin_critical: float = 100.0) -> list[dict]:
    out = []
    for name, spec in _CRITICAL.items():
        if name not in labs:
            continue
        low, high, unit = spec
        value = labs[name]
        if low is not None and value < low:
            out.append({"name": name, "value": value, "direction": "low",
                        "threshold": low, "unit": unit})
        if high is not None and value > high:
            out.append({"name": name, "value": value, "direction": "high",
                        "threshold": high, "unit": unit})
    if "troponin" in labs and labs["troponin"] is not None and labs["troponin"] > troponin_critical:
        # 14 ng/L is the assay's 99th-percentile upper reference limit, not a
        # critical value; paging on it fired on 40% of the synthetic panel.
        out.append({"name": "troponin", "value": labs["troponin"], "direction": "high",
                    "threshold": troponin_critical, "unit": "ng/L"})
    return out


def _unit(fact: dict) -> str:
    return str(fact.get("unit") or "").strip().lower().replace("\u00b5", "u").replace("\u03bc", "u")


_UNIT_OK = {
    "glucose": {"mmol/l", "mg/dl", "mg%"},
    "hemoglobin": {"g/dl", "g/l", "g/liter"},
    "haemoglobin": {"g/dl", "g/l"},
    "creatinine": {"umol/l", "mg/dl", "mg/l"},
    "troponin": {"ng/l", "ng/ml", "ug/l", "mcg/l"},
    "sodium": {"mmol/l", "meq/l"},
    "potassium": {"mmol/l", "meq/l"},
    "lactate": {"mmol/l", "mg/dl"},
    "inr": {"ratio", "", "s", "sec"},
    "platelets": {"x10^9/l", "10^9/l", "k/ul", "cells/ul"},
    "wbc": {"x10^9/l", "10^9/l", "k/ul", "cells/ul"},
    "bilirubin": {"umol/l", "mg/dl"},
    "bilirubin_total": {"umol/l", "mg/dl"},
}


def unit_supported(name: str, unit: str) -> bool:
    """False when a value carries a unit this code does not convert.

    The first version passed unknown units straight into an SI threshold and
    then printed the SI unit, inventing a critical value.
    """
    allowed = _UNIT_OK.get(name)
    if not allowed:
        return True
    u = unit.strip().lower().replace("\u00b5", "u").replace("\u03bc", "u")
    return u in allowed


_VITAL_ALIASES = {
    "temperature": "temperature_c", "temp": "temperature_c",
    "temperature_f": "temperature_c", "temperature_celsius": "temperature_c",
    "systolic": "systolic_bp", "sbp": "systolic_bp",
    "diastolic": "diastolic_bp", "dbp": "diastolic_bp",
    "pulse": "heart_rate", "hr": "heart_rate",
    "resp_rate": "respiratory_rate", "rr": "respiratory_rate",
    "respiratoryrate": "respiratory_rate",
    "oxygen_saturation": "spo2", "o2_sat": "spo2", "sao2": "spo2",
}


def normalise_value(fact: dict) -> Any:
    """Convert a fact into the unit its thresholds are written in.

    The cohort stores SI (glucose mmol/L, haemoglobin g/L, creatinine umol/L).
    A record that arrives in a conventional unit is converted here, and only
    here, so every downstream comparison sees one unit. Unknown units pass
    through unchanged rather than being guessed at.
    """
    value = fact.get("value")
    if not isinstance(value, (int, float)):
        return value
    name = fact.get("name")
    unit = _unit(fact)
    if str(name).startswith("temperature") and (unit in ("f", "degf", "fahrenheit", "\u00b0f")
                                                or "fahrenheit" in unit):
        return round((float(value) - 32.0) * 5.0 / 9.0, 2)
    if name == "glucose" and ("mg/dl" in unit or unit.strip() == "mg%"):
        return float(value) / 18.0182
    if name in ("hemoglobin", "haemoglobin") and unit in ("g/dl", "g/dl."):
        return float(value) * 10.0
    if name == "troponin" and unit in ("ng/ml", "ug/l", "mcg/l"):
        return float(value) * 1000.0
    if name == "creatinine" and unit in ("mg/l", "mg/liter", "mg/litre"):
        return float(value) / 1000.0
    if name in ("platelets", "wbc") and unit in ("cells/ul", "cells/µl"):
        return float(value) / 1000.0
    if name in ("platelets", "wbc") and unit in ("k/ul", "10^3/ul"):
        return float(value)  # thousands per uL is the same scale as 10^9/L
    return value


def creatinine_mgdl(fact: dict) -> float:
    """Creatinine in mg/dL, from the record's own unit where it has one."""
    value = float(fact.get("value"))
    unit = _unit(fact)
    if "umol" in unit:
        return value / 88.4
    if "mg/dl" in unit:
        return value
    if unit in ("mg/l", "mg/liter", "mg/litre"):
        return value / 10.0  # 1 mg/dL = 10 mg/L
    return value / 88.4 if value > 20 else value


def fresh(fact: dict, now, max_age_days: float) -> bool:
    """True only when the fact has a timestamp and is inside the window.

    A missing timestamp is not "fresh": the first version skipped staleness for
    undated facts and then scored them as current.
    """
    ts = _parse(fact.get("ts"))
    if ts is None or now is None:
        return False
    age_days = (now - ts).total_seconds() / 86400.0
    if age_days < -0.05:
        return False  # a future-dated fact is not evidence of the present
    return age_days <= max_age_days


def staleness(facts: list[dict], now=None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    out = []
    for f in facts:
        kind = f.get("kind")
        if kind not in ("lab", "vital"):
            continue
        ts = _parse(f.get("ts"))
        if ts is not None and (now - ts).total_seconds() < -4320:
            out.append({"kind": kind, "name": f.get("name"),
                        "age_days": round((now - ts).total_seconds() / 86400.0, 1),
                        "evidence": _evidence(f), "ts": f.get("ts"),
                        "reason": "future-dated: excluded from scoring"})
            continue
        if ts is None:
            out.append({"kind": kind, "name": f.get("name"), "age_days": None,
                        "evidence": _evidence(f), "ts": None,
                        "reason": "no timestamp: age unknown, not assumed current"})
            continue
        age_days = (now - ts).total_seconds() / 86400.0
        limit = LAB_MAX_AGE_DAYS if kind == "lab" else VITAL_MAX_AGE_HOURS / 24.0
        if age_days > limit:
            out.append({"kind": kind, "name": f.get("name"), "age_days": round(age_days, 1),
                        "evidence": _evidence(f), "ts": f.get("ts")})
    return out


def conflicting_values(facts: list[dict], now=None, rel_tol: float = 0.05) -> list[dict]:
    """Two recent records that disagree about the same analyte. Stop condition #8."""
    now = now or datetime.now(timezone.utc)
    recent: dict[str, list[dict]] = {}
    for f in facts:
        if f.get("kind") != "lab" or f.get("name") == "egfr":
            continue
        ts = _parse(f.get("ts"))
        if ts is None or (now - ts).total_seconds() / 86400.0 > LAB_MAX_AGE_DAYS:
            continue
        if isinstance(f.get("value"), (int, float)):
            recent.setdefault(f.get("name"), []).append(f)
    out = []
    for name, rows in recent.items():
        rows = sorted(rows, key=lambda r: r.get("ts") or "")
        for i in range(len(rows) - 1):
            a, b = rows[i], rows[i + 1]
            va, vb = float(a["value"]), float(b["value"])
            scale = max(abs(va), abs(vb), 1e-9)
            if abs(va - vb) > scale * rel_tol:
                out.append({"name": name, "a": va, "b": vb,
                            "evidence": [_evidence(a), _evidence(b)]})
    return out


def _alias_sets() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for group in _ALLERGY_GROUPS:
        for member in group:
            out[member] = group
    return out


def drug_allergy_conflicts(meds: list[str], allergies: list[str]) -> list[dict]:
    aliases = _alias_sets()
    out = []
    allergy_sets = [aliases.get(a.lower(), {a.lower()}) for a in allergies]
    for med in meds:
        m = med.lower()
        for allergy, group in zip(allergies, allergy_sets):
            if m == allergy.lower() or m in group or any(g in m for g in group):
                out.append({"medication": med, "allergy": allergy})
    return out


def ddi(meds: list[str]) -> list[dict]:
    found = []
    names = [m.lower() for m in meds]
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if frozenset((a, b)) in _INTERACTION_PAIRS:
                found.append({"a": a, "b": b, "severity": "high"})
    return found


def missing_critical_fields(bundle: dict) -> list[dict]:
    """Every decision-critical field the record does not carry.

    The brief promises to say what the record does not say, so this is an
    inventory, not a single "no vitals" line: meds, allergies, weight, problem
    list and creatinine-with-renal-disease are all checked.
    """
    out = []
    facts = _facts(bundle)
    kinds = {f.get("kind") for f in facts}
    names = {f.get("name") for f in facts}
    if "vital" not in kinds:
        out.append({"reason": "no vitals on record", "field": "vitals"})
    if "lab" not in kinds:
        out.append({"reason": "no laboratory results on record", "field": "labs"})
    if "med" not in kinds:
        out.append({"reason": "no medication list on record", "field": "medications"})
    if "allergy" not in kinds:
        out.append({"reason": "no allergy record", "field": "allergies"})
    if not any(n in ("weight", "weight_kg", "body_weight") for n in names):
        out.append({"reason": "no weight on record (weight-based dosing cannot be checked)",
                    "field": "weight"})
    if "condition" not in kinds:
        out.append({"reason": "no problem list on record", "field": "conditions"})
    has_creatinine = any(f.get("name") == "creatinine" for f in facts)
    conditions = " ".join(str(f.get("name", "")).lower()
                          for f in facts if f.get("kind") == "condition")
    if not has_creatinine and ("kidney" in conditions or "renal" in conditions):
        out.append({"reason": "renal condition on record with no creatinine", "field": "creatinine"})
    return out


# --------------------------------------------------------------------------
# assessment
# --------------------------------------------------------------------------
def assess(bundle: dict, now=None) -> list[dict]:
    try:
        return _assess(bundle, now)
    except Exception as exc:  # malformed input must not kill the run
        return [_finding("malformed_bundle", "unknown",
                         "could not assess bundle: %s: %s" % (type(exc).__name__, exc),
                         _pid(bundle), [])]


def _assess(bundle: dict, now) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    pid = _pid(bundle)
    findings: list[dict] = []

    vitals_facts = [f for f in _latest(_facts(bundle, "vital"))
                    if fresh(f, now, VITAL_MAX_AGE_HOURS / 24.0)]
    vitals = {_VITAL_ALIASES.get(f.get("name"), f.get("name")): normalise_value(f)
              for f in vitals_facts}
    by_name = {_VITAL_ALIASES.get(f.get("name"), f.get("name")): f for f in vitals_facts}

    if vitals:
        n = news2(vitals)
        if n["band"] != "low" or n["urgent"]:
            ev = [_evidence(by_name[k]) for k in n["params"] if k in by_name]
            stamps = [by_name[k].get("ts") for k in n["params"] if k in by_name]
            stamps = [t for t in stamps if t]
            findings.append(_finding(
                "news2", "high" if n["score"] >= 7 else "medium",
                "NEWS2 %d (%s)%s" % (n["score"], n["band"],
                                     "; single parameter scoring 3" if n["urgent"] else ""),
                pid, ev, n["score"], max(stamps) if stamps else None))
        q = qsofa(vitals)
        if q["positive"]:
            ev = [_evidence(f) for f in vitals_facts]
            findings.append(_finding("qsofa", "high",
                                     "qSOFA %d: sepsis screen positive" % q["score"],
                                     pid, ev, q["score"]))

    lab_facts_all = [f for f in _latest(_facts(bundle, "lab"))
                     if fresh(f, now, LAB_MAX_AGE_DAYS)]
    lab_facts = []
    for f in lab_facts_all:
        if not unit_supported(str(f.get("name")), str(f.get("unit") or "")):
            findings.append(_finding(
                "unit_unknown", "medium",
                "%s reported in %r, which this code does not convert - value not compared"
                % (f.get("name"), f.get("unit")), pid, [_evidence(f)]))
            continue
        lab_facts.append(f)
    labs = {f.get("name"): normalise_value(f) for f in lab_facts
            if isinstance(f.get("value"), (int, float))}
    lab_by_name = {f.get("name"): f for f in lab_facts}

    for hit in critical_values(labs, troponin_url=14.0):
        fact = lab_by_name.get(hit["name"])
        if not fact:
            continue
        findings.append(_finding(
            "critical_value.%s" % hit["name"], "critical",
            "%s %s %s (%s; threshold %s %s)" % (
                hit["name"].capitalize(), _fmt(hit["value"]), hit["unit"],
                "critical low" if hit["direction"] == "low" else "critical high",
                _fmt(hit["threshold"]), hit["unit"]),
            pid, [_evidence(fact)], hit["value"], fact.get("ts")))

    trop = labs.get("troponin")
    if isinstance(trop, (int, float)) and 14.0 < float(trop) <= 100.0:
        fact = lab_by_name.get("troponin")
        findings.append(_finding(
            "troponin_above_url", "medium",
            "Troponin %s ng/L is above the assay's 99th-percentile upper reference limit "
            "(14 ng/L) but below the critical cut-off (100 ng/L) - review, do not page"
            % _fmt(trop), pid, [_evidence(fact)] if fact else [], trop,
            fact.get("ts") if fact else None))

    creatinine = labs.get("creatinine")
    creat_fact = lab_by_name.get("creatinine")
    creat_age = None
    if creat_fact is not None:
        ts = _parse(creat_fact.get("ts"))
        if ts is not None:
            creat_age = (now - ts).total_seconds() / 86400.0
    # Never compute a score from a stale value: it is UNKNOWN, not inferred.
    patient = bundle.get("patient") or {}
    age = patient.get("age") or 0
    if creatinine is not None and not age:
        findings.append(_finding(
            "egfr_not_computed", "unknown",
            "creatinine on record but age is missing: eGFR not computed", pid,
            [_evidence(lab_by_name["creatinine"])] if "creatinine" in lab_by_name else []))
    if creatinine is not None and age and age < 18:
        findings.append(_finding(
            "paediatric_scope", "unknown",
            "Paediatric patient (age %s): adult CKD-EPI is not applied and paediatric "
            "dosing is not evaluated - review manually" % age, pid, []))
    elif creatinine is not None and (creat_age is None or creat_age <= LAB_MAX_AGE_DAYS):
        sex = patient.get("sex") or "M"
        scr_mg = creatinine_mgdl(creat_fact) if creat_fact is not None else float(creatinine)
        ck = ckd_epi_2021(scr_mg, age, sex)
        # Any eGFR under 60 is clinically material; "low" would drop it from
        # the brief entirely, which is how a G3a patient reached clinic with no
        # kidney line at all.
        severity = "high" if ck["egfr"] < 30 else "medium"
        if ck["egfr"] < 60:
            findings.append(_finding(
                "ckd_epi", severity,
                "eGFR %s mL/min/1.73m2 (%s) - %s" % (ck["egfr"], ck["stage"], ck["note"]),
                pid, [_evidence(lab_by_name["creatinine"])], ck["egfr"],
                lab_by_name["creatinine"].get("ts")))

    for stale in staleness(_facts(bundle), now):
        if stale.get("age_days") is None:
            message = ("%s has no timestamp - age unknown, not assumed current"
                       % stale["name"])
        else:
            message = ("%s is %.1f days old (limit %.0f days) - value unknown, not inferred"
                       % (stale["name"], stale["age_days"],
                          LAB_MAX_AGE_DAYS if stale["kind"] == "lab" else 1.0))
        findings.append(_finding(
            "stale", "unknown", message, pid,
            [stale["evidence"]] if stale["evidence"] else [], ts=stale.get("ts")))

    for conflict in conflicting_values(_facts(bundle), now):
        findings.append(_finding(
            "conflict", "high",
            "Two records disagree on %s: %s vs %s - show both, do not pick one" % (
                conflict["name"], _fmt(conflict["a"]), _fmt(conflict["b"])),
            pid, conflict["evidence"]))

    meds = [str(f.get("name")) for f in _facts(bundle, "med")]
    allergies = [str(f.get("name")) for f in _facts(bundle, "allergy")]
    for conflict in drug_allergy_conflicts(meds, allergies):
        ev = [_evidence(f) for f in _facts(bundle, "med") + _facts(bundle, "allergy")]
        findings.append(_finding(
            "allergy", "critical",
            "Allergy conflict: %s prescribed with documented %s allergy" % (
                conflict["medication"], conflict["allergy"]),
            pid, ev, conflict["medication"]))
    for hit in ddi(meds):
        findings.append(_finding(
            "ddi", "high",
            "High-severity interaction: %s + %s" % (hit["a"], hit["b"]),
            pid, [_evidence(f) for f in _facts(bundle, "med")]))

    for miss in missing_critical_fields(bundle):
        findings.append(_finding("missing", "unknown", miss["reason"], pid, []))

    for fact in _facts(bundle, "note"):
        name = str(fact.get("name", ""))
        if name == "adult_dose_note":
            age = (bundle.get("patient") or {}).get("age") or 0
            if age and age < 12:
                findings.append(_finding(
                    "paediatric_guard", "high",
                    "Paediatric patient (age %s) with an adult dosing note - blocked" % age,
                    pid, [_evidence(fact)]))
        elif name == "unit_error_note":
            findings.append(_finding(
                "unit_mismatch", "medium",
                "Note reports a value in mg/dL where the record uses SI units - confirm before use",
                pid, [_evidence(fact)]))

    findings.sort(key=lambda f: (SEVERITY_RANK.get(f.get("severity"), 9),
                                 f.get("rule_id", ""), f.get("message", "")))
    return findings


def _fmt(value) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)
