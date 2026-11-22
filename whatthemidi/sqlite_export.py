"""SQLite databases of the web app (web/src/lib/search/backends/sqlite.js),
read in the browser by the reduck-sqlite reader. One database per mode and
one of files, so that each fits in the 10 GB of a D1 database and a page
opens only the modes it searches:

    <name>-files.sqlite   files(id, family, record): the record of static.py
                          (name, metadata, pitches, ticks, tempo); meta(key, value)
    <name>-<mode>.sqlite  m: FTS5, one row per file (rowid = file id), one token per
                          TOKEN[mode] consecutive values of the mode, 2 hex digits each;
                          short(p, files, ids): some patterns shorter than a token;
                          meta(key, value): token (the width), short (its lengths)

A query of L >= TOKEN values is the phrase of its L - TOKEN + 1 tokens: a
phrase matches only consecutive tokens, so it finds the same files as the
suffix array. Tokens are 6 notes long (5 intervals in "transpose", 6
intervals in "transpose_octave"): a token of 4 notes is in up to 1.2 M files,
and a phrase reads the list of files of each of its tokens (13.5 MB for Happy
Birthday in any key, against 170 KB with 6-note tokens). So the page needs
queries of at least MIN_NOTES notes.

short: the patterns of the lengths of short_lengths(): the pieces of the
approximate search (SEED_NOTES notes) and the queries shorter than a token
("transpose_octave": 6 notes are 5 intervals). For each pattern in the index,
the number of files and their first K ids (all of them when they are at most
SHORT_ALL), the same files as the suffix arrays of the server. ids: varints,
the first id then the differences.
"""

import json
import sqlite3
import time
from pathlib import Path

import numpy as np

from .index import MODES, SEP, open_database
from .static import iter_records, varints
from .summary import K

TOKEN = {"exact": 6, "octave": 6, "transpose": 5, "transpose_octave": 6}
MIN_NOTES = 6  # = core.js MIN_QUERY: the page does not search shorter queries
SEED_NOTES = 4  # = the pieces of the approximate search of core.js
DOC_BITS = 24  # bits of a file id in the keys of short_rows()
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
    """The parts of the index (one part: the database)."""
    return db.parts if hasattr(db, "parts") else [db]


def short_lengths(mode: str) -> list[int]:
    """The lengths (in values) of the patterns of the table short."""
    values = (lambda notes: notes - 1) if mode.startswith("transpose") else (lambda notes: notes)
    lengths = {values(SEED_NOTES)} | set(range(values(MIN_NOTES), TOKEN[mode]))
    assert max(lengths) < TOKEN[mode]
    return sorted(lengths)


def short_rows(db, mode: str, length: int):
    """(pattern, files, ids) of each pattern of `length` values in the index:
    the number of files that contain it, and the varints of all their ids
    when they are at most SHORT_ALL, else of the first K. The files of
    db.find_files(), from one sort of all the (pattern, file) pairs."""
    assert 8 * length + DOC_BITS <= 64
    pairs, offset = [], 0
    for part in mode_texts(db):
        t = np.asarray(part.texts[mode])
        starts = np.asarray(part.doc_starts)
        n = len(t) - length + 1
        key = np.zeros(n, dtype=np.uint64)
        ok = np.ones(n, dtype=bool)
        for j in range(length):
            key <<= np.uint64(8)
            key |= t[j : j + n]
            ok &= t[j : j + n] != SEP
        doc = np.repeat(np.arange(offset, offset + len(starts) - 1, dtype=np.uint32), np.diff(starts))[:n]
        key = key[ok]
        key <<= np.uint64(DOC_BITS)
        key |= doc[ok]
        del doc, ok
        pairs.append(key)
        offset += len(starts) - 1
    assert offset < 1 << DOC_BITS
    pairs = np.concatenate(pairs)
    pairs.sort()
    pairs = pairs[np.r_[True, pairs[1:] != pairs[:-1]]]
    pattern = pairs >> np.uint64(DOC_BITS)
    ids = (pairs & np.uint64((1 << DOC_BITS) - 1)).astype(np.int64)
    del pairs
    first = np.flatnonzero(np.r_[True, pattern[1:] != pattern[:-1]])
    pattern = pattern[first]
    files = np.diff(np.r_[first, len(ids)])
    keep = np.where(files <= SHORT_ALL, files, np.minimum(files, K))
    ids = ids[np.arange(len(ids)) - np.repeat(first, files) < np.repeat(keep, files)]
    del first
    group = np.r_[0, np.cumsum(keep)]
    deltas = np.diff(ids, prepend=0)
    deltas[group[:-1]] = ids[group[:-1]]
    data, nbytes = varints(deltas)
    del ids, deltas
    bound = np.r_[0, np.cumsum(nbytes)][group]
    width = 2 * length
    for g in range(len(pattern)):
        yield f"{int(pattern[g]):0{width}x}", int(files[g]), data[bound[g] : bound[g + 1]].tobytes()


def build_mode(db, out: Path, mode: str, log=print) -> dict:
    started = time.time()
    out.unlink(missing_ok=True)
    con = sqlite3.connect(out, isolation_level=None)
    con.execute("PRAGMA journal_mode = OFF")
    w, lengths = TOKEN[mode], short_lengths(mode)
    # first: its page is near the start of the file, read with the schema at open
    con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value)")
    con.executemany("INSERT INTO meta VALUES (?, ?)", [("token", w), ("short", json.dumps(lengths))])
    con.execute("CREATE VIRTUAL TABLE m USING fts5(t, content='', columnsize=0)")
    con.execute("CREATE TABLE short (p TEXT PRIMARY KEY, files INTEGER NOT NULL, ids BLOB NOT NULL) WITHOUT ROWID")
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
    for length in lengths:
        con.execute("BEGIN")
        con.executemany("INSERT INTO short VALUES (?, ?, ?)", short_rows(db, mode, length))
        con.execute("COMMIT")
    rows = con.execute("SELECT COUNT(*) FROM short").fetchone()[0]
    log(f"  {mode}: short, {rows:,} patterns of {lengths} values, {time.time() - t:.0f} s", flush=True)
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
