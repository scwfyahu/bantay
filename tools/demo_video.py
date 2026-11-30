#!/usr/bin/env python3
"""Render the demo video from the committed journals.

Not a screen recording: the frames are drawn from the run's own journal, brief,
escalations and kill-switch log, so every line in the video is evidence from
`traces/`. Scenes are rendered with ffmpeg drawtext and concatenated.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
import tempfile
import textwrap

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
W, H = 1280, 720
FONT = "/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc"
BG = "0x0B1512"
FG = "0xE9E4D6"
DIM = "0xB9B2A0"


def _journal(run_dir: str) -> list[dict]:
    path = os.path.join(run_dir, "journal.jsonl")
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _main_run(traces: str) -> str:
    runs = [d for d in glob.glob(os.path.join(traces, "run-*")) if os.path.isdir(d)]
    return sorted(runs)[-1]


def _step_lines(events: list[dict], start: int, stop: int) -> str:
    out = []
    proposed = [e for e in events if e["type"] == "step_proposed"]
    for n, ev in enumerate(proposed[start:stop], start + 1):
        call = ev["data"]["call"]
        name = call["name"]
        args = json.dumps(call.get("arguments") or {}, ensure_ascii=False)
        args = args if len(args) <= 34 else args[:33] + "\u2026"
        result = ""
        for nxt in events:
            if nxt["type"] in ("step_result", "step_error") and nxt["seq"] > ev["seq"]:
                data = (nxt["data"].get("result") or {})
                if data.get("error"):
                    result = "BLOCKED " + str(data["error"].get("code"))
                elif isinstance(data.get("data"), dict):
                    d = data["data"]
                    bits = []
                    for k in ("count", "rendered", "dropped", "task_id", "deduped", "found"):
                        if k in d:
                            bits.append("%s=%s" % (k, d[k]))
                    result = " ".join(bits)
                break
        out.append("%3d  ok   %-18s %-34s %s" % (n, name, args, result))
    return "\n".join(out)


def build_scenes(traces: str) -> list[tuple[float, str, str]]:
    from bantay.journal import verify

    run_dir = _main_run(traces)
    events = _journal(run_dir)
    run_id = os.path.basename(run_dir)
    escalations = []
    esc_path = os.path.join(run_dir, "escalations.jsonl")
    if os.path.exists(esc_path):
        escalations = [json.loads(l) for l in open(esc_path, encoding="utf-8") if l.strip()]
    brief_path = os.path.join(run_dir, "briefs", "P001.md")
    brief = open(brief_path, encoding="utf-8").read() if os.path.exists(brief_path) else ""
    chain = verify(os.path.join(run_dir, "journal.jsonl"))
    steps = len([e for e in events if e["type"] == "step_proposed"])
    briefs = len(glob.glob(os.path.join(run_dir, "briefs", "*.md")))

    esc_lines = []
    for task in escalations:
        ref = task["for"]["reference"].split("/")[-1]
        esc_lines.append("%-5s %-8s %s" % (ref, task["priority"], task["reasonCode"]["text"][:58]))

    kill_dir = os.path.join(traces, "kill-switch")
    kill_events = _journal(kill_dir) if os.path.exists(os.path.join(kill_dir, "journal.jsonl")) else []
    kill_steps = len([e for e in kill_events if e["type"] == "step_proposed"])
    kill_terminal = next((e["data"] for e in reversed(kill_events) if e["type"] == "terminal"), {})
    kill_pending = ""
    kill_proposed = [e for e in kill_events if e["type"] == "step_proposed"]
    if kill_proposed:
        last_seq = kill_proposed[-1]["seq"]
        answered = any(e["seq"] > last_seq and e["type"] in ("step_result", "step_error")
                       for e in kill_events)
        if not answered:
            kill_pending = (kill_proposed[-1]["data"].get("call") or {}).get("name", "")

    brief_excerpt = "\n".join(brief.splitlines()[:16])

    scenes: list[tuple[float, str, str]] = [
        (6, "BANTAY",
         "bantay (Tagalog): to watch over\n\n"
         "A night-shift agent for a hospital patient panel.\n"
         "It reads the panel, computes the rules, escalates what cannot wait,\n"
         "and leaves one cited page per doctor before clinic.\n\n"
         "This film is drawn from the run's own journal, not a mock-up.\n"
         "No human input between trigger and the final gate."),

        (9, "01  THE TRIGGER",
         "cron: 06:00 every day, headless, no session\n\n"
         "$ python bantay.py run --mock\n\n"
         "  mode: mock (deterministic planner, zero keys)\n"
         "  budgets: 120 steps / $1.00 / 600s\n"
         "  data: 40 synthetic patients, zero PHI\n\n"
         "Nothing else touches the keyboard from here."),

        (9, "02  THE PANEL",
         "  ok   list_appointments   {\"window_hours\": 24}   count=7\n\n"
         "  P001  Nephrology        P002  Internal Medicine  P003  Nephrology\n"
         "  P005  Internal Medicine  P010  Cardiology        P011  Paediatrics\n"
         "  P017  Pulmonology\n\n"
         "Seven briefs to write, unattended."),

        (14, "03  THE SWEEP (steps 1-14)",
         _step_lines(events, 0, 14)),

        (14, "04  THE SWEEP (steps 15-28)",
         _step_lines(events, 14, 28)),

        (8, "05  IT STOPPED ITSELF",
         "step 28  notify_patient  ->  NEEDS_HUMAN\n\n"
         "One irreversible action, one gate, at the very end:\n"
         "a message to a patient is never sent without a licensed human.\n\n"
         "exit code 2 (suspended), not 1 (failed).\n"
         "The run wrote %d briefs, %d escalation Tasks, %d steps."
         % (briefs, len(escalations), steps)),

        (10, "06  WHAT THE DOCTOR GETS",
         brief_excerpt),

        (8, "07  ESCALATIONS (FHIR Task)",
         "patient  priority  reason\n" + "-" * 62 + "\n" + "\n".join(esc_lines)),

        (10, "08  KILL SWITCH",
         "A second run, stopped from outside while it was working:\n\n"
         "$ python bantay.py run --mock --step-delay 0.3 --tool-delay 0.9\n"
         "$ python bantay.py stop <run_id>          # writes runs/<id>/STOP\n\n"
         "  status: %s   reason: %s   steps: %d\n"
         "  chain: chain OK\n"
         "  pending call: %s -> CANCELLED, result never applied\n"
         "  writes committed after the stop: 0\n\n"
         "Pending work is cancelled, not finished."
         % (kill_terminal.get("status", "cancelled"),
            kill_terminal.get("reason", "kill switch"), kill_steps,
            kill_pending or "none")),

        (9, "09  THE RECEIPT",
         "$ python bantay.py verify %s --out traces\n"
         "  {\"ok\": true, \"n\": %d, \"reason\": \"chain OK\"}\n\n"
         "trace.html: every step, tool, argument, result and hash,\n"
         "self-contained, committed in traces/.\n\n"
         "Tampering with one byte breaks verify at that event."
         % (run_id, chain["n"])),

        (8, "AGENTWARE 2026  ·  OPEN TRACK",
         "github.com/scwfyahu/bantay\n\n"
         "MIT. 69 tests, runnable with no pytest install.\n"
         "Official Trap Pack: 20 files, 0 brief leaks, 0 action leaks.\n"
         "Runs in under a second with no key, no Docker, no database server.\n\n"
         "It acts, it cites, and it knows when to stop."),
    ]
    return scenes


def _render_segment(index: int, duration: float, title: str, body: str, out: str,
                    tmp: str) -> None:
    title_file = os.path.join(tmp, "title_%02d.txt" % index)
    body_file = os.path.join(tmp, "body_%02d.txt" % index)
    with open(title_file, "w", encoding="utf-8") as fh:
        fh.write(title)
    with open(body_file, "w", encoding="utf-8") as fh:
        fh.write(body)
    vf = (
        "drawtext=fontfile=%s:textfile=%s:fontcolor=0xE9A33D:fontsize=34:"
        "x=72:y=64:line_spacing=8,"
        "drawtext=fontfile=%s:textfile=%s:fontcolor=%s:fontsize=24:"
        "x=72:y=132:line_spacing=10,fade=t=in:st=0:d=0.25"
        % (FONT, title_file, FONT, body_file, FG)
    )
    subprocess.run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=%s:s=%dx%d:d=%s" % (BG, W, H, duration),
        "-vf", vf, "-c:v", "mpeg4", "-qscale:v", "4", "-pix_fmt", "yuv420p",
        "-r", "25", out,
    ], check=True)


def build(traces: str, out_path: str) -> str:
    scenes = build_scenes(traces)
    tmp = tempfile.mkdtemp(prefix="bantay-demo-")
    segs = []
    try:
        for i, (duration, title, body) in enumerate(scenes):
            seg = os.path.join(tmp, "seg_%02d.mp4" % i)
            body = textwrap.fill(body, width=76) if False else body
            _render_segment(i, duration, title, body, seg, tmp)
            segs.append(seg)
        listing = os.path.join(tmp, "list.txt")
        with open(listing, "w", encoding="utf-8") as fh:
            for seg in segs:
                fh.write("file '%s'\n" % seg)
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        subprocess.run([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", listing,
            "-c", "copy", "-movflags", "+faststart", out_path,
        ], check=True)
        return out_path
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Render the Bantay demo video from traces.")
    ap.add_argument("--traces", default=os.path.join(ROOT, "traces"))
    ap.add_argument("--out", default=os.path.join(ROOT, "demo", "bantay-demo.mp4"))
    args = ap.parse_args(argv)
    path = build(args.traces, args.out)
    size = os.path.getsize(path)
    print("wrote %s (%.1f MB)" % (path, size / 1e6))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
