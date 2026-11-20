"""SQLite databases of the web app (web/src/lib/search/backends/sqlite.js),
read in the browser by the reduck-sqlite reader. One database per mode and
one of files, so that each fits in the 10 GB of a D1 database and a page
opens only the modes it searches:

    <name>-files.sqlite   files(id, family, record): the record of static.py
                          (name, metadata, pitches, ticks, tempo); meta(key, value)
    <name>-<mode>.sqlite  m: FTS5, one row per file (rowid = file id), one token per
                          TOKEN[mode] consecutive values of the mode, 2 hex digits each;
                          short(p, files, ids): the patterns shorter than a token

A query of L >= TOKEN values is the phrase of its L - TOKEN + 1 tokens: a
phrase matches only consecutive tokens, so it finds the same files as the
suffix array. The modes with 12 values have longer tokens: a token of 4
values would be in most files and its list of files would be megabytes.

short: for each pattern of 1 to TOKEN - 1 values in the index, the number of
files and their first K ids (all of them when they are at most SHORT_ALL),
computed with the summaries of the server (summary.py), so that every
backend gives the same files. ids: varints, the first id then the differences.
"""

import json
import sqlite3
import time
from pathlib import Path

import numpy as np

from .index import MODES, SEP, open_database
from .static import iter_records, varints
from .summary import K

TOKEN = {"exact": 4, "octave": 6, "transpose": 3, "transpose_octave": 6}
SHORT_ALL = 5_000  # = core.js SEED_FILES: the approximate search reads all the files of its seeds
BATCH = 20_000  # rows per transaction
HEX = np.frombuffer(b"0123456789abcdef", dtype=np.uint8)


def tokens(values: np.ndarray, w: int) -> str:
    """'3c3e4043 3e404345 ...': one token per w consecutive values."""
    v = np.asarray(values, dtype=np.uint8)
    n = len(v) - w + 1
    if n <= 0:
        return ""
    out = np.empty((n, 2 * w + 1), dtype=np.uint8)
    for j in range(w):
        out[:, 2 * j] = HEX[v[j : j + n] >> 4]
        out[:, 2 * j + 1] = HEX[v[j : j + n] & 15]
    out[:, -1] = ord(" ")
    return out.tobytes()[:-1].decode()


def ids_blob(ids) -> bytes:
    a = np.asarray(ids, dtype=np.int64)
    return varints(np.diff(a, prepend=0))[0].tobytes() if len(a) else b""


def mode_texts(db):
    """(text of the mode, doc_starts, first file id) of each part."""
    parts = db.parts if hasattr(db, "parts") else [db]
    return parts


def short_patterns(db, mode: str, length: int) -> np.ndarray:
    """The distinct patterns of `length` values in the index (rows of uint8)."""
    found = set()
    for part in mode_texts(db):
        t = np.asarray(part.texts[mode])
        n = len(t) - length + 1
        key = np.zeros(n, dtype=np.int64)
        ok = np.ones(n, dtype=bool)
        for j in range(length):
            key = key * 256 + t[j : j + n]
            ok &= t[j : j + n] != SEP
        found.update(np.unique(key[ok]).tolist())
    keys = np.array(sorted(found), dtype=np.int64)
    return np.stack([(keys >> (8 * (length - 1 - j))) & 255 for j in range(length)], axis=1).astype(np.uint8)


def build_mode(db, out: Path, mode: str, log=print) -> dict:
    started = time.time()
    out.unlink(missing_ok=True)
    con = sqlite3.connect(out, isolation_level=None)
    con.execute("PRAGMA journal_mode = OFF")
    con.execute("CREATE VIRTUAL TABLE m USING fts5(t, content='', columnsize=0)")
    con.execute("CREATE TABLE short (p TEXT PRIMARY KEY, files INTEGER NOT NULL, ids BLOB NOT NULL) WITHOUT ROWID")
    w = TOKEN[mode]
    file_id = 0
    for part in mode_texts(db):
        text, starts = part.texts[mode], part.doc_starts
        for a in range(0, len(starts) - 1, BATCH):
            con.execute("BEGIN")
            for i in range(a, min(a + BATCH, len(starts) - 1)):
                values = np.asarray(text[starts[i] : starts[i + 1] - 1])
                if mode.startswith("transpose"):
                    values = values[:-1]  # the last note has no interval
                con.execute("INSERT INTO m (rowid, t) VALUES (?, ?)", (file_id + i, tokens(values, w)))
            con.execute("COMMIT")
        file_id += len(starts) - 1
    log(f"  {mode}: {file_id:,} rows, {time.time() - started:.0f} s", flush=True)
    t = time.time()
    con.execute("INSERT INTO m (m) VALUES ('optimize')")
    log(f"  {mode}: optimize {time.time() - t:.0f} s", flush=True)
    t = time.time()
    rows = 0
    for length in range(1, w):
        patterns = short_patterns(db, mode, length)
        con.execute("BEGIN")
        for s in range(0, len(patterns), 1000):
            batch = patterns[s : s + 1000].tolist()
            first = db.find_files(mode, batch, K)
            every = db.find_files(mode, batch, 1, all_cap=SHORT_ALL)
            for p, f, e in zip(batch, first, every):
                ids = e["ids"] if e["ids"] is not None else f["ids"]
                con.execute("INSERT INTO short VALUES (?, ?, ?)", (bytes(p).hex(), f["files"], ids_blob(ids)))
        con.execute("COMMIT")
        rows += len(patterns)
    log(f"  {mode}: short, {rows:,} patterns, {time.time() - t:.0f} s", flush=True)
    con.execute("VACUUM")
    con.close()
    return {"mode": mode, "seconds": round(time.time() - started), "bytes": out.stat().st_size, "short": rows}


def build_files(src, db, out: Path, name: str, log=print) -> dict:
    started = time.time()
    out.unlink(missing_ok=True)
    con = sqlite3.connect(out, isolation_level=None)
    con.execute("PRAGMA journal_mode = OFF")
    con.execute("CREATE TABLE files (id INTEGER PRIMARY KEY, family INTEGER NOT NULL, record BLOB NOT NULL)")
    con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value)")
    sources = []
    con.execute("BEGIN")
    for i, _, family, data in iter_records(src, sources, log):
        con.execute("INSERT INTO files VALUES (?, ?, ?)", (i, family, data))
        if i % BATCH == BATCH - 1:
            con.execute("COMMIT")
            con.execute("BEGIN")
    con.execute("COMMIT")
    meta = {"name": name, "files": db.meta["files"], "notes": db.meta["notes"], "sources": json.dumps(sources),
            "tokens": json.dumps(TOKEN), "k": K, "short_all": SHORT_ALL}
    con.executemany("INSERT INTO meta VALUES (?, ?)", meta.items())
    con.execute("VACUUM")
    con.close()
    return {"files": db.meta["files"], "seconds": round(time.time() - started), "bytes": out.stat().st_size}


def build(src, out_dir, name, modes=MODES, files=True, progress=True) -> dict:
    """Writes <out_dir>/<name>-files.sqlite and <name>-<mode>.sqlite."""
    log = print if progress else (lambda *a, **k: None)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    db = open_database(src)
    stats = {}
    if files:
        stats["files"] = build_files(src, db, out_dir / f"{name}-files.sqlite", name, log)
    for mode in modes:
        stats[mode] = build_mode(db, out_dir / f"{name}-{mode}.sqlite", mode, log)
    return stats
