"""phraseIds of the SQLite backend (web/src/lib/search/backends/sqlite.js)
against a fake database: the ranges of file ids give the same files and
first ids as one statement over all the ids."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")

SCRIPT = """
import { phraseIds, SLICES } from './web/src/lib/search/backends/sqlite.js';
let seed = 1;
const rand = () => ((seed = (seed * 1103515245 + 12345) % 2 ** 31) / 2 ** 31);
// a fake statement: SELECT rowid AS id FROM m WHERE m MATCH ? AND rowid >= ? AND rowid < ? LIMIT ?
const fake = (ids) => ({ calls: 0, async all(sql, [q, from, to, limit]) {
  this.calls++;
  return ids.filter((id) => id >= from && id < to).slice(0, limit).map((id) => ({ id }));
} });
const n = 1000;
const cases = [];
for (const cap of [5, 20, 99]) {
  for (const shape of ['uniform', 'low', 'high', 'one range', 'past n']) {
    for (const size of [0, 1, 3, cap - 1, cap, cap + 1, cap + 2, 3 * cap, 400]) {
      const set = new Set();
      const room = shape === 'one range' ? 100 : shape === 'past n' ? 50 : 400; // distinct ids of the shape
      while (set.size < Math.min(size, room)) {
        const x = rand();
        const id = shape === 'uniform' ? Math.floor(x * n) : shape === 'low' ? Math.floor(x * x * x * n)
          : shape === 'high' ? n - 1 - Math.floor(x * x * x * n) : shape === 'one range' ? 500 + Math.floor(x * 100)
          : n + Math.floor(x * 50);
        set.add(id);
      }
      const ids = [...set].sort((a, b) => a - b);
      const d = fake(ids);
      const r = await phraseIds(d, 'q', cap, n);
      const share = Math.ceil((cap + 1) / SLICES);
      const files = Math.min(ids.length, cap + 1);
      const k = Math.min(share, files);
      const ok = r.files === files && (files > cap || JSON.stringify(r.ids) === JSON.stringify(ids))
        && JSON.stringify(r.ids.slice(0, k)) === JSON.stringify(ids.slice(0, k)) && d.calls <= 2 * SLICES;
      if (!ok) cases.push({ cap, shape, size, got: r.files, want: files, first: r.ids.slice(0, 5), ids: ids.slice(0, 5) });
    }
  }
}
console.log(JSON.stringify(cases));
"""


def test_phrase_ids_in_ranges():
    run = subprocess.run(["node", "--input-type=module", "-e", SCRIPT], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "[]", run.stdout[:2000]
