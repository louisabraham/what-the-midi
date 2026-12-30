"""The static index (whatthemidi/static.py) read by web/src/lib/static-index.js
must give the numbers of files and the first files of a brute-force search, in
the 3 modes ("octave" in the exact tree), and the records of the files."""

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from tests.conftest import write_midi
from tests.test_index import brute_force
from whatthemidi import static
from whatthemidi.index import MODES, encode_query
from whatthemidi.index import build as build_index
from whatthemidi.static import build

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
MODE = {(0, 0): "exact", (1, 0): "octave", (0, 1): "transpose"}


@pytest.fixture(scope="module")
def two_parts(tmp_path_factory, melodies):
    """The same melodies in an index of 2 parts (part-000/, part-001/)."""
    root = tmp_path_factory.mktemp("parts")
    names = sorted(melodies)
    for k, half in enumerate((names[:15], names[15:])):
        for name in half:
            write_midi(root / f"midi-{k}" / name, [(False, [(240 * i, p) for i, p in enumerate(melodies[name])])])
        build_index(root / f"midi-{k}", root / "db" / f"part-{k:03d}", jobs=1, progress=False)
    return root / "db"


def names_of(src):
    parts = sorted(Path(src).glob("part-*")) or [Path(src)]
    return [n for d in parts for n in json.loads((d / "names.json").read_text())]


def expected(melodies, names, k):
    """Queries in the 4 modes with their brute-force files and first k file ids."""
    import random

    rng = random.Random(3)
    long = [p for p in melodies.values() if len(p) >= 8]
    qs = [p[i : i + n] for p in (rng.choice(long) for _ in range(120))
          for n in [rng.randint(1, min(len(p), 12))] for i in [rng.randint(0, len(p) - n)]]
    qs += [[rng.choice([48, 60, 62, 64, 67, 72]) for _ in range(rng.randint(1, 6))] for _ in range(40)]
    qs += [[60] * n for n in (1, 2, 3, 8, 64)] + [[0], [127], [61, 61]]
    qs += [[x + s for x in q] for q in qs[:60] for s in (12, -12) if 0 <= min(q) + s and max(q) + s < 128]
    rows = []
    for q in qs:
        for (octave, transpose), mode in MODE.items():
            if transpose and len(q) < 2:
                continue
            found = brute_force(melodies, q, octave, transpose)
            ids = sorted({names.index(name) for name, _ in found})
            # "octave": files with the query at 2 octaves, that a sum of the shifts would count twice
            twice = len(ids) < len({(name, pitches[i] - q[0]) for name, i in found for pitches in [melodies[name]]})
            rows.append({"mode": mode, "notes": encode_query(q, mode).tolist(), "matches": len(found),
                         "files": len(ids), "ids": ids[:k], "all": ids, "twice": octave and twice})
    return rows


def run_node(out, rows, tmp_path, k, options=None):
    queries = tmp_path / "queries.json"
    queries.write_text(json.dumps(rows))
    script = f"""
        import {{ readFileSync }} from 'node:fs';
        import {{ StaticIndex }} from './web/src/lib/static-index.js';
        import {{ open, readFile }} from 'node:fs/promises';
        const dir = {json.dumps(str(out))};
        const store = {{
          get: async (key) => new Uint8Array(await readFile(dir + '/' + key)),
          getRange: async (key, off, n) => {{
            const f = await open(dir + '/' + key); const b = new Uint8Array(n);
            await f.read(b, 0, n, off); await f.close(); return b;
          }},
        }};
        const ix = await StaticIndex.open(store, {json.dumps(options or {})});
        const out = [];
        for (const q of JSON.parse(readFileSync({json.dumps(str(queries))}, 'utf8'))) {{
          const r = await ix.find(q.mode, q.notes, {k});
          const all = await ix.findAll(q.mode, q.notes, 6);
          out.push({{ ...r, all }});
        }}
        const records = await ix.records([0, ix.manifest.files - 1]);
        console.log(JSON.stringify({{ out, records }}));
    """
    run = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def check(src, out, melodies, tmp_path, k, options=None):
    names = names_of(src)
    rows = expected(melodies, names, k)
    assert sum(r["files"] > 0 for r in rows) > 300
    assert sum(r["twice"] for r in rows) > 5  # dupo is checked
    got = run_node(out, rows, tmp_path, k, options)
    for want, r in zip(rows, got["out"]):
        assert (r["matches"], r["files"], r["ids"]) == (want["matches"], want["files"], want["ids"]), want
        assert r["all"]["files"] == want["files"] or (r["all"]["ids"] is None and want["files"] > 6), want
        assert r["all"]["ids"] == (want["all"] if want["files"] <= 6 else None), want
    for rec in got["records"]:
        assert rec["pitches"] == melodies[rec["name"]]
        assert len(rec["ticks"]) == len(rec["pitches"]) and rec["ticks"] == sorted(rec["ticks"])
        assert rec["ppq"] > 0 and rec["tempo"]["ticks"][0] == 0
        assert rec["label"] == "melody"  # the track name (tests/conftest.py)


@pytest.mark.parametrize("leaf, fanout, key_min, part_bytes, k", [
    (4, 3, 0, 64, 3),  # many levels, many children between 2 leaves, many parts
    (16, 4, 5, 1 << 20, 5),
    (4096, 256, 0, 64 << 20, 50),  # the default: one leaf
])
def test_reader_equals_brute_force(tmp_path, db_dir, melodies, leaf, fanout, key_min, part_bytes, k):
    out = tmp_path / "static"
    build(db_dir, out, leaf=leaf, fanout=fanout, key_min=key_min, part_bytes=part_bytes, k=k, progress=False)
    assert set(json.loads((out / "manifest.json").read_text())["modes"]) == set(MODES)
    check(db_dir, out, melodies, tmp_path, k)
    check(db_dir, out, melodies, tmp_path, k, {"cacheBytes": 0})  # each new entry removes the others
    one = tmp_path / "one"
    static.pack(out, one)
    assert {f.name for f in one.iterdir()} == {"index.bin", "manifest.json"}
    check(db_dir, one, melodies, tmp_path, k)


def test_two_parts_and_groups(tmp_path, two_parts, melodies, monkeypatch):
    """An index of 2 parts gives one static index of all the files, also
    when the dup pairs are sorted in many groups of files."""
    import whatthemidi.summary as summary

    monkeypatch.setattr(summary, "GROUP", 100)
    out = tmp_path / "static"
    stats = build(two_parts, out, leaf=16, fanout=4, part_bytes=256, k=4, progress=False)
    assert stats["notes"] == sum(len(p) + 1 for p in melodies.values() if p)
    assert sum(stats["bytes"].values()) == stats["total_bytes"] - (out / "manifest.json").stat().st_size
    check(two_parts, out, melodies, tmp_path, 4)


def test_store_keeps_the_address_of_a_redirect():
    """After a redirect, the range GETs go to the new address; when it fails
    (an error or no answer), the store asks the host again."""
    script = """
        import { httpStore } from './web/src/lib/static-index.js';
        const calls = [];
        let n = 0, old = null;
        const fetch = async (url, init) => {
          calls.push(url);
          const direct = url.startsWith('cdn');
          if (url === 'cdn/a?1') { if (old === 'error') return { ok: false, status: 403, statusText: '' }; if (old) throw new TypeError('network'); }
          const [from, to] = init.headers.Range.match(/\\d+/g).map(Number);
          const b = Uint8Array.from({ length: to - from + 1 }, (_, i) => from + i);
          return { ok: true, status: 206, redirected: !direct, url: direct ? url : `cdn/a?${++n}`, arrayBuffer: async () => b.buffer };
        };
        const out = [];
        for (old of [null, 'error', 'network']) {
          calls.length = n = 0;
          const store = httpStore('host/', { fetch });
          const now = old; old = null;
          const got = [await store.getRange('a', 0, 2), await store.getRange('a', 5, 2)];
          old = now;
          got.push(await store.getRange('a', 7, 2), await store.getRange('a', 9, 1));
          out.push({ calls: [...calls], got: got.map((b) => [...b]) });
        }
        console.log(JSON.stringify(out));
    """
    run = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    good, *failed = json.loads(run.stdout)
    assert good["calls"] == ["host/a"] + ["cdn/a?1"] * 3
    for r in failed:
        assert r["calls"] == ["host/a", "cdn/a?1", "cdn/a?1", "host/a", "cdn/a?2"]
    assert all(r["got"] == [[0, 1], [5, 6], [7, 8], [9]] for r in (good, *failed))


def test_modes_one_at_a_time(tmp_path, db_dir):
    out = tmp_path / "static"
    build(db_dir, out, modes=["transpose"], leaf=8, fanout=4, progress=False)
    build(db_dir, out, modes=["exact"], leaf=8, fanout=4, progress=False)
    assert set(json.loads((out / "manifest.json").read_text())["modes"]) == {"exact", "transpose"}


def test_varints():
    values = np.array([0, 1, 127, 128, 300, 2**21, 2**28 + 5, 2**34], dtype=np.uint64)
    data, nbytes = static.varints(values)
    out, o = [], 0
    for n in nbytes:
        v = sum((int(b) & 0x7F) << (7 * j) for j, b in enumerate(data[o : o + n]))
        out.append(v)
        o += n
    assert out == values.tolist()


def test_upload_sends_the_same_files(tmp_path, db_dir, monkeypatch):
    """build(upload=...) sends every file of a normal build and deletes the
    parts; the copies on the bucket are the same bytes."""
    local, out, bucket = tmp_path / "local", tmp_path / "out", tmp_path / "bucket"
    build(db_dir, local, leaf=8, fanout=4, part_bytes=256, progress=False)
    real_run = subprocess.run

    def fake_cp(cmd, **kw):
        if cmd[:3] != ["aws", "s3", "cp"]:
            return real_run(cmd, **kw)
        dest = bucket / cmd[-1].removeprefix("s3://b/x/")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cmd[-2], dest)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(static.subprocess, "run", fake_cp)
    stats = build(db_dir, out, leaf=8, fanout=4, part_bytes=256, progress=False, upload="s3://b/x/")

    def files(d):
        return {f.relative_to(d).as_posix(): f.read_bytes() for f in d.rglob("*") if f.is_file()}

    sent, kept = files(bucket), files(out)
    assert set(kept) == {"manifest.json", "build.json"}
    want = files(local)
    assert set(sent) == set(want)
    assert all(sent[k] == want[k] for k in want if k != "build.json")
    assert stats["total_bytes"] == json.loads(want["build.json"])["total_bytes"]
