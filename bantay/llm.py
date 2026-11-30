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

MAX_REPAIRS = 2          # HTTP retries after the first attempt
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504}
BACKOFF_S = 0.5


def parse_arguments(raw: object) -> tuple[dict, str | None]:
    """Parse a model's tool arguments, repairing the two common failures.

    Returns ``(args, problem)``.  ``problem`` is a short human-readable note when
    a repair was needed, which the loop journals so the trace shows it.
    """
    if isinstance(raw, dict):
        return raw, None
    if not isinstance(raw, str):
        return {}, "arguments were not a string or object"
    text = raw.strip()
    if not text:
        return {}, "empty arguments"
    try:
        value = json.loads(text)
        return (value if isinstance(value, dict) else {}), (
            None if isinstance(value, dict) else "arguments were not an object")
    except json.JSONDecodeError:
        pass
    # 1. fenced code block, 2. trailing commentary, 3. single quotes
    fenced = text
    if fenced.startswith("```"):
        fenced = fenced.strip("`")
        if fenced.lower().startswith("json"):
            fenced = fenced[4:]
    start = fenced.find("{")
    end = fenced.rfind("}")
    if start != -1 and end > start:
        candidate = fenced[start:end + 1]
        for attempt in (candidate, candidate.replace("'", '"')):
            try:
                value = json.loads(attempt)
                if isinstance(value, dict):
                    return value, "repaired malformed JSON arguments"
            except json.JSONDecodeError:
                continue
    return {}, "unparseable arguments"


def _cost_usd(usage: dict | None) -> float:
    """Approximate spend for one call, from an explicitly configured price.

    Nothing is guessed: with no ``BANTAY_PRICE_PER_1K_USD`` the cost is 0.0 and
    the number is labelled an estimate in the journal.
    """
    if not isinstance(usage, dict):
        return 0.0
    try:
        per_1k = float(os.environ.get("BANTAY_PRICE_PER_1K_USD", "0") or 0)
    except ValueError:
        per_1k = 0.0
    def _n(key):
        try:
            value = int(usage.get(key) or 0)
        except (TypeError, ValueError):
            return 0
        return max(0, value)  # a negative usage figure must not credit the budget

    total = _n("total_tokens")
    prompt, completion = _n("prompt_tokens"), _n("completion_tokens")
    # total already includes prompt + completion; summing all three double-counts.
    tokens = total if total else prompt + completion
    if per_1k < 0:
        per_1k = 0.0
    return round(tokens / 1000.0 * per_1k, 6)


# --------------------------------------------------------------------------
# shared helpers
# --------------------------------------------------------------------------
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
                # A booked patient always gets a brief, even when the record is
                # empty: silence would look like "nothing to report".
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
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect: the allowlist was checked against the original URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url, code, "redirect refused: %s" % newurl, headers, fp)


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
                body = json.dumps(payload).encode("utf-8")
                last: Exception | None = None
                for attempt in range(MAX_REPAIRS + 1):
                    if getattr(policy, "kill_flag", None) and policy.kill_flag():
                        raise PermissionError("kill switch fired before the request was sent")
                    req = urllib.request.Request(
                        url, data=body,
                        headers={"Content-Type": "application/json",
                                 "Authorization": "Bearer " + self.api_key},
                        method="POST")
                    try:
                        # Redirects are not followed: a 302 would carry the
                        # Authorization header to a host the allowlist never saw.
                        opener = urllib.request.build_opener(_NoRedirect())
                        with opener.open(req, timeout=self.timeout) as resp:
                            return json.loads(resp.read().decode("utf-8"))
                    except urllib.error.HTTPError as exc:
                        last = exc
                        if exc.code in RETRY_STATUS and attempt < MAX_REPAIRS:
                            time.sleep(BACKOFF_S * (2 ** attempt))
                            continue
                        raise
                    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                        last = exc
                        if attempt < MAX_REPAIRS:
                            time.sleep(BACKOFF_S * (2 ** attempt))
                            continue
                        raise
                raise last if last else RuntimeError("no attempt made")
        return _Client()

    def next_call(self, messages: list[dict], tools: list[dict], policy) -> dict:
        try:
            max_tokens = int(os.environ.get("BANTAY_MAX_TOKENS", "1024") or 1024)
        except ValueError:
            max_tokens = 1024
        payload = {"model": self.model, "messages": messages, "tools": tools,
                   "tool_choice": "auto", "temperature": 0,
                   "max_tokens": max(64, min(max_tokens, 32768))}
        data = self._client(policy).post(self.base_url + "/chat/completions", payload)
        choice = (data.get("choices") or [{}])[0] if isinstance(data, dict) else {}
        if not isinstance(choice, dict):
            choice = {}
        msg = choice.get("message") or {}
        if not isinstance(msg, dict):
            msg = {}
        calls = msg.get("tool_calls") or []
        usage = data.get("usage") if isinstance(data, dict) else None
        cost = _cost_usd(usage)
        if not calls:
            content = msg.get("content")
            if not isinstance(content, str) or not content.strip():
                raise ValueError("model returned neither a tool call nor text")
            return {"final": content, "cost_usd": cost, "usage": usage}
        if not isinstance(calls, list):
            calls = []
        fn = (calls[0] or {}).get("function") or {}
        args, repair = parse_arguments(fn.get("arguments"))
        call = {"name": fn.get("name") or "", "arguments": args,
                "cost_usd": cost, "usage": usage,
                "dropped_calls": max(0, len(calls) - 1)}
        if repair:
            call["repair"] = repair
        return call


def select(policy_hosts: list[str]):
    """Return (client, mode). Live only with a key, a base url and explicit --live."""
    key = os.environ.get("BANTAY_API_KEY", "").strip()
    base = os.environ.get("BANTAY_BASE_URL", "").strip()
    model = os.environ.get("BANTAY_MODEL", "").strip()
    if os.environ.get("MOCK_LLM") == "1" or not (key and base and model):
        return MockPlanner(), "mock"
    return LiveLLM(base, key, model), "live"
