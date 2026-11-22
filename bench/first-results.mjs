// New-visitor searches on the SQLite backend, in the modes "exact" and "any key":
// each (query, mode) runs in a new Node process (empty caches, new connections):
// open, then one search of the page (web/src/lib/search/core.js). Measures the
// time to the exact results (the page shows them first) and to the approximate
// ones, with the GETs and bytes.
//
//   node bench/first-results.mjs --sqlite <bucket url> --db <prefix> [--n 40] [--out file.json]
//
// Queries: every k-th query of 6 notes or more of --queries
// (data/bench/all-queries.json), then Happy Birthday.

import { execFileSync } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';

const { values: a } = parseArgs({
  options: {
    sqlite: { type: 'string' }, db: { type: 'string' }, n: { type: 'string', default: '40' }, out: { type: 'string' },
    reader: { type: 'string', default: '../../reduck-sqlite/reader/dist/index.js' },
    queries: { type: 'string', default: 'data/bench/all-queries.json' },
    one: { type: 'string' }, transpose: { type: 'boolean', default: false },
  },
});

// one search: --one <notes>; prints the times as JSON
if (a.one) {
  const { search } = await import('../web/src/lib/search/core.js');
  const { sqliteBackend } = await import('../web/src/lib/search/backends/sqlite.js');
  const reader = await import(a.reader);
  let t = performance.now();
  const b = await sqliteBackend(a.sqlite, a.db, { reader });
  await b.info();
  const open = performance.now() - t;
  const [g0, b0] = [b.stats.requests, b.stats.bytes];
  t = performance.now();
  const r = await search(b, { notes: a.one.split(' ').map(Number), transpose: a.transpose, approximate: 'later' });
  const ms = performance.now() - t;
  const [gets, bytes] = [b.stats.requests - g0, b.stats.bytes - b0];
  const full = r.more ? await r.more() : r;
  console.log(JSON.stringify({
    open, ms, gets, bytes, files: r.files_total,
    all_ms: performance.now() - t, all_gets: b.stats.requests - g0, approximate: full.files_approximate,
  }));
  process.exit(0);
}

const { MIN_QUERY } = await import('../web/src/lib/search/core.js');
// {phrase}: the 4-note tokens of fts5.py, 8 hex digits each, one note more each
const notesOf = (phrase) => {
  const tokens = phrase.replace(/"/g, '').split(' ');
  const hex = (t, i) => parseInt(t.slice(2 * i, 2 * i + 2), 16);
  return [0, 1, 2, 3].map((i) => hex(tokens[0], i)).concat(tokens.slice(1).map((t) => hex(t, 3)));
};
const all = JSON.parse(readFileSync(a.queries, 'utf8')).map((q) => notesOf(q.phrase)).filter((q) => q.length >= MIN_QUERY);
const step = Math.max(1, Math.floor(all.length / Number(a.n)));
const queries = all.filter((_, i) => i % step === 0).slice(0, Number(a.n));
queries.push([67, 67, 69, 67, 72, 71, 67, 67, 69, 67, 74, 72]); // Happy Birthday

const self = fileURLToPath(import.meta.url);
const rows = [];
for (const [i, q] of queries.entries()) {
  for (const transpose of [false, true]) {
    const args = [self, '--sqlite', a.sqlite, '--db', a.db, '--reader', a.reader, '--one', q.join(' ')];
    if (transpose) args.push('--transpose');
    const r = JSON.parse(execFileSync(process.execPath, args, { encoding: 'utf8' }).trim().split('\n').at(-1));
    rows.push({ notes: q.join(' '), transpose, happy_birthday: i === queries.length - 1, ...r });
  }
}
const pct = (x, p) => [...x].sort((u, v) => u - v)[Math.min(x.length - 1, Math.floor(p * x.length))];
const report = {};
for (const transpose of [false, true]) {
  const r = rows.filter((x) => x.transpose === transpose);
  const ms = r.map((x) => x.ms);
  report[transpose ? 'any key' : 'exact'] = {
    searches: r.length,
    first_ms: { p50: pct(ms, 0.5), p90: pct(ms, 0.9), max: Math.max(...ms) },
    with_approximate_ms: { p50: pct(r.map((x) => x.all_ms), 0.5), p90: pct(r.map((x) => x.all_ms), 0.9) },
    first_gets_p50: pct(r.map((x) => x.gets), 0.5),
    first_kb: { p50: pct(r.map((x) => x.bytes / 1024), 0.5), p90: pct(r.map((x) => x.bytes / 1024), 0.9) },
    happy_birthday: r.find((x) => x.happy_birthday),
  };
  const x = report[transpose ? 'any key' : 'exact'];
  console.log(`${transpose ? 'any key' : 'exact'}: exact results p50 ${x.first_ms.p50.toFixed(0)} ms, p90 ${x.first_ms.p90.toFixed(0)} ms, max ${x.first_ms.max.toFixed(0)} ms`);
}
if (a.out) writeFileSync(a.out, JSON.stringify({ report, rows }, null, 1));
