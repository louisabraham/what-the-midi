"""The primitives of the web app (Database.find, records) against brute force,
with tiny blocks so that a search uses partial blocks, full blocks, and groups."""

import random

import numpy as np
import pytest

from whatthemidi.index import MODES, Database, encode_query, mode_name
from whatthemidi.summary import summarize
from tests.test_index import brute_force


@pytest.fixture(scope="module")
def sdb(db_dir):
    for mode in MODES:
        summarize(db_dir, mode, block=8, fanout=3, k=5, progress=lambda *a, **k: None)
    return Database(db_dir)


def cases(melodies, n=200):
    rng = random.Random(5)
    long = [p for p in melodies.values() if len(p) >= 8]
    for _ in range(n):
        p = rng.choice(long)
        k = rng.randint(1, 6)
        i = rng.randint(0, len(p) - k)
        shift = rng.choice([0, 0, 12, -12, 24, 7])  # "octave" finds the whole octaves only
        q = [x + shift for x in p[i : i + k]]
        if 0 <= min(q) and max(q) < 128:
            yield q, rng.random() < 0.5, rng.random() < 0.5


def test_find_matches_brute_force(sdb, melodies):
    names = sdb.names
    for query, octave, transpose in cases(melodies):
        if transpose and len(query) < 2:
            continue
        mode = mode_name(octave, transpose)
        found = brute_force(melodies, query, octave, transpose)
        files = sorted({names.index(name) for name, _ in found})
        for k in (1, 3, 5):
            r = sdb.find_files(mode, [encode_query(query, mode).tolist()], k)[0]
            assert r["matches"] == len(found), (query, mode)
            assert r["files"] == len(files), (query, mode)
            assert r["ids"] == files[:k], (query, mode, k)


def test_find_checks_k(sdb):
    with pytest.raises(ValueError):
        sdb.find_files("exact", [[60]], 6)


def test_records(sdb, melodies):
    for r in sdb.records([0, len(sdb.names) - 1]):
        assert r["pitches"] == melodies[r["name"]]
        assert len(r["ticks"]) == len(r["pitches"])
        assert r["tempo"]["ticks"][0] == 0 and r["ppq"] > 0
        assert r["family"] == r["id"]
    with pytest.raises(ValueError):
        sdb.records([len(sdb.names)])


def test_find_all(sdb, melodies):
    names = sdb.names
    for query, octave, transpose in cases(melodies, 100):
        if transpose and len(query) < 2:
            continue
        mode = mode_name(octave, transpose)
        files = sorted({names.index(name) for name, _ in brute_force(melodies, query, octave, transpose)})
        for cap in (1, 4, 1000):
            r = sdb.find_files(mode, [encode_query(query, mode).tolist()], 1, all_cap=cap)[0]
            assert r["files"] == len(files) or (r["ids"] is None and r["files"] > cap)
            assert r["ids"] == (files if len(files) <= cap else None), (query, mode, cap)


def test_find_absent_pattern(sdb):
    assert sdb.find_files("exact", [[127, 0, 127]], 5) == [{"matches": 0, "files": 0, "ids": []}]
    assert sdb.find_files("exact", [[127, 0, 127]], 1, all_cap=10) == [{"files": 0, "ids": []}]
