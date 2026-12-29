// New-visitor searches on the static index, in the modes
// "exact", "any octave" and "any key": each (query, mode) runs in a new Node
// process (empty caches, new connections): open, then one search of the page
// (web/src/lib/search/core.js). Measures the time to the exact results (the
// page shows them first) and to the approximate ones, with the GETs and bytes.
//
//   node bench/first-results.mjs --static <url of a static index> [--n 40] [--out file.json]
//
// Queries: every k-th query of 6 notes or more of --queries
// (bench/queries.json), then Happy Birthday.

import { execFileSync } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';

const { values: a } = parseArgs({
  options: {
    static: { type: 'string' }, n: { type: 'string', default: '40' },
    out: { type: 'string' },
    queries: { type: 'string', default: 'bench/queries.json' },
    one: { type: 'string' }, transpose: { type: 'boolean', default: false }, octave: { type: 'boolean', default: false },
  },
});

if (!a.static) throw new Error('give --static');

// one search: --one <notes>; prints the times as JSON
if (a.one) {
  const { search } = await import('../web/src/lib/search/core.js');
  let t = performance.now();
  const b = await (await import('../web/src/lib/search/backends/static.js')).staticBackend(a.static);
  await b.info();
  const open = performance.now() - t;
  const [g0, b0] = [b.stats.requests, b.stats.bytes];
  t = performance.now();
  const r = await search(b, { notes: a.one.split(' ').map(Number), octave: a.octave, transpose: a.transpose, approximate: 'later' });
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
const all = JSON.parse(readFileSync(a.queries, 'utf8')).map((q) => q.notes).filter((q) => q.length >= MIN_QUERY);
const step = Math.max(1, Math.floor(all.length / Number(a.n)));
const queries = all.filter((_, i) => i % step === 0).slice(0, Number(a.n));
queries.push([67, 67, 69, 67, 72, 71, 67, 67, 69, 67, 74, 72]); // Happy Birthday

const self = fileURLToPath(import.meta.url);
const MODES = ['exact', 'any octave', 'any key'];
const rows = [];
for (const [i, q] of queries.entries()) {
  for (const mode of MODES) {
    const args = [self, '--static', a.static, '--one', q.join(' ')];
    if (mode === 'any octave') args.push('--octave');
    if (mode === 'any key') args.push('--transpose');
    const r = JSON.parse(execFileSync(process.execPath, args, { encoding: 'utf8' }).trim().split('\n').at(-1));
    rows.push({ notes: q.join(' '), mode, happy_birthday: i === queries.length - 1, ...r });
  }
}
const pct = (x, p) => [...x].sort((u, v) => u - v)[Math.min(x.length - 1, Math.floor(p * x.length))];
const report = {};
for (const mode of MODES) {
  const r = rows.filter((x) => x.mode === mode);
  const ms = r.map((x) => x.ms);
  report[mode] = {
    searches: r.length,
    first_ms: { p50: pct(ms, 0.5), p90: pct(ms, 0.9), max: Math.max(...ms) },
    with_approximate_ms: { p50: pct(r.map((x) => x.all_ms), 0.5), p90: pct(r.map((x) => x.all_ms), 0.9) },
    first_gets_p50: pct(r.map((x) => x.gets), 0.5),
    first_kb: { p50: pct(r.map((x) => x.bytes / 1024), 0.5), p90: pct(r.map((x) => x.bytes / 1024), 0.9) },
    happy_birthday: r.find((x) => x.happy_birthday),
  };
  const x = report[mode];
  console.log(`${mode}: exact results p50 ${x.first_ms.p50.toFixed(0)} ms, p90 ${x.first_ms.p90.toFixed(0)} ms, max ${x.first_ms.max.toFixed(0)} ms`);
}
if (a.out) writeFileSync(a.out, JSON.stringify({ report, rows }, null, 1));
