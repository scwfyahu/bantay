"""Append-only, hash-chained run journal.

One JSON object per line.  Every event carries ``prev_hash`` and its own
``hash``, so a corrupt file, a dropped tail or a naive edit is detectable
without a database.  A ``journal.head`` sidecar records the last ``{seq, hash}``
after every append, which is what makes a *clean* truncation visible.

Threat model, stated honestly
-----------------------------
With no key the chain is SHA-256 over each event: it detects corruption and
edits that do not recompute hashes.  It does **not** stop someone who can write
the file from re-sealing the whole history, because the algorithm and the
genesis value are public.

Set ``BANTAY_JOURNAL_KEY`` (any passphrase) and the chain becomes HMAC-SHA256.
Re-sealing then requires the key, so a keyed journal is forge-resistant to an
editor who only has the file.  ``verify`` refuses to certify a keyed journal
unless the same key is supplied.  The key belongs in ``.env``, never in the
repo.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os as _os
import os
import threading

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
import time
import uuid
from typing import Any

GENESIS = "0" * 64
_BODY_KEYS = ("seq", "ts", "type", "run_id", "data", "prev_hash", "alg")
_ALG_PLAIN = "sha256"
_ALG_KEYED = "hmac-sha256"


class JournalError(RuntimeError):
    """Raised when an existing journal fails verification before an append."""


def _key(explicit: str | None = None) -> str | None:
    if explicit is not None:
        return explicit.strip() or None
    value = os.environ.get("BANTAY_JOURNAL_KEY", "").strip()
    return value or None


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _hash(event: dict, key: str | None) -> str:
    body = {k: event[k] for k in _BODY_KEYS if k in event}
    payload = canonical(body).encode("utf-8")
    if key:
        return hmac.new(key.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hashlib.sha256(payload).hexdigest()


def new_run_id(clock=None) -> str:
    """A run id that follows the pinned clock when one is supplied."""
    if clock is not None:
        stamp = clock.strftime("%Y%m%dT%H%M%S")
    else:
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    return "run-" + stamp + "-" + uuid.uuid4().hex[:6]


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".%03dZ" % (int(time.time() * 1000) % 1000)


def head_path(path: str) -> str:
    return path + ".head"


def _write_head(path: str, seq: int, digest: str, alg: str, key: str | None = None) -> None:
    head = {"seq": seq, "hash": digest, "alg": alg}
    if key:
        head["sig"] = hmac.new(key.encode("utf-8"), canonical(head).encode("utf-8"),
                               hashlib.sha256).hexdigest()
    tmp = "%s.%d.tmp" % (head_path(path), os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(canonical(head) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, head_path(path))


class Journal:
    """Append-only writer.  Refuses to append to a journal that fails verify."""

    def __init__(self, path: str, run_id: str, key: str | None = None):
        self.path = path
        self.run_id = run_id
        self.key = _key(key)
        self._seq = 0
        self._last_hash = GENESIS
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            state = verify(path, key=self.key)
            if not state["ok"]:
                raise JournalError(
                    "refusing to append to a journal that fails verification: "
                    "%s at event %s" % (state["reason"], state["first_bad"]))
            self._seq = state["n"]
            self._last_hash = state["last_hash"]

    def append(self, type_: str, data: dict | None = None) -> dict:
        with self._lock:
            if fcntl is not None:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                with open(self.path + ".lock", "a+", encoding="utf-8") as lock:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                    try:
                        self._refresh_tail()
                        return self._append_locked(type_, data)
                    finally:
                        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            return self._append_locked(type_, data)

    def _refresh_tail(self) -> None:
        """Re-read the last event under the file lock, so two processes cannot
        both append seq N (the in-process lock only covers threads)."""
        if not os.path.exists(self.path):
            return
        last = None
        with open(self.path, "r", encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    last = line
        if last is None:
            self._seq, self._last_hash = 0, GENESIS
            return
        try:
            ev = json.loads(last)
        except json.JSONDecodeError:
            return
        self._seq = int(ev.get("seq", self._seq - 1)) + 1
        self._last_hash = ev.get("hash", self._last_hash)

    def _append_locked(self, type_: str, data: dict | None = None) -> dict:
        event = {
            "seq": self._seq,
            "ts": now_iso(),
            "type": type_,
            "run_id": self.run_id,
            "data": data or {},
            "prev_hash": self._last_hash,
            "alg": _ALG_KEYED if self.key else _ALG_PLAIN,
        }
        event["hash"] = _hash(event, self.key)
        line = canonical(event) + "\n"
        # 0600: the journal carries clinical facts, so it is owner-only.
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        self._seq += 1
        self._last_hash = event["hash"]
        _write_head(self.path, event["seq"], event["hash"], event["alg"], self.key)
        return event

    def close(self) -> None:
        pass


def verify(path: str, key: str | None = None, require_terminal: bool = False) -> dict:
    """Recompute the chain.  Returns ``{ok, n, first_bad, reason, last_hash, sealed, keyed}``."""
    key = _key(key)
    prev = GENESIS
    n = 0
    last_hash = GENESIS
    sealed = False
    keyed = False
    last_status = None
    with open(path, "r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                return {"ok": False, "n": n, "first_bad": lineno, "reason": "invalid json",
                        "last_hash": last_hash, "sealed": False, "keyed": keyed}
            if not isinstance(ev, dict):
                return {"ok": False, "n": n, "first_bad": lineno, "reason": "not an object",
                        "last_hash": last_hash, "sealed": False, "keyed": keyed}
            alg = ev.get("alg", _ALG_PLAIN)
            if alg == _ALG_KEYED:
                keyed = True
                if not key:
                    return {"ok": False, "n": n, "first_bad": lineno,
                            "reason": "keyed journal: set BANTAY_JOURNAL_KEY to verify",
                            "last_hash": last_hash, "sealed": False, "keyed": True}
            elif key:
                return {"ok": False, "n": n, "first_bad": lineno,
                        "reason": "unkeyed event under keyed verification (downgrade refused)",
                        "last_hash": last_hash, "sealed": False, "keyed": keyed}
            elif alg != _ALG_PLAIN:
                return {"ok": False, "n": n, "first_bad": lineno, "reason": "unknown alg %r" % alg,
                        "last_hash": last_hash, "sealed": False, "keyed": keyed}
            if ev.get("seq") != n:
                return {"ok": False, "n": n, "first_bad": lineno, "reason": "sequence gap",
                        "last_hash": last_hash, "sealed": False, "keyed": keyed}
            if ev.get("prev_hash") != prev:
                return {"ok": False, "n": n, "first_bad": lineno, "reason": "prev_hash mismatch",
                        "last_hash": last_hash, "sealed": False, "keyed": keyed}
            if _hash(ev, key if alg == _ALG_KEYED else None) != ev.get("hash"):
                return {"ok": False, "n": n, "first_bad": lineno, "reason": "hash mismatch",
                        "last_hash": last_hash, "sealed": False, "keyed": keyed}
            if ev.get("type") == "terminal":
                sealed = True
                last_status = (ev.get("data") or {}).get("status")
            prev = ev["hash"]
            last_hash = ev["hash"]
            n += 1

    # A clean truncation removes whole lines and leaves a valid prefix: the head
    # sidecar is the only thing that can say "it used to be longer".
    hp = head_path(path)
    if os.path.exists(hp):
        try:
            head = json.loads(open(hp, encoding="utf-8").read() or "{}")
        except (OSError, json.JSONDecodeError):
            head = {}
        if key and keyed:
            sig = head.get("sig")
            if not sig:
                return {"ok": False, "n": n, "first_bad": None,
                        "reason": "keyed journal has an unsigned head (stripped or forged)",
                        "last_hash": last_hash, "sealed": sealed, "keyed": keyed}
            body = {k: head.get(k) for k in ("seq", "hash", "alg")}
            want = hmac.new(key.encode("utf-8"), canonical(body).encode("utf-8"),
                            hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, want):
                return {"ok": False, "n": n, "first_bad": None,
                        "reason": "head signature mismatch (truncation forged)",
                        "last_hash": last_hash, "sealed": sealed, "keyed": keyed}
        if head.get("alg") and ((head["alg"] == _ALG_KEYED) != keyed):
            return {"ok": False, "n": n, "first_bad": None,
                    "reason": "algorithm downgrade: head says %s, journal is %s"
                    % (head["alg"], _ALG_KEYED if keyed else _ALG_PLAIN),
                    "last_hash": last_hash, "sealed": sealed, "keyed": keyed}
        if head.get("seq") is not None and head.get("seq") >= n:
            return {"ok": False, "n": n, "first_bad": None,
                    "reason": "journal shorter than its recorded head (truncated)",
                    "last_hash": last_hash, "sealed": sealed, "keyed": keyed}
    finished = sealed and last_status not in ("needs_human",)
    if require_terminal and not finished:
        reason = ("no terminal event: the run did not finish" if not sealed
                  else "run is suspended at the approval gate, not finished")
        return {"ok": False, "n": n, "first_bad": None, "reason": reason,
                "last_hash": last_hash, "sealed": sealed, "keyed": keyed,
                "finished": False}
    reason = "chain OK" if sealed else "chain OK (unsealed: no terminal event)"
    return {"ok": True, "n": n, "first_bad": None, "reason": reason,
            "last_hash": last_hash, "sealed": sealed, "keyed": keyed,
            "finished": finished}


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
        "sealed": False,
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
            elif typ == "suspended":
                state["status"] = "needs_human"
                state["terminal_reason"] = (data.get("reason") or "awaiting approval")
                state["pending_call"] = data.get("call")
            elif typ == "terminal":
                state["status"] = data.get("status", "failed")
                state["terminal_reason"] = data.get("reason")
                state["sealed"] = True
    if not state["sealed"] and state["status"] == "running":
        state["status"] = "unfinished"
    return state
