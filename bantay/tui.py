"""Live monitor: one line per step, rich table when available, plain otherwise."""
from __future__ import annotations

import json
import time

try:  # optional
    from rich.console import Console
    _HAS_RICH = True
except Exception:  # pragma: no cover - exercised only without rich
    _HAS_RICH = False


def _short(value, limit: int = 120) -> str:
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    else:
        text = str(value)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


class Printer:
    def __init__(self, quiet: bool = False):
        self.quiet = quiet
        self.console = Console() if (_HAS_RICH and not quiet) else None
        self.t0 = time.time()

    def _line(self, text: str, style: str | None = None) -> None:
        if self.quiet:
            return
        if self.console is not None:
            self.console.print(text, style=style, highlight=False, soft_wrap=True)
        else:
            print(text, flush=True)

    def step(self, seq: int, name: str, args: dict, result: dict,
             cost: float = 0.0) -> None:
        if self.quiet:
            return
        elapsed = time.time() - self.t0
        ok = bool(result.get("ok")) if isinstance(result, dict) else True
        mark = "\u2713" if ok else "\u2717"
        extra = ""
        if isinstance(result, dict):
            err = result.get("error")
            if isinstance(err, str):
                extra = err[:110]
            elif isinstance(err, dict):
                extra = str(err.get("message", ""))[:110]
            elif result.get("data") is not None:
                data = result["data"]
                if isinstance(data, dict):
                    interesting = {k: v for k, v in data.items()
                                   if k in ("count", "found", "task_id", "deduped", "rendered",
                                            "dropped", "message", "distance_km", "patient_id")}
                    if interesting:
                        extra = _short(interesting, 110)
        self._line("%5.1fs %3d %s %-18s %-34s %-34s $%.4f" % (
            elapsed, seq, mark, name, _short(args, 34), extra, cost))

    def proposed(self, seq: int, name: str, args: dict, risk: str | None) -> None:
        """Write the in-progress line *before* the tool runs.

        The first version printed only after a tool returned, so a hung or
        cancelled call left the screen silent.
        """
        if self.quiet:
            return
        elapsed = time.time() - self.t0
        self._line("%5.1fs %3d \u2192 %-18s %-34s risk=%s" % (
            elapsed, seq, name, _short(args, 34), risk or "?"), style="dim")

    def note(self, text: str) -> None:
        self._line(text)

    def done(self, status: str, reason: str, run_dir: str) -> None:
        elapsed = time.time() - self.t0
        self._line("\n%s  %s  (%.1fs)\n%s" % (status.upper(), reason, elapsed, run_dir),
                   style="green" if status == "done" else "yellow")
