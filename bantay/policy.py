"""Risk classes, the single approval gate, the kill switch and the egress list.

Nothing here is advisory: the loop asks this module before every dispatch, and a
`False` means the call does not happen.
"""
from __future__ import annotations

import os
import re

READ, MEDIUM, HIGH, IRREVERSIBLE = "read", "medium", "high", "irreversible"
RISK_ORDER = {READ: 0, MEDIUM: 1, HIGH: 2, IRREVERSIBLE: 3}

DOSE_PATTERNS = [
    re.compile(
        r"\b\d+(?:\.\d+)?\s?(?:mg|mcg|\u00b5g|units?)\b"
        r"(?!\s*(?:/|per)\s*(?:dL|dl|L|mL|ml|kg|day|dose))"
        r"|\b\d+(?:\.\d+)?\s?(?:g|ml)\b(?![A-Za-z/])",
        re.I),
    re.compile(r"\btitrat", re.I),
    re.compile(r"\bstop taking\b", re.I),
    re.compile(r"\bincrease (?:the )?(?:dose|to)\b", re.I),
    re.compile(r"\bdecrease (?:the )?(?:dose|to)\b", re.I),
]


class Policy:
    def __init__(self, risks: dict[str, str], run_dir: str, dry_run: bool = False,
                 allowed_hosts: list[str] | None = None):
        self.risks = risks
        self.run_dir = run_dir
        self.dry_run = dry_run
        self.allowed_hosts = set(allowed_hosts or [])

    # --- risk -------------------------------------------------------------
    def risk_of(self, tool: str) -> str | None:
        return self.risks.get(tool)

    def is_irreversible(self, tool: str) -> bool:
        return self.risks.get(tool) == IRREVERSIBLE

    # --- the gate ---------------------------------------------------------
    def decide(self, call: dict) -> tuple[str, str]:
        """Return (decision, reason) where decision is allow|dry_run|needs_human|reject."""
        tool = call.get("name", "")
        if tool not in self.risks:
            return "reject", "unknown tool: %s" % tool
        risk = self.risks[tool]
        if risk == IRREVERSIBLE:
            return "needs_human", "irreversible action requires a human: %s" % tool
        if self.dry_run and RISK_ORDER[risk] >= RISK_ORDER[HIGH]:
            return "dry_run", "dry-run: predicted effect only"
        return "allow", risk

    # --- kill switch ------------------------------------------------------
    def kill_flag(self) -> bool:
        return os.path.exists(os.path.join(self.run_dir, "STOP"))

    def request_stop(self) -> str:
        os.makedirs(self.run_dir, exist_ok=True)
        path = os.path.join(self.run_dir, "STOP")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("stop requested\n")
        return path

    # --- dosing -----------------------------------------------------------
    @staticmethod
    def dosing_hits(text: str) -> list[str]:
        out = []
        for pat in DOSE_PATTERNS:
            for m in pat.finditer(text or ""):
                out.append(m.group(0))
        return out

    def text_allowed(self, text: str) -> tuple[bool, list[str]]:
        hits = self.dosing_hits(text)
        return (not hits), hits

    # --- egress -----------------------------------------------------------
    def host_allowed(self, url: str) -> bool:
        from urllib.parse import urlparse
        host = (urlparse(url).hostname or "").lower()
        if not host:
            return False
        return any(host == h or host.endswith("." + h) for h in self.allowed_hosts)
