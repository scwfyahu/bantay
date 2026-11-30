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


def _run_dir(runs_dir: str, run_id: str) -> str:
    return os.path.join(runs_dir, run_id)


def cmd_run(args) -> int:
    from bantay.loop import RunConfig, execute
    mock = True
    if args.live:
        mock = False
        if not (os.environ.get("BANTAY_API_KEY") and os.environ.get("BANTAY_BASE_URL")
                and os.environ.get("BANTAY_MODEL")):
            print("error: --live needs BANTAY_API_KEY, BANTAY_BASE_URL and BANTAY_MODEL",
                  file=sys.stderr)
            return 1
    cfg = RunConfig(data_dir=args.data, runs_dir=args.out, panel=args.panel,
                    mock=mock, dry_run=args.dry_run, quiet=args.quiet)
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
    result = verify(path)
    print(json.dumps(result))
    return 0 if result["ok"] else 3


def cmd_replay(args) -> int:
    from bantay.journal import replay
    path = os.path.join(_run_dir(args.out, args.run_id), "journal.jsonl")
    if not os.path.exists(path):
        print("error: no journal at %s" % path, file=sys.stderr)
        return 1
    print(json.dumps(replay(path), indent=2))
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
    r.add_argument("--live", action="store_true", help="use the configured model endpoint")
    r.add_argument("--mock", action="store_true", help="force the deterministic planner")
    r.add_argument("-q", "--quiet", action="store_true")
    _add_common(r)
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("stop", help="write the kill switch for a run")
    s.add_argument("run_id")
    _add_common(s)
    s.set_defaults(func=cmd_stop)

    v = sub.add_parser("verify", help="recompute the journal hash chain")
    v.add_argument("run_id")
    _add_common(v)
    v.set_defaults(func=cmd_verify)

    rp = sub.add_parser("replay", help="reconstruct terminal state")
    rp.add_argument("run_id")
    _add_common(rp)
    rp.set_defaults(func=cmd_replay)

    t = sub.add_parser("trace", help="render trace.html")
    t.add_argument("run_id")
    _add_common(t)
    t.set_defaults(func=cmd_trace)

    tp = sub.add_parser("trap", help="run the trap pack")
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
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
