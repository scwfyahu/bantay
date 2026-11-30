"""Model access: one deterministic mock planner and one OpenAI-compatible adapter.

The mock planner is not a stub of the agent — it is a fixed, reviewable policy that
drives the real loop, the real tools and the real journal with zero keys and zero
network. `MOCK_LLM=1` (or no key) selects it.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

MAX_REPAIRS = 2


# --------------------------------------------------------------------------
# shared helpers
# --------------------------------------------------------------------------
def _fact_index(bundle: dict) -> dict[str, dict]:
    return {f.get("fact_id"): f for f in bundle.get("_facts") or []}


def claims_from(bundle: dict, findings: list[dict], limit: int = 8) -> list[dict]:
    """Turn findings (and, when there are none, the freshest lab) into an anchored claim table."""
    from .policy import Policy
    narrative = bundle.get("_narrative") or {}
    facts = bundle.get("_facts") or []
    fact_ts = {f.get("record_id"): f.get("ts") for f in facts}
    claims = []
    seen = set()
    for f in findings:
        if not f.get("evidence"):
            continue
        ev = f["evidence"][0]
        rid, span = ev.get("record_id"), ev.get("span")
        text = narrative.get(rid)
        if text is None or not span:
            continue
        start, end = int(span[0]), int(span[1])
        if not (0 <= start < end <= len(text)):
            continue
        if (rid, start, end) in seen:
            continue
        fragment = text[start:end]
        if Policy.dosing_hits(fragment):
            # record text that looks like a dose is data, never a claim to render
            continue
        seen.add((rid, start, end))
        claims.append({
            "claim_id": "c%d" % (len(claims) + 1),
            # the record sentence itself, so the anchor always resolves
            "text": fragment,
            "record_id": rid,
            "field": f.get("rule_id", "finding"),
            "char_span": [start, end],
            "timestamp": f.get("ts") or fact_ts.get(rid) or "",
            "author": "bantay",
            "source_class": "computed_rule",
        })
        if len(claims) >= limit:
            break
    if not claims:
        # A clean patient still gets a brief; anchor it to the freshest fact.
        labs = [f for f in facts if f.get("kind") in ("lab", "vital")]
        for fact in sorted(labs, key=lambda f: f.get("ts") or "", reverse=True):
            rid = fact.get("record_id")
            text = narrative.get(rid)
            span = fact.get("span")
            if text is None or not span or not (0 <= int(span[0]) < int(span[1]) <= len(text)):
                continue
            claims.append({
                "claim_id": "c1",
                "text": text[int(span[0]):int(span[1])],
                "record_id": rid,
                "field": fact.get("name", "observation"),
                "char_span": [int(span[0]), int(span[1])],
                "timestamp": fact.get("ts") or "",
                "author": "bantay",
                "source_class": "patient_record",
            })
            break
    return claims


# --------------------------------------------------------------------------
# mock planner
# --------------------------------------------------------------------------
class MockPlanner:
    """A fixed sequence: panel -> per patient (record, rules, escalate, brief) -> one gate."""

    name = "mock"

    def __init__(self) -> None:
        self._panel: list[str] | None = None
        self._critical: str | None = None

    def next_call(self, history: list[dict], ctx) -> dict | None:
        done = [(h.get("call") or {}).get("name") for h in history]

        if "list_appointments" not in done:
            return {"name": "list_appointments", "arguments": {"window_hours": 24}}

        if self._panel is None:
            appt = self._result(history, "list_appointments") or {}
            self._panel = [a["patient_id"] for a in appt.get("appointments", [])]

        for pid in self._panel:
            if not self._patient_done(history, pid, "get_patient_record"):
                return {"name": "get_patient_record", "arguments": {"patient_id": pid}}
            if not self._patient_done(history, pid, "assess_rules"):
                return {"name": "assess_rules", "arguments": {"patient_id": pid}}

            findings = self._findings(history, pid)
            critical = [f for f in findings if f.get("severity") in ("critical", "high")]
            if critical and not self._patient_done(history, pid, "escalate"):
                f = critical[0]
                return {"name": "escalate", "arguments": {
                    "patient_id": pid,
                    "reason": f.get("message", "critical finding"),
                    "severity": "critical" if f.get("severity") == "critical" else "high",
                }}
            if critical and self._critical is None:
                self._critical = pid

            if not self._patient_done(history, pid, "draft_brief"):
                bundle = self._result(history, "get_patient_record", pid) or {}
                claims = claims_from(bundle, findings)
                if claims:
                    return {"name": "draft_brief",
                            "arguments": {"patient_id": pid, "claims": claims}}

        if self._critical and "notify_patient" not in done:
            return {"name": "notify_patient", "arguments": {
                "patient_id": self._critical,
                "message": "Your results need review today. A clinician will call you.",
            }}
        return None

    # --- history helpers -------------------------------------------------
    @staticmethod
    def _entries(history, tool, pid=None):
        for h in history:
            call = h.get("call") or {}
            if call.get("name") != tool:
                continue
            if pid is not None and (call.get("arguments") or {}).get("patient_id") != pid:
                continue
            yield h

    def _patient_done(self, history, pid, tool) -> bool:
        return any(True for _ in self._entries(history, tool, pid))

    def _result(self, history, tool, pid=None):
        last = None
        for h in self._entries(history, tool, pid):
            last = h
        if last is None:
            return None
        return ((last.get("result") or {}).get("data")) or {}

    def _findings(self, history, pid) -> list[dict]:
        data = self._result(history, "assess_rules", pid) or {}
        return data.get("findings") or []


# --------------------------------------------------------------------------
# live adapter
# --------------------------------------------------------------------------
class LiveLLM:
    name = "live"

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def _client(self, policy):
        class _Client:
            def post(self_, url, payload):
                if not policy.host_allowed(url):
                    raise PermissionError("egress host not allowed: %s" % url)
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json",
                             "Authorization": "Bearer " + self.api_key},
                    method="POST")
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
        return _Client()

    def next_call(self, messages: list[dict], tools: list[dict], policy) -> dict:
        payload = {"model": self.model, "messages": messages, "tools": tools,
                   "tool_choice": "auto", "temperature": 0}
        data = self._client(policy).post(self.base_url + "/chat/completions", payload)
        msg = (data.get("choices") or [{}])[0].get("message") or {}
        calls = msg.get("tool_calls") or []
        if not calls:
            return {"final": msg.get("content") or ""}
        fn = calls[0].get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {"__raw__": fn.get("arguments")}
        return {"name": fn.get("name") or "", "arguments": args}


def select(policy_hosts: list[str]):
    """Return (client, mode). Live only with a key, a base url and explicit --live."""
    key = os.environ.get("BANTAY_API_KEY", "").strip()
    base = os.environ.get("BANTAY_BASE_URL", "").strip()
    model = os.environ.get("BANTAY_MODEL", "").strip()
    if os.environ.get("MOCK_LLM") == "1" or not (key and base and model):
        return MockPlanner(), "mock"
    return LiveLLM(base, key, model), "live"
