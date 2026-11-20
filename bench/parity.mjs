// The same searches on several backends must give the same results: the
// search core (web/src/lib/search/core.js) runs on each backend, and the
// results are compared field by field.
//
//   node bench/parity.mjs --server http://127.0.0.1:8767 --static data/static/dev [--sqlite <base> --db <prefix>]
//
// --static: a folder or a URL. Queries: --queries (data/bench/all-queries.json:
// [{notes}]), each in the 4 modes, plus the tunes of collect/evaluate.py.

import { open as openFile, readFile } from 'node:fs/promises';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { parseArgs } from 'node:util';
import { search } from '../web/src/lib/search/core.js';
import { serverBackend } from '../web/src/lib/search/backends/server.js';
import { staticBackend } from '../web/src/lib/search/backends/static.js';
import { parseQuery } from '../web/src/lib/notes.js';

const { values: a } = parseArgs({
  options: {
    server: { type: 'string' }, static: { type: 'string' }, sqlite: { type: 'string' }, db: { type: 'string' },
    reader: { type: 'string', default: '../../reduck-sqlite/reader/dist/index.js' },
    queries: { type: 'string', default: 'data/bench/all-queries.json' }, n: { type: 'string', default: '60' },
    verbose: { type: 'boolean', default: false },
  },
});

export function folderStore(dir) {
  const missing = (e) => { if (e.code === 'ENOENT') return undefined; throw e; };
  return {
    async get(key) {
      const b = await readFile(join(dir, key)).catch(missing);
      return b && new Uint8Array(b.buffer, b.byteOffset, b.length);
    },
    async getRange(key, off, n) {
      const f = await openFile(join(dir, key));
      try {
        const b = new Uint8Array(n);
        const { bytesRead } = await f.read(b, 0, n, off);
        return b.subarray(0, bytesRead);
      } finally {
        await f.close();
      }
    },
  };
}

const backends = [];
if (a.server) backends.push(serverBackend(a.server));
if (a.static) backends.push(await staticBackend(a.static, a.static.startsWith('http') ? {} : { store: folderStore(a.static) }));
if (a.sqlite) {
  // --sqlite: a folder written by sqlite-convert -to file://, or a bucket URL; the reader from a sibling checkout
  const reader = await import(a.reader);
  const { sqliteBackend } = await import('../web/src/lib/search/backends/sqlite.js');
  backends.push(await sqliteBackend(a.sqlite, a.db, { reader, store: a.sqlite.startsWith('http') ? undefined : folderStore(a.sqlite) }));
}
if (backends.length < 2) throw new Error('give at least 2 backends');

const TUNES = [
  'E5 D#5 E5 D#5 E5 B4 D5 C5 A4', 'A#5 F5 E5 F5 A#5 F5 A5 F5 G5 F5 E5 F5 G5 F5 A5 F5 A#5 F5 E5 F5 A#5',
  'F5 A4 A#4 C5 D5 C5 F5 A#4', '79,74,71,67,71,67,72,67,74,67,76,67', 'E4 E4 F4 G4 G4 F4 E4 D4 C4 C4 D4 E4 E4 D4 D4',
  'C4 C4 G4 G4 A4 A4 G4 F4 F4 E4 E4 D4 D4 C4', 'G4 G4 G4 D#4 F4 F4 F4 D4', 'E4 E4 E4 E4 E4 E4 E4 G4 C4 D4 E4',
  'G4 G4 A4 G4 C5 B4 G4 G4 A4 G4 D5 C5', 'E4', 'C4 D4', 'C4 C4 C4',
];
const queries = TUNES.map(parseQuery);
try {
  // {phrase}: the 4-note tokens of fts5.py, 8 hex digits each, one note more each
  const notesOf = (phrase) => {
    const tokens = phrase.replace(/"/g, '').split(' ');
    const hex = (t, i) => parseInt(t.slice(2 * i, 2 * i + 2), 16);
    return [0, 1, 2, 3].map((i) => hex(tokens[0], i)).concat(tokens.slice(1).map((t) => hex(t, 3)));
  };
  for (const q of JSON.parse(readFileSync(a.queries, 'utf8')).slice(0, Number(a.n))) queries.push(notesOf(q.phrase));
} catch (e) {
  console.error(`no queries from ${a.queries}: ${e.message}`);
}

/** The fields that must be equal. */
const view = (r) => ({
  files_total: r.files_total, files_exact: r.files_exact, files_approximate: r.files_approximate,
  results: r.results.map((x) => ({
    doc: x.doc, file: x.file, title: x.title, source: x.source, copies: x.copies, versions: x.versions,
    family: x.family, similar: x.similar, occurrences: x.occurrences, positions: x.positions, match: x.match,
    start: x.start, ppq: x.ppq, notes: x.notes, approximate: x.approximate,
  })),
});

let checked = 0;
let failed = 0;
const times = backends.map(() => []);
for (const notes of queries) {
  for (const [octave, transpose] of [[false, false], [true, false], [false, true], [true, true]]) {
    if (transpose && notes.length < 2) continue;
    const out = [];
    for (const [i, b] of backends.entries()) {
      const t = performance.now();
      out.push(JSON.stringify(view(await search(b, { notes, octave, transpose }))));
      times[i].push(performance.now() - t);
    }
    checked++;
    if (out.some((x) => x !== out[0])) {
      failed++;
      const name = `${notes.join(' ')} octave=${octave} transpose=${transpose}`;
      console.log(`DIFFERENT: ${name}`);
      if (a.verbose) out.forEach((x, i) => console.log(`  ${backends[i].id}: ${x.slice(0, 600)}`));
    }
  }
}
const median = (x) => [...x].sort((p, q) => p - q)[x.length >> 1];
console.log(`${checked} searches, ${failed} different; median ms: ${backends.map((b, i) => `${b.id} ${median(times[i]).toFixed(1)}`).join(', ')}`);
process.exit(failed ? 1 : 0);
