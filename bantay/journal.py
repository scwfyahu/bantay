"""Append-only, hash-chained run journal.

One JSON object per line. Every event carries `prev_hash` and its own `hash`,
so a tampered or truncated file is detectable without a database.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from typing import Any

GENESIS = "0" * 64


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _hash(event: dict) -> str:
    body = {k: event[k] for k in ("seq", "ts", "type", "run_id", "data", "prev_hash")}
    return hashlib.sha256(canonical(body).encode("utf-8")).hexdigest()


def new_run_id() -> str:
    return "run-" + time.strftime("%Y%m%dT%H%M%S", time.gmtime()) + "-" + uuid.uuid4().hex[:6]


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".%03dZ" % (int(time.time() * 1000) % 1000)


class Journal:
    def __init__(self, path: str, run_id: str):
        self.path = path
        self.run_id = run_id
        self._seq = 0
        self._last_hash = GENESIS
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    ev = json.loads(line)
                    self._seq = ev["seq"] + 1
                    self._last_hash = ev["hash"]

    def append(self, type_: str, data: dict | None = None) -> dict:
        event = {
            "seq": self._seq,
            "ts": now_iso(),
            "type": type_,
            "run_id": self.run_id,
            "data": data or {},
            "prev_hash": self._last_hash,
        }
        event["hash"] = _hash(event)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(canonical(event) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self._seq += 1
        self._last_hash = event["hash"]
        return event

    def close(self) -> None:
        pass


def verify(path: str) -> dict:
    """Recompute the chain. Returns {ok, n, first_bad, reason}."""
    prev = GENESIS
    n = 0
    with open(path, "r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                return {"ok": False, "n": n, "first_bad": lineno, "reason": "invalid json"}
            if ev.get("seq") != n:
                return {"ok": False, "n": n, "first_bad": lineno, "reason": "sequence gap"}
            if ev.get("prev_hash") != prev:
                return {"ok": False, "n": n, "first_bad": lineno, "reason": "prev_hash mismatch"}
            if _hash(ev) != ev.get("hash"):
                return {"ok": False, "n": n, "first_bad": lineno, "reason": "hash mismatch"}
            prev = ev["hash"]
            n += 1
    return {"ok": True, "n": n, "first_bad": None, "reason": "chain OK"}


def replay(path: str) -> dict:
    """Fold events into the terminal state of a run."""
    state = {
        "run_id": None,
        "status": "running",
        "steps": 0,
        "cost_usd": 0.0,
        "tools": {},
        "terminal_reason": None,
        "pending_call": None,
        "events": 0,
    }
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                state["status"] = "failed"
                state["terminal_reason"] = "journal corrupt at event %d" % state["events"]
                return state
            state["events"] += 1
            typ = ev.get("type")
            data = ev.get("data") or {}
            if typ == "run_start":
                state["run_id"] = ev.get("run_id")
            elif typ == "step_proposed":
                state["steps"] += 1
                state["pending_call"] = data.get("call")
                tool = (data.get("call") or {}).get("name")
                if tool:
                    state["tools"][tool] = state["tools"].get(tool, 0) + 1
            elif typ in ("step_result", "step_error"):
                state["pending_call"] = None
                state["cost_usd"] += float(data.get("cost_usd") or 0.0)
            elif typ == "terminal":
                state["status"] = data.get("status", "failed")
                state["terminal_reason"] = data.get("reason")
    return state
