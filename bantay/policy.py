"""Risk classes, the single approval gate, the kill switch and the egress list.

Nothing here is advisory: the loop asks this module before every dispatch, and a
`False` means the call does not happen.
"""
from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlparse

from . import dosing

READ, MEDIUM, HIGH, IRREVERSIBLE = "read", "medium", "high", "irreversible"
RISK_ORDER = {READ: 0, MEDIUM: 1, HIGH: 2, IRREVERSIBLE: 3}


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
        if self.dry_run and RISK_ORDER[risk] >= RISK_ORDER[MEDIUM]:
            # Anything that writes is predicted, never dispatched. The first
            # implementation only deferred HIGH+, so --dry-run wrote real briefs.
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
        """Every stretch of ``text`` that reads as a drug order or dose.

        Delegates to :mod:`bantay.dosing`, which normalises confusables and
        invisible characters first.  Kept as a static method so callers do not
        need to change.
        """
        return dosing.find_doses(text)

    def text_allowed(self, text: str) -> tuple[bool, list[str]]:
        hits = self.dosing_hits(text)
        return (not hits), hits

    # --- egress -----------------------------------------------------------
    def host_allowed(self, url: str) -> bool:
        """HTTPS only (http on a listed loopback), no userinfo, no IP literals.

        The allowlist is exact-or-subdomain, compared after normalisation, so
        ``evil-generativelanguage.googleapis.com`` and
        ``generativelanguage.googleapis.com.evil.example`` both fail.  There is
        no unlisted exception, including loopback: a local stub has to be named
        like any other host.
        """
        try:
            parsed = urlparse(url)
        except ValueError:
            return False
        scheme = parsed.scheme.lower()
        if parsed.username or parsed.password:
            return False
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            return False
        entries = [e.strip().lower().lstrip(".").rstrip(".") for e in self.allowed_hosts]
        if host in ("127.0.0.1", "::1", "localhost"):
            return scheme in ("http", "https") and any(
                e in ("127.0.0.1", "::1", "localhost") for e in entries)
        if scheme != "https":
            return False
        if parsed.port not in (None, 443):
            return False
        try:
            ipaddress.ip_address(host)
            return False  # never allow a raw address, whatever the list says
        except ValueError:
            pass
        return any(host == e or host.endswith("." + e) for e in entries if e and "/" not in e)
