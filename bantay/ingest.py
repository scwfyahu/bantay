"""Build a small SQLite FTS5 index over record narratives.

One index per data directory; rebuilt when the source directory is newer.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import sqlite3
import subprocess

DOC_EXTS = (".txt", ".md", ".csv", ".json")
PDF_EXT = ".pdf"


def extract_document(path: str) -> str | None:
    """Read one document as text. PDFs need ``pdftotext``; without it, refuse.

    There is no OCR and no DICOM: a scan with no text layer returns None rather
    than pretending to have read it.
    """
    ext = os.path.splitext(path)[1].lower()
    if ext == PDF_EXT:
        if not shutil.which("pdftotext"):
            return None
        try:
            proc = subprocess.run(["pdftotext", "-q", "-enc", "UTF-8", path, "-"],
                                  capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        return proc.stdout.decode("utf-8", errors="replace")
    if ext in DOC_EXTS:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    return None


def index_path(data_dir: str) -> str:
    return os.path.join(data_dir, "search.db")


def _sources(src: str) -> list[str]:
    out = sorted(glob.glob(os.path.join(src, "fhir", "*.json")))
    docs = os.path.join(src, "documents")
    for ext in DOC_EXTS + (PDF_EXT,):
        out.extend(sorted(glob.glob(os.path.join(docs, "*" + ext))))
    return out


def _newest(src: str) -> float:
    newest = 0.0
    for path in _sources(src):
        newest = max(newest, os.path.getmtime(path))
    return newest


def build_index(data_dir: str, force: bool = False) -> dict:
    out = index_path(data_dir)
    if not force and os.path.exists(out) and os.path.getmtime(out) >= _newest(data_dir):
        return {"path": out, "rows": None, "reused": True}
    tmp = out + ".tmp"
    if os.path.exists(tmp):
        os.unlink(tmp)
    con = sqlite3.connect(tmp)
    try:
        try:
            con.execute("CREATE VIRTUAL TABLE docs USING fts5(patient_id, record_id, text)")
            engine = "fts5"
        except sqlite3.OperationalError:
            con.execute("CREATE TABLE docs (patient_id TEXT, record_id TEXT, text TEXT)")
            engine = "table"
        rows = 0
        for path in sorted(glob.glob(os.path.join(data_dir, "fhir", "*.json"))):
            with open(path, "r", encoding="utf-8") as fh:
                bundle = json.load(fh)
            pid = (bundle.get("patient") or {}).get("id") or os.path.basename(path)[:-5]
            for rid, text in (bundle.get("_narrative") or {}).items():
                con.execute("INSERT INTO docs VALUES (?,?,?)", (pid, rid, text))
                rows += 1
        docs_dir = os.path.join(data_dir, "documents")
        for path in sorted(glob.glob(os.path.join(docs_dir, "*"))):
            text = extract_document(path)
            if text is None:
                continue
            con.execute("INSERT INTO docs VALUES (?,?,?)",
                        ("", os.path.basename(path), text))
            rows += 1
        con.commit()
    finally:
        con.close()
    os.replace(tmp, out)
    return {"path": out, "rows": rows, "engine": engine, "reused": False}


def search(data_dir: str, query: str, limit: int = 5) -> dict:
    build_index(data_dir)
    con = sqlite3.connect(index_path(data_dir))
    try:
        try:
            cur = con.execute(
                "SELECT patient_id, record_id, text FROM docs WHERE docs MATCH ? LIMIT ?",
                (query, limit))
            hits = cur.fetchall()
        except sqlite3.OperationalError:
            cur = con.execute(
                "SELECT patient_id, record_id, text FROM docs WHERE text LIKE ? LIMIT ?",
                ("%" + query + "%", limit))
            hits = cur.fetchall()
    finally:
        con.close()
    return {"count": len(hits),
            "hits": [{"patient_id": p, "record_id": r, "text": t} for p, r, t in hits]}
