"""Tool registry: one verb per tool, JSON-Schema validation at the executor.

An unknown tool or a bad argument set never raises into the loop; it returns a
typed error the model can read and retry against.
"""
from __future__ import annotations

import glob
import hashlib
import json
import math
import os
import re
import contextlib
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from .policy import HIGH, IRREVERSIBLE, READ, MEDIUM, Policy

PATIENT_ID_RE = re.compile(r"P[0-9]{3,6}")


def _write_guard(ctx):
    """Serialise the commit section with cancellation, when a context provides one."""
    lock = getattr(ctx, "write_lock", None)
    return lock if lock is not None else contextlib.nullcontext()


def _write_private(path: str, text: str) -> None:
    """Write clinical artefacts owner-only: 0600, directory 0700 where we own it."""
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    except OSError:
        pass
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _cancelled(ctx) -> bool:
    """True when the kill switch fired, for Context-shaped test doubles too."""
    fn = getattr(ctx, "cancelled", None)
    return bool(fn()) if callable(fn) else False
PID_SCHEMA = {"type": "string", "pattern": r"P[0-9]{3,6}"}


# --------------------------------------------------------------------------
# minimal JSON-Schema subset
# --------------------------------------------------------------------------
def validate_args(schema: dict, value: Any, path: str = "$") -> list[str]:
    errors: list[str] = []
    t = schema.get("type")
    if t == "object":
        if not isinstance(value, dict):
            return ["%s: expected object" % path]
        props = schema.get("properties", {})
        for req in schema.get("required", []):
            if req not in value:
                errors.append("%s: missing required %s" % (path, req))
        for key, sub in props.items():
            if key in value:
                errors.extend(validate_args(sub, value[key], "%s.%s" % (path, key)))
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    errors.append("%s: unexpected property %s" % (path, key))
    elif t == "array":
        if not isinstance(value, list):
            return ["%s: expected array" % path]
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append("%s: minItems %d" % (path, schema["minItems"]))
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append("%s: maxItems %d" % (path, schema["maxItems"]))
        item = schema.get("items")
        if isinstance(item, dict):
            for i, v in enumerate(value):
                errors.extend(validate_args(item, v, "%s[%d]" % (path, i)))
    elif t == "string":
        if not isinstance(value, str):
            errors.append("%s: expected string" % path)
        elif "enum" in schema and value not in schema["enum"]:
            errors.append("%s: must be one of %s" % (path, schema["enum"]))
        elif "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            errors.append("%s: must match %s" % (path, schema["pattern"]))
    elif t in ("number", "integer"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append("%s: expected %s" % (path, t))
        elif isinstance(value, float) and not math.isfinite(value):
            errors.append("%s: must be finite" % path)
        else:
            if t == "integer" and int(value) != value:
                errors.append("%s: expected integer" % path)
            if "minimum" in schema and value < schema["minimum"]:
                errors.append("%s: below minimum %s" % (path, schema["minimum"]))
            if "maximum" in schema and value > schema["maximum"]:
                errors.append("%s: above maximum %s" % (path, schema["maximum"]))
    elif t == "boolean":
        if not isinstance(value, bool):
            errors.append("%s: expected boolean" % path)
    return errors


# --------------------------------------------------------------------------
# context
# --------------------------------------------------------------------------
@dataclass
class Context:
    run_id: str
    run_dir: str
    data_dir: str
    now: Any
    policy: Policy
    dry_run: bool = False
    cache: dict = field(default_factory=dict)
    log: Callable[[str], None] = lambda _m: None
    tool_delay: float = 0.0   # demo pacing inside a call
    cancel: threading.Event | None = None
    write_lock: threading.Lock | None = None
    approved: bool = False
    panel: str = "tomorrow"

    def cancelled(self) -> bool:
        """True once the kill switch has fired; writers must check before commit."""
        return bool(self.cancel is not None and self.cancel.is_set())

    def bundle(self, patient_id: str) -> dict:
        if not isinstance(patient_id, str) or not PATIENT_ID_RE.fullmatch(patient_id):
            raise ValueError("invalid patient id: %r" % (patient_id,))
        if patient_id in self.cache:
            return self.cache[patient_id]
        path = os.path.join(self.data_dir, "fhir", patient_id + ".json")
        if not os.path.exists(path):
            raise FileNotFoundError("unknown patient: %s" % patient_id)
        with open(path, "r", encoding="utf-8") as fh:
            bundle = json.load(fh)
        self.cache[patient_id] = bundle
        return bundle

    def patient_ids(self) -> list[str]:
        out = []
        for p in sorted(glob.glob(os.path.join(self.data_dir, "fhir", "P*.json"))):
            out.append(os.path.basename(p)[:-5])
        return out


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _parse_ts(ts: str):
    from datetime import datetime, timezone
    if not ts:
        return None
    try:
        s = ts.replace("Z", "+00:00")
        d = datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d
    except ValueError:
        return None


def _age_days(ts: str, now) -> float | None:
    d = _parse_ts(ts)
    if d is None or now is None:
        return None
    return (now - d).total_seconds() / 86400.0


def _facts(bundle: dict, kind: str | None = None) -> list[dict]:
    facts = bundle.get("_facts") or []
    if kind is None:
        return facts
    return [f for f in facts if f.get("kind") == kind]


def _spans(bundle: dict) -> dict:
    return bundle.get("_narrative") or {}


def _haversine(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# --------------------------------------------------------------------------
# handlers
# --------------------------------------------------------------------------
def _list_appointments(ctx: Context, window_hours: int = 24) -> dict:
    from datetime import timedelta
    out = []
    skipped = []
    # --panel all means every patient that has an appointment on record, not a
    # hard-coded 24-hour window; the flag used to be journalled and ignored.
    horizon = ctx.now + timedelta(hours=window_hours) if getattr(ctx, "panel", "tomorrow") != "all" else None
    for pid in ctx.patient_ids():
        try:
            b = ctx.bundle(pid)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            # One unreadable bundle must not abort the whole panel.
            skipped.append({"patient_id": pid, "error": str(exc)[:120]})
            continue
        appt = b.get("_appointment") or {}
        when = _parse_ts(appt.get("when", ""))
        if when and (horizon is None or ctx.now <= when <= horizon):
            out.append({"patient_id": pid, "when": appt.get("when"), "clinic": appt.get("clinic", "clinic")})
    fhir_dir = os.path.join(ctx.data_dir, "fhir")
    scanned = len(ctx.patient_ids())
    result = {"count": len(out), "appointments": out, "skipped": skipped,
              "panel_scanned": scanned}
    if not os.path.isdir(fhir_dir):
        result["config_error"] = "no fhir directory at %s" % fhir_dir
    elif not out:
        result["error_hint"] = ("no appointment matched the window" if scanned
                                else "no patient bundles found in %s" % fhir_dir)
    return result


def _get_patient_record(ctx: Context, patient_id: str) -> dict:
    b = ctx.bundle(patient_id)
    return {
        "patient": b.get("patient"),
        "appointment": b.get("_appointment"),
        "fact_count": len(_facts(b)),
        "facts": _facts(b),
        "narrative": _spans(b),
        # aliases so the planner can hand this straight to the brief renderer
        "_facts": _facts(b),
        "_narrative": _spans(b),
        "_appointment": b.get("_appointment"),
    }


def _get_observations(ctx: Context, patient_id: str, since_days: int = 7) -> dict:
    b = ctx.bundle(patient_id)
    out = []
    for f in _facts(b):
        if f.get("kind") not in ("lab", "vital"):
            continue
        age = _age_days(f.get("ts", ""), ctx.now)
        if age is not None and age <= since_days:
            item = dict(f)
            item["age_days"] = round(age, 2)
            out.append(item)
    return {"count": len(out), "observations": out}


def _get_prior_brief(ctx: Context, patient_id: str) -> dict:
    """Read the newest brief for this patient from any *earlier* run.

    The current run directory is brand new, so looking only there (the first
    implementation) could never find a prior brief.  We walk sibling run
    directories newest-first and return the first hit with its run id.
    """
    if not isinstance(patient_id, str) or not PATIENT_ID_RE.fullmatch(patient_id):
        raise ValueError("invalid patient id: %r" % (patient_id,))
    runs_root = os.path.dirname(os.path.abspath(ctx.run_dir))
    candidates = []
    try:
        for name in os.listdir(runs_root):
            full = os.path.join(runs_root, name)
            if name == os.path.basename(ctx.run_dir) or not os.path.isdir(full):
                continue
            path = os.path.join(full, "briefs", patient_id + ".md")
            if os.path.exists(path):
                candidates.append((os.path.getmtime(path), name, path))
    except OSError:
        candidates = []
    if not candidates:
        return {"patient_id": patient_id, "brief": None, "prior_run": None}
    candidates.sort(reverse=True)
    _, run_name, path = candidates[0]
    with open(path, "r", encoding="utf-8") as fh:
        return {"patient_id": patient_id, "brief": fh.read(), "prior_run": run_name}


def _assess_rules(ctx: Context, patient_id: str) -> dict:
    from . import rules
    b = ctx.bundle(patient_id)
    findings = rules.assess(b, ctx.now)
    return {"patient_id": patient_id, "findings": findings, "count": len(findings)}


def _cohort_outcomes(ctx: Context, procedure_id: str, hospital_id: str) -> dict:
    from . import stats
    path = os.path.join(ctx.data_dir, "outcomes", "outcomes.json")
    rows = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            rows = json.load(fh)
    match = [r for r in rows
             if r.get("procedure_id") == procedure_id and r.get("hospital_id") == hospital_id]
    if not match:
        return {"found": False, "message": "no cohort for %s at %s" % (procedure_id, hospital_id)}
    row = match[0]
    result = stats.rate_or_refusal(int(row.get("events", 0)), int(row.get("cases", 0)))
    result.update({"found": True, "procedure_id": procedure_id, "hospital_id": hospital_id})
    return result


def _find_facility(ctx: Context, lat: float, lon: float, needs: list[str]) -> dict:
    path = os.path.join(ctx.data_dir, "facilities", "facilities.json")
    with open(path, "r", encoding="utf-8") as fh:
        rows = json.load(fh)
    scored = []
    for r in rows:
        caps = set(r.get("capabilities") or [])
        if not set(needs).issubset(caps):
            continue
        scored.append((_haversine(lat, lon, r["lat"], r["lon"]), r))
    scored.sort(key=lambda x: x[0])
    if not scored:
        return {"found": False, "message": "no facility with capabilities %s" % (needs,)}
    dist, r = scored[0]
    return {"found": True, "facility": r, "distance_km": round(dist, 2),
            "note": ("facility name and coordinates are public; the capability list "
                     "is a synthetic fixture and must not be used for routing")}


def _search_records(ctx: Context, query: str, limit: int = 5) -> dict:
    from . import ingest
    return ingest.search(ctx.data_dir, query, limit)


def _draft_brief(ctx: Context, patient_id: str, claims: list[dict]) -> dict:
    if ctx.policy.kill_flag() or _cancelled(ctx):
        return {"ok": False, "error": {"code": "cancelled",
                                       "message": "kill switch: write refused", "retryable": False}}
    from . import brief, rules
    b = ctx.bundle(patient_id)
    findings = rules.assess(b, ctx.now)
    prior = _get_prior_brief(ctx, patient_id).get("brief")
    try:
        markdown, report = brief.render_brief(b, claims, findings, prev_brief=prior)
    except ValueError as exc:
        return {"ok": False, "error": {"code": "blocked_dosing", "message": str(exc), "retryable": False}}
    ok, hits = ctx.policy.text_allowed(markdown)
    if not ok:
        ctx.log("blocked dosing language: %s" % hits)
        return {"ok": False, "error": {"code": "blocked_dosing", "message": "dosing language: %s" % hits, "retryable": False}}
    out_dir = os.path.join(ctx.run_dir, "briefs")
    os.makedirs(out_dir, exist_ok=True)
    real_run = os.path.realpath(ctx.run_dir)
    real_out = os.path.realpath(out_dir)
    path = os.path.realpath(os.path.join(out_dir, patient_id + ".md"))
    # realpath resolves symlinks: a symlinked briefs/ (even one pointing outside
    # the run) or a planted link at the target file must not redirect the write.
    if os.path.commonpath([real_out, real_run]) != real_run:
        return {"ok": False, "error": {"code": "invalid_arguments",
                                       "message": "briefs directory resolves outside the run directory",
                                       "retryable": False}}
    if os.path.commonpath([path, real_out]) != real_out:
        return {"ok": False, "error": {"code": "invalid_arguments",
                                       "message": "patient_id escapes the briefs directory",
                                       "retryable": False}}
    with _write_guard(ctx):
        if _cancelled(ctx) or ctx.policy.kill_flag():
            return {"ok": False, "error": {"code": "cancelled",
                                           "message": "kill switch: brief not written",
                                           "retryable": False}}
        _write_private(path, markdown)
    return {"ok": True, "patient_id": patient_id, "path": path, **report}


def _escalate(ctx: Context, patient_id: str, reason: str, severity: str) -> dict:
    # The reason lands in a FHIR Task that a clinician reads: it gets the same
    # dose-language guard as a brief, not a free pass.
    if ctx.policy.dosing_hits(reason):
        return {"ok": False, "error": {"code": "blocked_dosing",
                                       "message": "escalation reason contains dosing language",
                                       "retryable": False}}
    if ctx.policy.kill_flag() or _cancelled(ctx):
        return {"ok": False, "error": {"code": "cancelled",
                                       "message": "kill switch: write refused", "retryable": False}}
    task = {
        "resourceType": "Task",
        "status": "requested",
        "intent": "order",
        # "routine" for a high-severity finding was a triage inversion: a NEWS2
        # of 18 (severity "high") must not wait in a routine queue.
        # FHIR priority ladder: stat > urgent > asap > routine. A critical value
        # and a NEWS2 "high" must not land in the same queue.
        "priority": {"critical": "stat", "high": "urgent"}.get(severity, "asap"),
        "for": {"reference": "Patient/" + patient_id},
        # display-only actors: a sandbox run must not invent resource ids that
        # a FHIR server would fail to resolve.
        "requester": {"display": "Bantay pre-clinic agent (automated)"},
        "owner": {"display": "On-call clinician"},
        "code": {"text": "pre-clinic escalation"},
        "reasonCode": {"text": reason},
        "authoredOn": ctx.now.isoformat(),
        "meta": {"tag": [{"system": "https://bantay.local/run", "code": ctx.run_id},
                         {"system": "https://bantay.local/severity", "code": severity}]},
    }
    task["id"] = "task-" + hashlib.sha256(
        (patient_id + reason).encode("utf-8")).hexdigest()[:12]
    path = os.path.join(ctx.run_dir, "escalations.jsonl")
    existing = set()
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                try:
                    existing.add(json.loads(line).get("id"))
                except json.JSONDecodeError:
                    pass
    if _cancelled(ctx) or ctx.policy.kill_flag():
        return {"ok": False, "error": {"code": "cancelled",
                                       "message": "kill switch: write refused at commit",
                                       "retryable": False}}
    deduped = task["id"] in existing
    if not deduped:
        with _write_guard(ctx):
            if _cancelled(ctx) or ctx.policy.kill_flag():
                return {"ok": False, "error": {"code": "cancelled",
                                               "message": "kill switch: Task not written",
                                               "retryable": False}}
            with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600),
                      "a", encoding="utf-8") as fh:
                fh.write(json.dumps(task, ensure_ascii=False) + "\n")
    return {"ok": True, "task_id": task["id"], "deduped": deduped, "task": task,
            "written": not deduped}


def _notify_patient(ctx: Context, patient_id: str, message: str) -> dict:
    """The one irreversible action.

    The loop never dispatches this while suspended.  After a human approves,
    ``bantay approve`` resumes the run with ``ctx.approved`` set and the message
    is written to the run's outbox - a sandbox channel, not a real SMS.
    """
    if not getattr(ctx, "approved", False):
        return {"ok": False, "error": {"code": "requires_human",
                                       "message": "notify_patient is the approval gate",
                                       "retryable": False}}
    if ctx.policy.dosing_hits(message):
        return {"ok": False, "error": {"code": "blocked_dosing",
                                       "message": "patient message contains dosing language",
                                       "retryable": False}}
    if _cancelled(ctx) or ctx.policy.kill_flag():
        return {"ok": False, "error": {"code": "cancelled",
                                       "message": "kill switch: message not sent",
                                       "retryable": False}}
    with _write_guard(ctx):
        if _cancelled(ctx) or ctx.policy.kill_flag():
            return {"ok": False, "error": {"code": "cancelled",
                                           "message": "kill switch: message not sent",
                                           "retryable": False}}
        return _commit_notify(ctx, patient_id, message)


def _commit_notify(ctx: Context, patient_id: str, message: str) -> dict:
    outbox = os.path.join(ctx.run_dir, "outbox")
    os.makedirs(outbox, exist_ok=True)
    path = os.path.join(outbox, patient_id + ".json")
    payload = {"patient_id": patient_id, "channel": "sandbox-outbox", "message": message,
               "run_id": ctx.run_id, "approved_by": "operator",
               "sent_at": ctx.now.isoformat() if hasattr(ctx.now, "isoformat") else str(ctx.now)}
    _write_private(path, json.dumps(payload, ensure_ascii=False, indent=2))
    return {"ok": True, "patient_id": patient_id, "channel": "sandbox-outbox", "path": path}


# --------------------------------------------------------------------------
# registry
# --------------------------------------------------------------------------
@dataclass
class Tool:
    name: str
    description: str
    schema: dict
    risk: str
    handler: Callable[..., dict]


def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required,
            "additionalProperties": False}


TOOLS: dict[str, Tool] = {
    "list_appointments": Tool(
        "list_appointments",
        "List patients with a clinic appointment inside the window.",
        _obj({"window_hours": {"type": "integer", "minimum": 1, "maximum": 720}}, []),
        READ, _list_appointments),
    "get_patient_record": Tool(
        "get_patient_record",
        "Read one patient's bundle: facts, narrative, appointment.",
        _obj({"patient_id": PID_SCHEMA}, ["patient_id"]),
        READ, _get_patient_record),
    "get_observations": Tool(
        "get_observations",
        "Read labs and vitals newer than since_days, with their age.",
        _obj({"patient_id": PID_SCHEMA,
              "since_days": {"type": "integer", "minimum": 1, "maximum": 365}},
             ["patient_id"]),
        READ, _get_observations),
    "get_prior_brief": Tool(
        "get_prior_brief",
        "Read the last brief written for this patient in this run, if any.",
        _obj({"patient_id": PID_SCHEMA}, ["patient_id"]),
        READ, _get_prior_brief),
    "assess_rules": Tool(
        "assess_rules",
        "Run the deterministic clinical rules (NEWS2, qSOFA, CKD-EPI, critical values, staleness, DDI).",
        _obj({"patient_id": PID_SCHEMA}, ["patient_id"]),
        READ, _assess_rules),
    "cohort_outcomes": Tool(
        "cohort_outcomes",
        "Aggregate outcome counts for a procedure at a hospital; refuses below n=10.",
        _obj({"procedure_id": {"type": "string"}, "hospital_id": {"type": "string"}},
             ["procedure_id", "hospital_id"]),
        READ, _cohort_outcomes),
    "find_facility": Tool(
        "find_facility",
        "Nearest facility by haversine that has every requested capability.",
        _obj({"lat": {"type": "number"}, "lon": {"type": "number"},
              "needs": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
             ["lat", "lon", "needs"]),
        READ, _find_facility),
    "search_records": Tool(
        "search_records",
        "Full-text search across record narratives (FTS5).",
        _obj({"query": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 20}},
             ["query"]),
        READ, _search_records),
    "draft_brief": Tool(
        "draft_brief",
        "Render the cited pre-clinic brief from a claim table; drops unanchored claims.",
        _obj({"patient_id": PID_SCHEMA,
              "claims": {"type": "array", "items": {"type": "object"},
                         "maxItems": 40}}, ["patient_id", "claims"]),
        MEDIUM, _draft_brief),
    "escalate": Tool(
        "escalate",
        "Write a FHIR Task for the on-call clinician. Deduped and sandboxed here; in a "
        "real EHR this writeback is durable, which is why every call is journalled.",
        _obj({"patient_id": PID_SCHEMA, "reason": {"type": "string"},
              "severity": {"type": "string", "enum": ["high", "critical"]}},
             ["patient_id", "reason", "severity"]),
        HIGH, _escalate),
    "notify_patient": Tool(
        "notify_patient",
        "Send a message to the patient. Irreversible: suspends the run for approval.",
        _obj({"patient_id": PID_SCHEMA, "message": {"type": "string"}},
             ["patient_id", "message"]),
        IRREVERSIBLE, _notify_patient),
}

RISKS = {name: tool.risk for name, tool in TOOLS.items()}


def describe() -> list[dict]:
    """Tool schemas in the shape an OpenAI-compatible endpoint expects."""
    out = []
    for name, tool in TOOLS.items():
        out.append({"type": "function", "function": {
            "name": name, "description": tool.description, "parameters": tool.schema}})
    return out


def dispatch(ctx: Context, name: str, args: dict) -> dict:
    tool = TOOLS.get(name)
    if tool is None:
        return {"ok": False, "error": {"code": "unknown_tool",
                                       "message": "no such tool: %s" % name,
                                       "retryable": False}}
    errors = validate_args(tool.schema, args or {})
    if errors:
        return {"ok": False, "error": {"code": "invalid_arguments",
                                       "message": "; ".join(errors), "retryable": True}}
    if getattr(ctx, "tool_delay", 0):
        import time as _time
        _time.sleep(ctx.tool_delay)
    if ctx.policy.kill_flag() or _cancelled(ctx):
        return {"ok": False, "error": {"code": "cancelled",
                                       "message": "kill switch: call cancelled before it ran",
                                       "retryable": False}}
    try:
        result = tool.handler(ctx, **(args or {}))
        if isinstance(result, dict) and result.get("ok") is False:
            return result
        return {"ok": True, "data": result}
    except FileNotFoundError as exc:
        return {"ok": False, "error": {"code": "not_found", "message": str(exc), "retryable": False}}
    except Exception as exc:  # a tool bug must not kill the run
        return {"ok": False, "error": {"code": "tool_error",
                                       "message": "%s: %s" % (type(exc).__name__, exc),
                                       "retryable": True}}
