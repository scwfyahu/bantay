"""The loop: budgets, the gate, the kill switch, terminal states.

Roughly 150 lines on purpose. Journal-before-effect, budgets inside the loop,
and one place where a call can stop the run.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from . import llm, tools
from .journal import Journal, new_run_id, replay
from .policy import Policy

MAX_STEPS = 120
MAX_COST_USD = 1.00
WALL_CLOCK_S = 600
FAIL_STREAK = 3

EXIT = {"done": 0, "needs_human": 2, "failed": 3, "budget_exceeded": 4, "cancelled": 5}


@dataclass
class RunConfig:
    data_dir: str
    runs_dir: str
    panel: str = "tomorrow"
    mock: bool = True
    dry_run: bool = False
    max_steps: int = MAX_STEPS
    max_cost_usd: float = MAX_COST_USD
    wall_clock_s: int = WALL_CLOCK_S
    quiet: bool = False
    step_delay: float = 0.0   # demo pacing only; 0 in normal runs
    tool_delay: float = 0.0   # demo pacing inside a tool call
    now: datetime | None = None   # pin the clock (reproducible runs and tests)


def _payload_hash(args: dict) -> str:
    return hashlib.sha256(json.dumps(args, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def execute(cfg: RunConfig) -> dict:
    from .tui import Printer
    import math

    if not math.isfinite(float(cfg.max_cost_usd)) or cfg.max_cost_usd < 0:
        raise ValueError("max_cost_usd must be a finite non-negative number")

    clock = cfg.now or datetime.now(timezone.utc)
    run_id = new_run_id(clock)
    run_dir = os.path.join(cfg.runs_dir, run_id)
    os.makedirs(run_dir, exist_ok=True)
    journal = Journal(os.path.join(run_dir, "journal.jsonl"), run_id)
    policy = Policy(tools.RISKS, run_dir, dry_run=cfg.dry_run,
                    allowed_hosts=_hosts())
    cancel = threading.Event()
    ctx = tools.Context(run_id=run_id, run_dir=run_dir, data_dir=cfg.data_dir,
                        now=clock.replace(microsecond=0),
                        policy=policy, dry_run=cfg.dry_run,
                        tool_delay=cfg.tool_delay, cancel=cancel,
                        panel=cfg.panel, write_lock=threading.Lock())
    printer = Printer(quiet=cfg.quiet)
    planner, mode = _planner(cfg)

    journal.append("run_start", {
        "mode": mode, "panel": cfg.panel, "dry_run": cfg.dry_run,
        "data_dir": os.path.relpath(os.path.abspath(cfg.data_dir), os.getcwd()),
        "budgets": {"max_steps": cfg.max_steps, "max_cost_usd": cfg.max_cost_usd,
                    "wall_clock_s": cfg.wall_clock_s},
        "tool_risks": tools.RISKS,
    })

    # Ctrl-C asks the agent to stop cleanly (writes STOP) instead of orphaning a
    # run with no terminal event. A second Ctrl-C can always SIGKILL.
    previous_handler = None
    try:
        import signal
        def _graceful(signum, frame):
            policy.request_stop()
        previous_handler = signal.signal(signal.SIGINT, _graceful)
    except (ImportError, ValueError):
        previous_handler = None

    history: list[dict] = []
    panel_scanned = 0
    steps = 0
    cost = 0.0
    streak: dict[str, int] = {}
    started = time.time()
    status, reason = "done", "planner finished"

    while True:
        if policy.kill_flag():
            status, reason = "cancelled", "kill switch"
            break
        if steps >= cfg.max_steps:
            status, reason = "budget_exceeded", "max_steps %d" % cfg.max_steps
            break
        if cost > cfg.max_cost_usd:
            status, reason = "budget_exceeded", "max_cost %.2f" % cfg.max_cost_usd
            break
        if time.time() - started > cfg.wall_clock_s:
            status, reason = "budget_exceeded", "wall_clock %ds" % cfg.wall_clock_s
            break

        call = _next(planner, mode, history, ctx, journal)
        if call is None:
            status, reason = "done", "panel complete"
            break
        if call.get("repair"):
            journal.append("llm_repair", {"note": call["repair"], "step": steps})
        step_cost = max(0.0, float(call.get("cost_usd") or 0.0))
        cost += step_cost
        if cost > cfg.max_cost_usd:
            # The call that crossed the line is already paid for; stop before
            # dispatching anything else or making another request.
            journal.append("terminal", {"status": "budget_exceeded",
                                        "reason": "max_cost %.2f" % cfg.max_cost_usd,
                                        "steps": steps, "cost_usd": round(cost, 6),
                                        "cost_basis": "reported usage x BANTAY_PRICE_PER_1K_USD"})
            printer.done("budget_exceeded", "max_cost %.2f" % cfg.max_cost_usd, run_dir)
            return {"run_id": run_id, "run_dir": run_dir, "status": "budget_exceeded",
                    "reason": "max_cost %.2f" % cfg.max_cost_usd, "steps": steps,
                    "exit": EXIT["budget_exceeded"]}
        if call.get("final") is not None:
            if steps == 0:
                # A model that answers without doing anything is a failure,
                # not a finished panel.
                journal.append("step_error", {"call": {}, "error": {
                    "code": "no_work_done",
                    "message": "model finished without calling a tool",
                    "retryable": True}, "cost_usd": step_cost})
                status, reason = "failed", "model finished without calling a tool"
                break
            journal.append("assistant", {"content": call["final"], "cost_usd": step_cost})
            status, reason = "done", "model finished"
            break

        steps += 1
        name = call.get("name", "")
        args = call.get("arguments") or {}
        decision, detail = policy.decide(call)

        journal.append("decision", {
            "step": steps, "tool": name, "risk": policy.risk_of(name),
            "decision": decision, "reason": detail,
            "arguments": args,
        })

        if decision == "reject":
            if call.get("error") and not name:
                detail = "model error: %s" % str(call["error"])[:300]
            rejected = {"ok": False, "error": {"code": "rejected", "message": detail,
                                               "retryable": False}}
            journal.append("step_error", {"call": call, "error": rejected["error"],
                                          "cost_usd": step_cost})
            history.append({"call": call, "result": rejected})
            printer.step(steps, name, args, {"error": detail}, cost)
            streak[name] = streak.get(name, 0) + 1
            if streak[name] >= FAIL_STREAK:
                status, reason = "failed", "consecutive failures: %s" % name
                break
            continue

        journal.append("step_proposed", {"call": call, "idempotency_key":
                                         _payload_hash({"run": run_id, "seq": steps}),
                                         "cost_usd": step_cost})

        if decision == "needs_human":
            # Record the suspension *with* the call, so `bantay approve` can
            # find what is waiting.  A step_result here would clear the pending
            # call and make the gate unresolvable.
            journal.append("suspended", {"call": call, "risk": "irreversible",
                                         "reason": detail, "cost_usd": step_cost})
            printer.step(steps, name, args, {"suspended": True}, cost)
            status, reason = "needs_human", "%s awaits approval" % name
            break

        if decision == "dry_run":
            predicted = {"predicted": True, "tool": name,
                         "target": args.get("patient_id"),
                         "payload_hash": _payload_hash(args)}
            journal.append("step_result", {"call": call, "result": {"ok": True,
                           "data": predicted}, "cost_usd": 0, "dry_run": True})
            history.append({"call": call, "result": {"ok": True, "data": predicted}})
            printer.step(steps, name, args, predicted, cost)
            continue

        printer.proposed(steps, name, args, policy.risk_of(name))
        result = _dispatch_with_kill(ctx, policy, call, journal)
        if result is None:
            # no step_result on purpose: replay reports the call as pending and cancelled
            status, reason = "cancelled", "kill switch (pending tool call cancelled)"
            break
        ok = bool(result.get("ok"))
        if ok:
            streak[name] = 0
        else:
            streak[name] = streak.get(name, 0) + 1
        if ok and name == "list_appointments":
            data = result.get("data") or {}
            panel_scanned = int(data.get("panel_scanned") or 0)
            if data.get("config_error"):
                journal.append("step_error", {
                    "call": call, "cost_usd": step_cost, "result": result,
                    "error": {"code": "data_dir", "message": data["config_error"],
                              "retryable": False}})
                status, reason = "failed", "data directory: %s" % data["config_error"]
                break
            if not data.get("count") and not data.get("appointments"):
                journal.append("step_error", {
                    "call": call, "cost_usd": step_cost,
                    "result": result,
                    "error": {"code": "empty_panel",
                              "message": data.get("error_hint") or "no appointments in window",
                              "retryable": False}})
                status, reason = "failed", "empty panel: nothing to review"
                break
        journal.append("step_result" if ok else "step_error",
                       {"call": call, "result": result, "cost_usd": step_cost})
        history.append({"call": call, "result": result})
        printer.step(steps, name, args, result, cost)
        if cfg.step_delay:
            time.sleep(cfg.step_delay)

        if streak.get(name, 0) >= FAIL_STREAK:
            status, reason = "failed", "consecutive failures: %s" % name
            break

    if previous_handler is not None:
        try:
            import signal
            signal.signal(signal.SIGINT, previous_handler)
        except (ImportError, ValueError):
            pass
    journal.append("terminal", {"status": status, "reason": reason, "steps": steps,
                                "cost_usd": round(cost, 6),
                                "cost_basis": "reported usage x BANTAY_PRICE_PER_1K_USD"})
    try:
        from . import trace_html
        trace_html.render(os.path.join(run_dir, "journal.jsonl"),
                          os.path.join(run_dir, "trace.html"),
                          title="Bantay %s" % run_id)
    except Exception:  # a viewer must never fail the run
        pass
    printer.done(status, reason, run_dir)
    return {"run_id": run_id, "run_dir": run_dir, "status": status, "reason": reason,
            "steps": steps, "exit": EXIT.get(status, 3)}


def _dispatch_with_kill(ctx, policy, call, journal=None):
    """Run a tool in a worker thread so a stop can abandon a call mid-flight.

    Returns the result, or None if the kill flag fired while the call was running.
    """
    box: dict = {}

    def work():
        try:
            box["result"] = tools.dispatch(ctx, call.get("name", ""), call.get("arguments") or {})
        except Exception as exc:  # never leave the loop hanging
            box["result"] = {"ok": False, "error": {"code": "tool_error",
                                                    "message": str(exc), "retryable": True}}

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    while worker.is_alive():
        if policy.kill_flag():
            # Cooperative cancellation: the worker keeps running (Python cannot
            # kill a thread) but every writer checks this event at commit time.
            if getattr(ctx, "cancel", None) is not None:
                ctx.cancel.set()
            # Wait for any commit already inside the guard to finish or refuse,
            # so "nothing written after the stop" is true when we return.
            lock = getattr(ctx, "write_lock", None)
            if lock is not None:
                with lock:
                    pass
            # A call that was already past its cancellation check may have
            # committed. Say so in the journal instead of pretending it did not.
            worker.join(1.0)
            late = box.get("result")
            if late is not None and journal is not None:
                journal.append("step_result_late", {
                    "call": call, "result": late,
                    "note": "the tool finished before the stop could be enforced"})
            return None
        worker.join(0.05)
    return box.get("result")


def _hosts() -> list[str]:
    raw = os.environ.get("BANTAY_ALLOWED_HOSTS", "")
    return [h.strip() for h in raw.split(",") if h.strip()]


def _planner(cfg: RunConfig):
    if cfg.mock:
        return llm.MockPlanner(), "mock"
    planner, mode = llm.select(_hosts())
    if mode == "mock":
        return planner, "mock"
    return planner, "live"


def _next(planner, mode, history, ctx, journal):
    if mode == "mock":
        return planner.next_call(history, ctx)
    messages = _messages(history)
    try:
        return planner.next_call(messages, tools.describe(), ctx.policy)
    except Exception as exc:
        journal.append("step_error", {"call": {}, "error": {
            "code": "llm_error", "message": "%s: %s" % (type(exc).__name__, exc)}})
        return {"name": "", "arguments": {}, "error": str(exc)}


def _messages(history: list[dict]) -> list[dict]:
    system = ("You are Bantay, a clinician-facing pre-clinic briefing agent. "
              "Never diagnose, never dose, never message a patient without approval. "
              "Use the tools; cite record ids.")
    msgs = [{"role": "system", "content": system},
            {"role": "user", "content": "Prepare briefs for tomorrow's panel."}]
    for h in history:
        call = h.get("call") or {}
        name = call.get("name") or ""
        msgs.append({"role": "assistant", "content": None, "tool_calls": [{
            "id": "call_%d" % len(msgs), "type": "function",
            "function": {"name": name,
                         "arguments": json.dumps(call.get("arguments") or {})}}]})
        msgs.append({"role": "tool", "tool_call_id": "call_%d" % (len(msgs) - 1),
                     "content": json.dumps((h.get("result") or {}), ensure_ascii=False)[:4000]})
    return msgs


def replay_run(run_dir: str) -> dict:
    return replay(os.path.join(run_dir, "journal.jsonl"))


def resume(run_dir: str, data_dir: str, approve: bool = False,
           now: datetime | None = None) -> dict:
    """Resolve the approval gate of a suspended run.

    Serialised with an exclusive lock so two operators cannot both dispatch the
    irreversible action, and idempotent against a re-delivered approval: if the
    outbox already holds the message, the call is not sent again.
    """
    from .journal import Journal, verify

    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows
        fcntl = None

    journal_path = os.path.join(run_dir, "journal.jsonl")
    if not os.path.exists(journal_path):
        raise FileNotFoundError(journal_path)

    lock_path = os.path.join(run_dir, "approve.lock")
    with open(lock_path, "a+", encoding="utf-8") as lock:
        if fcntl is not None:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            return _resume_locked(run_dir, data_dir, journal_path, approve, now)
        finally:
            if fcntl is not None:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _resume_locked(run_dir: str, data_dir: str, journal_path: str,
                   approve: bool, now: datetime | None) -> dict:
    from .journal import Journal, verify

    chain = verify(journal_path)
    if not chain["ok"]:
        raise RuntimeError("refusing to resume an unverified journal: %s" % chain["reason"])
    state = replay(journal_path)
    with open(journal_path, "r", encoding="utf-8") as fh:
        events = [json.loads(line) for line in fh if line.strip()]
    last = events[-1] if events else {}
    if (state["status"] != "needs_human" or not state.get("pending_call")
            or last.get("type") != "terminal"
            or (last.get("data") or {}).get("status") != "needs_human"):
        return {"status": state["status"], "reason": "nothing awaits approval",
                "run_id": state.get("run_id"), "approved": False, "ok": False}

    run_id = state.get("run_id") or os.path.basename(run_dir)
    call = state["pending_call"]
    name = call.get("name", "")
    args = call.get("arguments") or {}

    # Idempotency: a message already in the outbox must not be sent twice, even
    # if the journal was truncated back to the suspension point.
    if approve and name == "notify_patient":
        existing = os.path.join(run_dir, "outbox", str(args.get("patient_id")) + ".json")
        if os.path.exists(existing):
            return {"status": "already_dispatched", "ok": False,
                    "reason": "this message is already in the outbox",
                    "run_id": run_id, "approved": False, "path": existing}

    journal = Journal(journal_path, run_id)
    policy = Policy(tools.RISKS, run_dir)
    clock = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    ctx = tools.Context(run_id=run_id, run_dir=run_dir, data_dir=data_dir,
                        now=clock, policy=policy, approved=approve,
                        write_lock=threading.Lock())
    if policy.kill_flag():
        journal.append("terminal", {"status": "cancelled",
                                    "reason": "kill switch: approval refused",
                                    "steps": state["steps"], "cost_usd": state["cost_usd"]})
        return {"status": "cancelled", "reason": "kill switch", "run_id": run_id,
                "approved": False, "ok": False}
    approver = (os.environ.get("BANTAY_APPROVER")
                or os.environ.get("USER") or os.environ.get("LOGNAME") or "operator")
    journal.append("approval", {"call": call, "approved": bool(approve),
                                "by": approver, "channel": "sandbox-outbox"})
    if not approve:
        journal.append("terminal", {"status": "cancelled", "reason": "approval declined",
                                    "steps": state["steps"], "cost_usd": state["cost_usd"]})
        return {"status": "cancelled", "reason": "approval declined", "run_id": run_id,
                "approved": False}
    result = tools.dispatch(ctx, name, args)
    journal.append("step_result" if result.get("ok") else "step_error",
                   {"call": call, "result": result, "cost_usd": 0.0})
    status = "done" if result.get("ok") else "failed"
    journal.append("terminal", {"status": status, "reason": "approved and dispatched",
                                "steps": state["steps"] + 1,
                                "cost_usd": state["cost_usd"]})
    return {"status": status, "reason": "approved and dispatched",
            "run_id": run_id, "approved": True, "result": result}
