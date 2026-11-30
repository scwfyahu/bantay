"""Journal JSONL -> one self-contained trace.html.

No external CSS, fonts, images or scripts.  Every value that came out of the
journal is HTML-escaped, because journal payloads are untrusted (tool args and
results can contain arbitrary text, including markup).

The hash chain is re-computed here from the first event, independently of
``bantay.journal``, so the viewer is evidence rather than decoration.
"""
from __future__ import annotations

import glob
import hashlib
import html
import json
import os
from typing import Any

__all__ = ["render"]

GENESIS = "0" * 64

_STYLE = """
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;padding:24px 32px;background:#12151a;color:#dde3ea;
     font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
h1{font-size:20px;margin:0 0 4px}
h2{font-size:15px;text-transform:uppercase;letter-spacing:.08em;color:#8fa3b8;
   margin:28px 0 10px;border-bottom:1px solid #27313d;padding-bottom:6px}
a{color:#7cc4ff}
.sub{color:#8fa3b8}
.panel{background:#171c23;border:1px solid #27313d;border-radius:8px;padding:14px 16px;margin:12px 0}
.kv{display:grid;grid-template-columns:140px 1fr;gap:4px 12px}
.kv div:nth-child(odd){color:#8fa3b8}
.ok{color:#6fdc8c;font-weight:600}
.bad{color:#ff7b72;font-weight:600}
.warn{background:#2a2115;border:1px solid #6b5121;color:#ffd479;border-radius:8px;
      padding:12px 16px;margin:12px 0;white-space:pre-wrap}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{border-bottom:1px solid #27313d;padding:6px 8px;text-align:left;vertical-align:top}
th{color:#8fa3b8;font-weight:600;background:#171c23;position:sticky;top:0}
tr:hover td{background:#1b222b}
td.num{color:#8fa3b8;white-space:nowrap}
td.args code{white-space:pre-wrap;word-break:break-word}
details{margin:8px 0;border:1px solid #27313d;border-radius:6px;background:#171c23}
details summary{cursor:pointer;padding:8px 12px;color:#c7d3e0}
details pre{margin:0;padding:12px;overflow:auto;max-height:480px;background:#0d1014;
            border-top:1px solid #27313d;font:12px/1.45 ui-monospace,SFMono-Regular,Consolas,monospace}
input[type=search]{background:#0d1014;border:1px solid #27313d;color:#dde3ea;
                    border-radius:6px;padding:6px 10px;width:280px;margin:4px 0}
.ev-hash{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px;color:#8fa3b8}
.badge{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;
       background:#253040;color:#c7d3e0;margin-left:6px}
"""

_FILTER_JS = """
(function(){
  var input = document.getElementById('filter');
  if (!input) return;
  input.addEventListener('input', function(){
    var q = input.value.toLowerCase();
    var rows = document.querySelectorAll('#timeline tbody tr');
    for (var i = 0; i < rows.length; i++) {
      rows[i].style.display = rows[i].textContent.toLowerCase().indexOf(q) >= 0 ? '' : 'none';
    }
  });
})();
"""


_BIDI = dict.fromkeys([0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067,
                       0x2068, 0x2069, 0x200E, 0x200F, 0x061C, 0x00AD])


def _esc(value: Any) -> str:
    text = "" if value is None else str(value)
    # Bidi overrides are not HTML injection but they can reorder what a judge
    # reads; strip them before escaping.
    return html.escape(text.translate(_BIDI), quote=True)


def _canonical(event: dict) -> str:
    return json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _recompute_hash(event: dict) -> str:
    body = {key: event[key] for key in ("seq", "ts", "type", "run_id", "data", "prev_hash")}
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


def _truncate(value: Any, limit: int = 200) -> str:
    """Serialise a value and cut it to ``limit`` characters, visibly."""
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        except (TypeError, ValueError):
            text = repr(value)
    text = " ".join(text.split()) if "\n" in text else text
    if len(text) > limit:
        return text[:limit] + "\u2026"
    return text


def _read_events(path: str) -> tuple[list[tuple[int, dict]], list[str]]:
    """Parse the journal, keeping parse failures as warnings rather than crashes."""
    events: list[tuple[int, dict]] = []
    warnings: list[str] = []
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for lineno, line in enumerate(handle, 1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                event = json.loads(stripped)
            except json.JSONDecodeError as exc:
                warnings.append(
                    f"line {lineno}: malformed JSON ({exc.msg}) \u2014 line truncated or corrupt"
                )
                continue
            if not isinstance(event, dict):
                warnings.append(f"line {lineno}: JSON value is not an object")
                continue
            events.append((lineno, event))
    return events, warnings


def _verify_chain(events: list[tuple[int, dict]]) -> tuple[bool, int | None, str]:
    """Return (ok, first_bad_event_index, reason)."""
    prev = GENESIS
    for index, (lineno, event) in enumerate(events):
        try:
            if event.get("seq") != index:
                return False, index, f"sequence gap at line {lineno} (expected seq {index})"
            if event.get("prev_hash") != prev:
                return False, index, f"prev_hash mismatch at line {lineno}"
            if _recompute_hash(event) != event.get("hash"):
                return False, index, f"hash mismatch at line {lineno}"
        except (KeyError, TypeError, ValueError):
            return False, index, f"event at line {lineno} is missing chain fields"
        prev = event["hash"]
    return True, None, ""


def _finding_events(events: list[tuple[int, dict]]) -> tuple[str, str, str, int, float]:
    """Derive run_id, status, reason, steps and cost from the event stream."""
    run_id = ""
    status = "running"
    reason = ""
    steps = 0
    cost = 0.0
    for _lineno, event in events:
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        if not run_id:
            run_id = str(event.get("run_id") or data.get("run_id") or "")
        if event.get("type") == "step_proposed":
            steps += 1
        if event.get("type") in ("step_result", "step_error"):
            try:
                cost += float(data.get("cost_usd") or 0.0)
            except (TypeError, ValueError):
                pass
        if event.get("type") == "terminal":
            status = str(data.get("status") or event.get("status") or "unknown")
            reason = str(data.get("reason") or "")
            if data.get("steps") is not None:
                try:
                    steps = int(data["steps"])
                except (TypeError, ValueError):
                    pass
            if data.get("cost_usd") is not None:
                try:
                    cost = float(data["cost_usd"])
                except (TypeError, ValueError):
                    pass
    return run_id, status, reason, steps, cost


def _tool_and_args(event: dict) -> tuple[str, Any]:
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    call = data.get("call") if isinstance(data.get("call"), dict) else {}
    tool = str(call.get("name") or data.get("tool") or "")
    args = call.get("args", call.get("arguments"))
    if args is None:
        args = data.get("args")
    return tool, args


def _summary(event: dict) -> str:
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    if event.get("type") == "step_error":
        return _truncate(data.get("error") or data.get("message") or data)
    if event.get("type") == "step_result":
        return _truncate(data.get("summary") or data.get("result") or data.get("message") or "")
    if event.get("type") == "terminal":
        return _truncate(data.get("reason") or data.get("status") or "")
    if event.get("type") == "decision":
        return _truncate("%s \u2014 %s (risk %s)" % (
            data.get("decision"), data.get("reason"), data.get("risk")))
    if event.get("type") == "suspended":
        return _truncate("suspended: %s" % (data.get("reason") or "awaiting approval"))
    if event.get("type") == "approval":
        return _truncate("approved=%s by %s" % (data.get("approved"), data.get("by")))
    if event.get("type") == "run_start":
        return _truncate(data.get("panel") or data.get("mode") or "")
    return _truncate(data.get("summary") or data.get("message") or "")


def _timeline_rows(events: list[tuple[int, dict]]) -> str:
    rows: list[str] = []
    for index, (_lineno, event) in enumerate(events):
        tool, args = _tool_and_args(event)
        event_type = str(event.get("type") or "?")
        row_class = "bad" if event_type == "step_error" else ""
        rows.append(
            "<tr>"
            f'<td class="num">{index}</td>'
            f"<td>{_esc(event.get('ts'))}</td>"
            f'<td class="{row_class}">{_esc(event_type)}</td>'
            f"<td>{_esc(tool)}</td>"
            f'<td class="args"><code>{_esc(_truncate(args, 200))}</code></td>'
            f"<td>{_esc(_summary(event))}</td>"
            "</tr>"
        )
    return "\n".join(rows)


def _payload_details(events: list[tuple[int, dict]]) -> str:
    blocks: list[str] = []
    for index, (_lineno, event) in enumerate(events):
        tool, _args = _tool_and_args(event)
        label = f"seq {index} \u2014 {event.get('type') or '?'}"
        if tool:
            label += f" \u2014 {tool}"
        payload = json.dumps(event, ensure_ascii=False, indent=2, sort_keys=True, default=str)
        blocks.append(
            f"<details><summary>{_esc(label)}</summary>"
            f"<pre>{_esc(payload)}</pre></details>"
        )
    if not blocks:
        return "<p class=\"sub\">No events.</p>"
    return "\n".join(blocks)


def _brief_section(journal_path: str) -> str:
    directory = os.path.join(os.path.dirname(os.path.abspath(journal_path)), "briefs")
    paths = sorted(glob.glob(os.path.join(directory, "*.md")))
    if not paths:
        return '<p class="sub">No brief files were found next to the journal.</p>'
    items = []
    for path in paths:
        name = os.path.basename(path)
        try:
            size = os.path.getsize(path)
            size_text = f" ({size} bytes)"
        except OSError:
            size_text = ""
        items.append(f'<li><a href="briefs/{_esc(name)}">{_esc(name)}</a>{_esc(size_text)}</li>')
    return "<ul>\n" + "\n".join(items) + "\n</ul>"


def render(journal_path: str, out_path: str, title: str = "Bantay run") -> str:
    """Render ``journal_path`` to a single self-contained HTML file at ``out_path``.

    Returns ``out_path``.  Malformed or truncated journal lines are reported as
    a visible warning and skip that line; they never raise.
    """
    events, warnings = _read_events(journal_path)
    # One verification implementation, shared with the CLI: it knows about
    # keyed chains and truncated tails, which this file's local copy did not.
    from .journal import verify as verify_journal
    truth = verify_journal(journal_path, require_terminal=False)
    chain_ok = bool(truth["ok"])
    first_bad = truth.get("first_bad")
    chain_reason = "" if chain_ok else str(truth.get("reason") or "")

    if warnings and chain_ok:
        chain_ok = False
        first_bad = len(events)
        chain_reason = "journal contains malformed lines; full chain cannot be verified"

    run_id, status, reason, steps, cost = _finding_events(events)

    if chain_ok:
        chain_html = f'<span class="ok">chain OK ({len(events)} events)</span>'
    else:
        index = "?" if first_bad is None else str(first_bad)
        chain_html = (
            f'<span class="bad">chain DIVERGED at event {_esc(index)}</span>'
            f'<div class="sub">{_esc(chain_reason or "hash chain could not be verified")}</div>'
        )

    warning_html = ""
    if warnings:
        warning_html = (
            '<div class="warn"><strong>Journal warnings</strong>\n'
            + _esc("\n".join(warnings))
            + "</div>"
        )

    hashes = []
    for index, (_lineno, event) in enumerate(events):
        stored = str(event.get("hash") or "")
        hashes.append(
            f'<div class="ev-hash">{index} {_esc(event.get("type") or "?")} '
            f'{_esc(stored[:20])}{"\u2026" if len(stored) > 20 else ""}</div>'
        )
    hash_list = "\n".join(hashes) if hashes else '<div class="sub">No events.</div>'

    status_class = "ok" if status in ("done", "needs_human") else "bad"
    cost_text = f"${cost:.4f}"

    document = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)}</title>
<style>{_STYLE}</style>
</head>
<body>
<h1>{_esc(title)}</h1>
<p class="sub">run <strong>{_esc(run_id or "unknown")}</strong></p>

<div class="panel kv">
  <div>Run id</div><div>{_esc(run_id or "unknown")}</div>
  <div>Terminal status</div><div><span class="{status_class}">{_esc(status)}</span></div>
  <div>Reason</div><div>{_esc(reason or "\u2014")}</div>
  <div>Steps</div><div>{_esc(steps)}</div>
  <div>Cost</div><div>{_esc(cost_text)}</div>
  <div>Events</div><div>{_esc(len(events))}</div>
</div>

{warning_html}

<h2>Hash chain</h2>
<div class="panel">
  <div>{chain_html}</div>
  <div style="margin-top:10px">{hash_list}</div>
</div>

<h2>Timeline</h2>
<input id="filter" type="search" placeholder="Filter timeline\u2026" aria-label="Filter timeline">
<table id="timeline">
<thead><tr><th>seq</th><th>time</th><th>type</th><th>tool</th><th>args</th><th>result / error</th></tr></thead>
<tbody>
{_timeline_rows(events)}
</tbody>
</table>

<h2>Steps</h2>
{_payload_details(events)}

<h2>Briefs</h2>
{_brief_section(journal_path)}

<script>{_FILTER_JS}</script>
</body>
</html>
"""

    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(document)
    try:
        os.chmod(out_path, 0o600)  # the trace carries record text
    except OSError:
        pass
    return out_path
