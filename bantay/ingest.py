"""Build a small SQLite FTS5 index over record narratives.

One index per data directory; rebuilt when the source directory is newer.
"""
from __future__ import annotations

import glob
import json
import os
import sqlite3


def index_path(data_dir: str) -> str:
    return os.path.join(data_dir, "search.db")


def _newest(src: str) -> float:
    newest = 0.0
    for path in glob.glob(os.path.join(src, "fhir", "*.json")):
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
