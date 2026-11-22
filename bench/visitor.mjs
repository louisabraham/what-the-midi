// What a new visitor of the page waits for, on each backend: open (info),
// then 2 searches of the page (web/src/lib/search/core.js, with the records of
// the results). Each visitor is a new Node process: empty caches and new
// connections (TLS), as a new tab.
//
//   node bench/visitor.mjs --server http://127.0.0.1:8765 --static <url> --sqlite <bucket url> --db <prefix>
//
// Options: --visitors (20), --queries (data/bench/all-queries.json), --reader
// (the built reduck-sqlite reader), --out (a JSON file).

import { execFileSync } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';

const { values: a } = parseArgs({
  options: {
    server: { type: 'string' }, static: { type: 'string' }, sqlite: { type: 'string' }, db: { type: 'string' },
    reader: { type: 'string', default: '../../reduck-sqlite/reader/dist/index.js' },
    queries: { type: 'string', default: 'data/bench/all-queries.json' }, visitors: { type: 'string', default: '20' },
    out: { type: 'string' }, one: { type: 'string' }, q: { type: 'string', multiple: true },
  },
});

// one visitor: --one <backend id>, --q <notes> twice; prints the times as JSON
if (a.one) {
  const { search } = await import('../web/src/lib/search/core.js');
  let t = performance.now();
  let b;
  if (a.one === 'server') b = (await import('../web/src/lib/search/backends/server.js')).serverBackend(a.server);
  if (a.one === 'static') b = await (await import('../web/src/lib/search/backends/static.js')).staticBackend(a.static);
  if (a.one === 'sqlite') {
    const reader = await import(a.reader);
    b = await (await import('../web/src/lib/search/backends/sqlite.js')).sqliteBackend(a.sqlite, a.db, { reader });
  }
  await b.info();
  const out = { open: performance.now() - t, searches: [] };
  for (const [i, q] of a.q.entries()) {
    const notes = q.split(' ').map(Number);
    t = performance.now();
    const r = await search(b, { notes, octave: i % 2 === 1, transpose: false });
    out.searches.push({ ms: performance.now() - t, files: r.files_total });
  }
  out.requests = b.stats?.requests;
  out.bytes = b.stats?.bytes;
  console.log(JSON.stringify(out));
  process.exit(0);
}

// {phrase}: the 4-note tokens of fts5.py, 8 hex digits each, one note more each
const notesOf = (phrase) => {
  const tokens = phrase.replace(/"/g, '').split(' ');
  const hex = (t, i) => parseInt(t.slice(2 * i, 2 * i + 2), 16);
  return [0, 1, 2, 3].map((i) => hex(tokens[0], i)).concat(tokens.slice(1).map((t) => hex(t, 3)));
};
// the page searches only queries of MIN_QUERY notes or more
const { MIN_QUERY } = await import('../web/src/lib/search/core.js');
const queries = JSON.parse(readFileSync(a.queries, 'utf8')).map((q) => notesOf(q.phrase)).filter((n) => n.length >= MIN_QUERY).map((n) => n.join(' '));
const backends = ['server', 'static', 'sqlite'].filter((id) => a[id]);
const self = fileURLToPath(import.meta.url);
const pct = (x, p) => [...x].sort((u, v) => u - v)[Math.min(x.length - 1, Math.floor(p * x.length))];
const report = {};
for (const id of backends) {
  const runs = [];
  for (let v = 0; v < Number(a.visitors); v++) {
    // the same 2 queries for visitor v on every backend
    const qs = [queries[(2 * v) % queries.length], queries[(2 * v + 1) % queries.length]];
    const args = [self, '--one', id, ...['server', 'static', 'sqlite', 'db', 'reader'].flatMap((k) => (a[k] ? [`--${k}`, a[k]] : []))];
    for (const q of qs) args.push('--q', q);
    runs.push(JSON.parse(execFileSync(process.execPath, args, { encoding: 'utf8' }).trim().split('\n').at(-1)));
  }
  const open = runs.map((r) => r.open);
  const first = runs.map((r) => r.open + r.searches[0].ms);
  const second = runs.map((r) => r.searches[1].ms);
  report[id] = {
    visitors: runs.length,
    open_ms: { p50: pct(open, 0.5), p90: pct(open, 0.9) },
    open_and_first_search_ms: { p50: pct(first, 0.5), p90: pct(first, 0.9) },
    second_search_ms: { p50: pct(second, 0.5), p90: pct(second, 0.9) },
    requests_p50: runs[0].requests === undefined ? null : pct(runs.map((r) => r.requests), 0.5),
    bytes_p50: runs[0].bytes === undefined ? null : pct(runs.map((r) => r.bytes), 0.5),
  };
  const r = report[id];
  console.log(`${id}: open ${r.open_ms.p50.toFixed(0)} ms, open + first search ${r.open_and_first_search_ms.p50.toFixed(0)} ms (p90 ${r.open_and_first_search_ms.p90.toFixed(0)}), second search ${r.second_search_ms.p50.toFixed(0)} ms (p90 ${r.second_search_ms.p90.toFixed(0)})`);
}
if (a.out) writeFileSync(a.out, JSON.stringify(report, null, 1));
