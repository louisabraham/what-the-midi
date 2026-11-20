"""Load the melodies of the full collection into the FTS5 table `m` of D1,
through POST /load of the Worker what-the-midi-d1. The rows have the numbers
of demo/sqlite-s3/build_db.py (most copied first). The Worker makes the tokens
and inserts each batch in one transaction (one FTS5 segment).

    uv run --no-project --with numpy python3 load_fts.py --check     # order against demo-all.sqlite
    uv run --no-project --with numpy python3 load_fts.py --notes 2000000 [--stop-after N]

Progress: results/load-progress.jsonl (one line per batch). A new run starts
after the last batch of that file. Stops at the first error: check the batch
before a new run (a contentless FTS5 table accepts the same rowid twice).
"""

import argparse
import gzip
import json
import os
import sqlite3
import struct
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
DB_DIR = REPO / "data/db-all"
URL = os.environ["D1_URL"] + "/load"  # the Worker, deployed with WRITES = true
PROGRESS = HERE / "results/load-progress.jsonl"
MAX_TOKENS = 932_000  # D1: a value has at most 8,388,640 bytes; 932,000 tokens = 8,387,999 bytes
MAX_NOTES = MAX_TOKENS + 3


def rows():
    """part and doc of each row (row r + 1 is melody order[r]), as build_db.py."""
    dirs = sorted(DB_DIR.glob("part-*"))
    starts = [np.load(d / "doc_starts.npy") for d in dirs]
    texts = [np.load(d / "text_exact.npy", mmap_mode="r") for d in dirs]
    copies_of = [np.load(d / "doc_copies.npy") for d in dirs]
    doc = np.concatenate([np.arange(len(s) - 1) for s in starts])
    part = np.concatenate([np.full(len(s) - 1, p, dtype=np.int8) for p, s in enumerate(starts)])
    copies = np.concatenate([copies_of[p][: len(s) - 1] for p, s in enumerate(starts)]).astype(np.int64)
    order = np.argsort(-copies, kind="stable")
    return dirs, starts, texts, part, doc, order


def check():
    dirs, starts, texts, part, doc, order = rows()
    names = [json.loads((d / "names.json").read_text()) for d in dirs]
    con = sqlite3.connect(f"file:{REPO / 'data/demo-all.sqlite'}?mode=ro&immutable=1", uri=True)
    rng = np.random.default_rng(1)
    sample = sorted(set(range(200)) | set(range(len(order) - 200, len(order))) | set(rng.integers(0, len(order), 2000).tolist()))
    bad = 0
    for r in sample:
        k = int(order[r])
        name = con.execute("SELECT name FROM files WHERE id = ?", (r + 1,)).fetchone()[0]
        bad += name != names[part[k]][doc[k]]
    print(f"{len(sample)} rows checked, {bad} names differ")
    return bad == 0


def batches(start_row, max_notes):
    """(first row, last row, records) from row start_row + 1."""
    _, starts, texts, part, doc, order = rows()
    recs, notes, first = [], 0, start_row + 1
    for r in range(start_row, len(order)):
        k = int(order[r])
        p, d = int(part[k]), int(doc[k])
        s = starts[p]
        a, b = int(s[d]), int(s[d + 1]) - 1
        n = min(b - a, MAX_NOTES)
        if recs and notes + n > max_notes:
            yield first, r, recs, notes
            recs, notes, first = [], 0, r + 1
        recs.append((r + 1, a, n, p, b - a))
        notes += n
    if recs:
        yield first, len(order), recs, notes


def body(recs, texts):
    out = bytearray()
    cut = []
    for rowid, a, n, p, full in recs:
        out += struct.pack("<II", rowid, n)
        out += texts[p][a: a + n].tobytes()
        if n < full:
            cut.append([rowid, full, n])
    return gzip.compress(bytes(out), 6), cut


def committed(recs, texts, key):
    """True if the longest melody of the batch is in the index (one of its tokens, with its rowid)."""
    rowid, a, n, p, _ = max(recs, key=lambda r: r[2])
    if n < 4:
        return False
    tok = texts[p][a: a + 4].tobytes().hex()
    req = urllib.request.Request(URL.replace("/load", "/admin"), method="POST", data=json.dumps({
        # rowid as a literal: D1 binds a JSON number as REAL, and FTS5 then ignores "rowid = ?"
        "sql": f"SELECT count(*) AS n FROM m WHERE m MATCH ? AND rowid = {int(rowid)}", "params": [f'"{tok}"']}).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "d1-loader"})
    for _ in range(5):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())["results"][0]["results"][0]["n"] > 0
        except Exception as e:
            print(f"  check failed: {e}", flush=True)
            time.sleep(20)
    raise SystemExit("cannot check the batch")


def post(data, key):
    req = urllib.request.Request(URL, data=data, method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/octet-stream", "User-Agent": "d1-loader"})
    t = time.time()
    with urllib.request.urlopen(req, timeout=120) as r:
        res = json.loads(r.read())
    res["wall_ms"] = round((time.time() - t) * 1000)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--notes", type=int, default=2_000_000, help="notes per batch")
    ap.add_argument("--stop-after", type=int, default=0, help="batches in this run (0: all)")
    ap.add_argument("--pause", type=float, default=1.0, help="seconds between batches")
    args = ap.parse_args()
    if args.check:
        sys.exit(0 if check() else 1)
    key = os.environ["LOAD_KEY"]  # the secret of the Worker
    done = [json.loads(line) for line in PROGRESS.open()] if PROGRESS.exists() else []
    start = done[-1]["last"] if done else 0
    texts = rows()[2]
    total = 4_190_187
    t0 = time.time()
    n_done = 0
    pause = args.pause
    with PROGRESS.open("a") as log:
        for first, last, recs, notes in batches(start, args.notes):
            data, cut = body(recs, texts)
            for attempt in range(8):
                try:
                    res = post(data, key)
                    break
                except Exception as e:
                    msg = getattr(e, "read", lambda: b"")().decode(errors="replace")[:300]
                    print(f"  rows {first}-{last}: {e} {msg}", flush=True)
                    if "overloaded" not in msg and "Network connection lost" not in msg and "timed out" not in str(e):
                        sys.exit(1)
                    time.sleep(20)
                    if committed(recs, texts, key):
                        print(f"  rows {first}-{last} are in the index: no retry", flush=True)
                        res = {"rows": last - first + 1, "duration": 0, "batch_ms": 0, "wall_ms": 0, "size_after": 0, "recovered": True}
                        break
                    pause = min(pause + 0.5, 5)
            else:
                sys.exit(1)
            if "error" in res or res.get("rows") != last - first + 1:
                print(f"ERROR batch rows {first}-{last}: {res}", flush=True)
                sys.exit(1)
            log.write(json.dumps({"first": first, "last": last, "notes": notes, "cut": cut, "pause": pause, **res}) + "\n")
            log.flush()
            n_done += 1
            el = time.time() - t0
            rate = (last - start) / el
            print(f"rows {first:,}-{last:,} ({last / total:.1%}) notes {notes:,} d1 {res['duration']:.0f} ms batch {res['batch_ms']} ms "
                  f"wall {res['wall_ms']} ms size {res['size_after'] / 1e9:.2f} GB pause {pause} | {el / 60:.1f} min", flush=True)
            if args.stop_after and n_done >= args.stop_after:
                return
            time.sleep(pause)


if __name__ == "__main__":
    main()
