"""The SQLite databases of the web app (whatthemidi/sqlite_export.py): the
table short and the FTS5 phrases give the files of the suffix arrays."""

import json
import sqlite3

import numpy as np
import pytest

from conftest import write_midi
from whatthemidi import sqlite_export as se
from whatthemidi.index import MODES, build, open_database
from whatthemidi.summary import summarize

QUIET = lambda *a, **k: None  # noqa: E731


@pytest.fixture(scope="module")
def one_part(db_dir):
    for mode in MODES:
        summarize(db_dir, mode, block=8, fanout=3, k=5, progress=QUIET)
    return db_dir


@pytest.fixture(scope="module")
def two_parts(tmp_path_factory, melodies):
    """The same melodies in an index of 2 parts (part-000/, part-001/)."""
    root = tmp_path_factory.mktemp("parts")
    names = sorted(melodies)
    for k, half in enumerate((names[:15], names[15:])):
        for name in half:
            write_midi(root / f"midi-{k}" / name, [(False, [(240 * i, p) for i, p in enumerate(melodies[name])])])
        build(root / f"midi-{k}", root / "db" / f"part-{k:03d}", jobs=1, progress=False)
    offset = 0
    for k in range(2):
        part = root / "db" / f"part-{k:03d}"
        for mode in MODES:
            summarize(part, mode, offset, block=8, fanout=3, k=5, progress=QUIET)
        offset += len(json.loads((part / "names.json").read_text()))
    return root / "db"


def decode(blob):
    out, v, s = [], 0, 0
    for b in blob:
        v |= (b & 127) << s
        s += 7
        if b < 128:
            out.append(v)
            v = s = 0
    return np.cumsum(out).tolist()


def test_short_lengths():
    assert {m: se.short_lengths(m) for m in MODES} == {
        "exact": [4], "octave": [4], "transpose": [3], "transpose_octave": [3, 5]}


@pytest.mark.parametrize("parts", [False, True])
def test_short_rows_equal_find_files(one_part, two_parts, parts, monkeypatch):
    # small limits, so that both kinds of rows (all the ids, the first K) are checked
    monkeypatch.setattr(se, "SHORT_ALL", 3)
    monkeypatch.setattr(se, "K", 2)
    db = open_database(two_parts if parts else one_part)
    for mode in MODES:
        for length in range(1, 6):
            rows = list(se.short_rows(db, mode, length))
            # every pattern of the index, once, in order
            seen = set()
            for part in se.mode_texts(db):
                t = np.asarray(part.texts[mode])
                for i in range(len(t) - length + 1):
                    if (t[i : i + length] != se.SEP).all():
                        seen.add(bytes(t[i : i + length]).hex())
            assert [r[0] for r in rows] == sorted(seen)
            pats = [list(bytes.fromhex(p)) for p, _, _ in rows]
            first = db.find_files(mode, pats, 2)
            every = db.find_files(mode, pats, 1, all_cap=3)
            for (p, files, blob), f, e in zip(rows, first, every):
                assert files == f["files"], (mode, p)
                assert decode(blob) == (e["ids"] if e["ids"] is not None else f["ids"]), (mode, p)


def test_mode_database(tmp_path, one_part):
    db = open_database(one_part)
    for mode in ("exact", "transpose"):
        out = tmp_path / f"{mode}.sqlite"
        se.build_mode(db, out, mode, log=QUIET)
        con = sqlite3.connect(out)
        meta = dict(con.execute("SELECT key, value FROM meta"))
        assert int(meta["token"]) == se.TOKEN[mode]
        assert json.loads(meta["short"]) == se.short_lengths(mode)
        # phrases of the patterns of 6 to 9 notes of the index: the files of the suffix arrays
        t = np.asarray(db.texts[mode])
        checked = 0
        for length in range(se.TOKEN[mode], se.TOKEN[mode] + 4):
            for i in range(0, len(t) - length, 7):
                p = t[i : i + length]
                if (p == se.SEP).any():
                    continue
                q = '"' + se.tokens(p, se.TOKEN[mode]) + '"'
                ids = [r[0] for r in con.execute("SELECT rowid FROM m WHERE m MATCH ? ORDER BY rowid", (q,))]
                [f] = db.find_files(mode, [p.tolist()], 1, all_cap=10_000)
                assert ids == f["ids"], (mode, p)
                checked += 1
        assert checked > 100
