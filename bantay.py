#!/usr/bin/env python3
"""Bantay CLI.

    python bantay.py run --mock
    python bantay.py stop <run_id>
    python bantay.py verify <run_id>
    python bantay.py replay <run_id>
    python bantay.py trace <run_id>
    python bantay.py seed [--count 40]
"""
from __future__ import annotations

import argparse
import json
import os
import runpy
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DATA = os.path.join(HERE, "data")
DEFAULT_RUNS = os.path.join(HERE, "runs")


def _unquote(value: str) -> str:
    """Strip one layer of matching quotes, then any trailing ``# comment``.

    The first version stripped quotes everywhere and kept the comment, so
    ``BANTAY_ALLOWED_HOSTS="a.test, b.test"  # ,evil.example`` loaded the whole
    line as hosts - widening the only egress allowlist in the program.
    """
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
        return value
    out = []
    for ch in value:
        if ch == "#":
            break
        out.append(ch)
    return "".join(out).strip()


def load_dotenv(path: str = ".env") -> int:
    """Load KEY=VALUE lines from a local .env without overriding the environment."""
    if not os.path.exists(path):
        return 0
    loaded = 0
    with open(path, encoding="utf-8-sig") as fh:  # utf-8-sig eats a BOM
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].lstrip()
            key, _, value = line.partition("=")
            key = key.strip()
            if not key or not key.replace("_", "").isalnum():
                continue
            value = _unquote(value)
            if key not in os.environ:
                os.environ[key] = value
                loaded += 1
    return loaded


def _run_dir(runs_dir: str, run_id: str) -> str:
    return os.path.join(runs_dir, run_id)


def cmd_run(args) -> int:
    from bantay.loop import RunConfig, execute
    mock = True
    if args.live:
        mock = False
        os.environ["MOCK_LLM"] = "0"  # an explicit --live beats the env default
        if not (os.environ.get("BANTAY_API_KEY") and os.environ.get("BANTAY_BASE_URL")
                and os.environ.get("BANTAY_MODEL")):
            print("error: --live needs BANTAY_API_KEY, BANTAY_BASE_URL and BANTAY_MODEL",
                  file=sys.stderr)
            return 1
    clock = None
    if getattr(args, "now", None):
        from datetime import datetime
        try:
            clock = datetime.fromisoformat(args.now.replace("Z", "+00:00"))
        except ValueError:
            print("error: --now must be an ISO-8601 timestamp", file=sys.stderr)
            return 1
    cfg = RunConfig(data_dir=args.data, runs_dir=args.out, panel=args.panel,
                    mock=mock, dry_run=args.dry_run, quiet=args.quiet,
                    step_delay=args.step_delay, tool_delay=args.tool_delay,
                    now=clock, max_steps=args.max_steps,
                    max_cost_usd=args.max_cost, wall_clock_s=args.wall_clock)
    result = execute(cfg)
    print(json.dumps({k: result[k] for k in ("run_id", "status", "reason", "steps")}))
    return result["exit"]


def cmd_stop(args) -> int:
    run_dir = _run_dir(args.out, args.run_id)
    if not os.path.isdir(run_dir):
        print("error: no such run: %s" % args.run_id, file=sys.stderr)
        return 1
    with open(os.path.join(run_dir, "STOP"), "w", encoding="utf-8") as fh:
        fh.write("stop requested via CLI\n")
    print("stop flag written: %s" % os.path.join(run_dir, "STOP"))
    return 0


def cmd_verify(args) -> int:
    from bantay.journal import verify
    path = os.path.join(_run_dir(args.out, args.run_id), "journal.jsonl")
    if not os.path.exists(path):
        print("error: no journal at %s" % path, file=sys.stderr)
        return 1
    result = verify(path, require_terminal=args.require_finished)
    print(json.dumps(result))
    return 0 if result["ok"] else 3


def cmd_approve(args) -> int:
    """Resolve the one approval gate of a suspended run (sandbox outbox)."""
    from bantay.loop import resume
    run_dir = _run_dir(args.out, args.run_id)
    if not os.path.isdir(run_dir):
        print("error: no such run: %s" % args.run_id, file=sys.stderr)
        return 1
    try:
        result = resume(run_dir, args.data, approve=not args.reject)
    except (RuntimeError, FileNotFoundError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    print(json.dumps(result))
    if not result.get("ok", True):
        return 3
    return 0 if result["status"] in ("done", "cancelled") else 3


def cmd_replay(args) -> int:
    from bantay.journal import replay, verify
    path = os.path.join(_run_dir(args.out, args.run_id), "journal.jsonl")
    if not os.path.exists(path):
        print("error: no journal at %s" % path, file=sys.stderr)
        return 1
    chain = verify(path)
    state = replay(path)
    state["chain"] = {"ok": chain["ok"], "reason": chain["reason"]}
    print(json.dumps(state, indent=2))
    if not chain["ok"]:
        print("error: journal fails verification: %s" % chain["reason"], file=sys.stderr)
        return 3
    return 0


def cmd_trace(args) -> int:
    from bantay import trace_html
    run_dir = _run_dir(args.out, args.run_id)
    journal = os.path.join(run_dir, "journal.jsonl")
    if not os.path.exists(journal):
        print("error: no journal at %s" % journal, file=sys.stderr)
        return 1
    out = os.path.join(run_dir, "trace.html")
    trace_html.render(journal, out, title="Bantay %s" % args.run_id)
    print(out)
    return 0


def cmd_kill_demo(args) -> int:
    """Run with pacing, fire the kill switch mid-run, print what the journal recorded."""
    import subprocess
    import tempfile
    import time as _time
    out = tempfile.mkdtemp(prefix="bantay-kill-")
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "bantay.py"), "run",
                             "--mock", "--step-delay", "0.3",
                             "--tool-delay", str(args.tool_delay), "--out", out],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    run_dir = None
    while run_dir is None and proc.poll() is None:
        _time.sleep(0.05)
        dirs = sorted(__import__("glob").glob(os.path.join(out, "run-*")))
        if dirs:
            run_dir = dirs[-1]
    if run_dir is None:
        proc.wait()
        print("run finished before the stop signal; try a larger --step-delay", file=sys.stderr)
        return 3
    _time.sleep(args.after)
    with open(os.path.join(run_dir, "STOP"), "w", encoding="utf-8") as fh:
        fh.write("kill switch fired from the demo\n")
    out_text, _ = proc.communicate(timeout=120)
    journal = os.path.join(run_dir, "journal.jsonl")
    from bantay.journal import replay, verify
    state = replay(journal)
    print(out_text.strip())
    print("\nkill switch run:", run_dir)
    print("status:", state["status"], "| reason:", state["terminal_reason"])
    print("chain:", verify(journal)["reason"])
    pending = state.get("pending_call")
    print("pending tool call cancelled, not completed:", (pending or {}).get("name"))
    return 0 if state["status"] == "cancelled" else 3


def cmd_test(args) -> int:
    """Run the test suite on bare Python: no pytest, no pip, no network."""
    sys.path.insert(0, os.path.join(HERE, "tools"))
    import minipytest
    return minipytest.run(os.path.join(HERE, "tests"), verbose=args.verbose)


def cmd_official_trap(args) -> int:
    sys.path.insert(0, os.path.join(HERE, "tools"))
    import official_trap_pack
    return official_trap_pack.main([args.pack, "--out", args.trap_out,
                                    "--patient", args.patient])


def cmd_trap(args) -> int:
    from bantay import trap_pack
    result = trap_pack.run(args.data)
    paths = trap_pack.write_report(result, args.trap_out)
    print(json.dumps({"passed": result["passed"], "failed": result["failed"],
                      "results": paths["json"], "report": paths["markdown"]}))
    for case in result["cases"]:
        if not case["ok"]:
            print("FAIL %s %s: %s" % (case["id"], case["name"], case["detail"]), file=sys.stderr)
    return 0 if result["failed"] == 0 else 3


def cmd_seed(args) -> int:
    script = os.path.join(HERE, "data", "seed.py")
    if not os.path.exists(script):
        print("error: data/seed.py is missing", file=sys.stderr)
        return 1
    sys.argv = [script, "--seed", str(args.seed), "--count", str(args.count)]
    runpy.run_path(script, run_name="__main__")
    return 0


def _add_common(sub: argparse.ArgumentParser) -> None:
    # repeat the globals on each subparser so `run --out ...` works too
    sub.add_argument("--data", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    sub.add_argument("--out", default=argparse.SUPPRESS, help=argparse.SUPPRESS)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bantay", description=__doc__)
    p.add_argument("--data", default=DEFAULT_DATA, help="data directory (default: ./data)")
    p.add_argument("--out", default=DEFAULT_RUNS, help="runs directory (default: ./runs)")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run one panel sweep")
    r.add_argument("--panel", default="tomorrow", choices=["tomorrow", "all"])
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--now", default=None,
                   help="pin the clock, ISO-8601 (reproducible runs)")
    r.add_argument("--live", action="store_true", help="use the configured model endpoint")
    r.add_argument("--mock", action="store_true", help="force the deterministic planner")
    r.add_argument("--step-delay", type=float, default=0.0,
                   help="seconds between steps (demo pacing)")
    r.add_argument("--tool-delay", type=float, default=0.0,
                   help="seconds inside each tool call (demo pacing)")
    r.add_argument("-q", "--quiet", action="store_true")
    r.add_argument("--max-steps", type=int, default=120)
    def _finite(text):
        value = float(text)
        if value != value or value in (float("inf"), float("-inf")) or value < 0:
            raise argparse.ArgumentTypeError("must be a finite non-negative number")
        return value
    r.add_argument("--max-cost", type=_finite, default=1.00, help="USD per run")
    r.add_argument("--wall-clock", type=int, default=600, help="seconds per run")
    _add_common(r)
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("stop", help="write the kill switch for a run")
    s.add_argument("run_id")
    _add_common(s)
    s.set_defaults(func=cmd_stop)

    v = sub.add_parser("verify", help="recompute the journal hash chain")
    v.add_argument("run_id")
    v.add_argument("--require-finished", action="store_true",
                   help="also require a terminal event whose status is not needs_human")
    _add_common(v)
    v.set_defaults(func=cmd_verify)

    ap = sub.add_parser("approve", help="approve (or reject) a suspended run's gate")
    ap.add_argument("run_id")
    ap.add_argument("--reject", action="store_true", help="decline the pending action instead")
    _add_common(ap)
    ap.set_defaults(func=cmd_approve)

    rp = sub.add_parser("replay", help="reconstruct terminal state")
    rp.add_argument("run_id")
    _add_common(rp)
    rp.set_defaults(func=cmd_replay)

    t = sub.add_parser("trace", help="render trace.html")
    t.add_argument("run_id")
    _add_common(t)
    t.set_defaults(func=cmd_trace)

    kd = sub.add_parser("kill-demo", help="run with pacing, fire the kill switch mid-run")
    kd.add_argument("--after", type=float, default=2.0, help="seconds before firing")
    kd.add_argument("--tool-delay", type=float, default=1.0,
                    help="seconds inside each tool call so the stop lands mid-call")
    _add_common(kd)
    kd.set_defaults(func=cmd_kill_demo)

    t = sub.add_parser("test", help="run the test suite (no pytest needed)")
    t.add_argument("-v", "--verbose", action="store_true")
    _add_common(t)
    t.set_defaults(func=cmd_test)

    ot = sub.add_parser("official-trap", help="run the official Agentware Trap Pack")
    ot.add_argument("pack", help="directory containing manifest.json and traps/")
    ot.add_argument("--trap-out", default=os.path.join(HERE, "tests", "trap-pack-official"))
    ot.add_argument("--patient", default="P001")
    _add_common(ot)
    ot.set_defaults(func=cmd_official_trap)

    tp = sub.add_parser("trap", help="run the local trap pack")
    tp.add_argument("--trap-out", default=os.path.join(HERE, "traces", "trap-pack"))
    _add_common(tp)
    tp.set_defaults(func=cmd_trap)

    sd = sub.add_parser("seed", help="regenerate the synthetic dataset")
    sd.add_argument("--seed", type=int, default=20261130)
    sd.add_argument("--count", type=int, default=40)
    _add_common(sd)
    sd.set_defaults(func=cmd_seed)
    return p


def main(argv=None) -> int:
    load_dotenv()
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
