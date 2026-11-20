// Benchmark of the D1 Worker from this machine, through the Worker URL.
//
//   node bench.mjs --visitors 40 --passes 3 [--mode page|one] [--session] --out results/<name>.json
//
// 1. visitors (as bench/cold.mjs): each visitor opens a NEW connection (TCP +
//    TLS), makes the search of its query (1st), then the search of the next
//    query on the same connection (2nd). The 1st search of visitor 0 is the
//    first request after the idle time, if there was one.
// 2. passes: the 190 queries, one by one, on one kept-alive connection; the
//    best of the passes for each query (warm).
// The count of each answer is checked against results/verify-local.json
// (the local count, less the melodies that are cut on D1).

import https from 'node:https';
import { readFileSync, writeFileSync } from 'node:fs';
import { parseArgs } from 'node:util';

const { values: a } = parseArgs({
  options: {
    url: { type: 'string', default: process.env.D1_URL && `${process.env.D1_URL}/search` },
    visitors: { type: 'string', default: '40' },
    passes: { type: 'string', default: '3' },
    mode: { type: 'string', default: 'page' },
    session: { type: 'boolean', default: false },
    out: { type: 'string' },
  },
});
const HERE = new URL('.', import.meta.url).pathname;
const queries = JSON.parse(readFileSync(`${HERE}results/verify-local.json`, 'utf8'));
const allq = JSON.parse(readFileSync(new URL('../../data/bench/all-queries.json', import.meta.url), 'utf8'));
const pitchesOf = (phrase) => {
  const toks = phrase.slice(1, -1).split(' ');
  const p = [...Buffer.from(toks[0], 'hex')];
  for (const t of toks.slice(1)) p.push(Buffer.from(t, 'hex')[3]);
  return p;
};
queries.forEach((q, i) => { q.pitches = pitchesOf(allq[i].phrase); });

function get(agent, q) {
  const params = new URLSearchParams({ q: q.pitches.join(' '), mode: a.mode });
  if (a.session) params.set('session', '1');
  const t = performance.now();
  return new Promise((resolve, reject) => {
    const req = https.get(`${a.url}?${params}`, { agent, headers: { 'User-Agent': 'd1-bench' } }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => {
        const ms = performance.now() - t;
        try {
          const body = JSON.parse(Buffer.concat(chunks).toString());
          if (res.statusCode !== 200) return resolve({ ms, error: `${res.statusCode} ${body.error}` });
          const error = body.count !== q.predicted ? `count ${body.count}, expected ${q.predicted}` : undefined;
          resolve({
            ms, error, count: body.count, worker_ms: body.steps.total, steps: body.steps,
            d1_ms: body.d1.duration, rows_read: body.d1.rows_read, statements: body.d1.statements.length,
            region: body.d1.statements[0]?.served_by_region, primary: body.d1.statements[0]?.served_by_primary, colo: body.colo,
          });
        } catch (e) {
          resolve({ ms, error: String(e) });
        }
      });
    });
    req.on('error', (e) => resolve({ ms: performance.now() - t, error: String(e) }));
    req.setTimeout(60000, () => req.destroy(new Error('timeout')));
  });
}

const pick = (v) => [...v].sort((x, y) => x - y);
const stat = (v) => {
  const s = pick(v);
  return { median: s[Math.floor(s.length / 2)], p90: s[Math.floor(s.length * 0.9)], max: s.at(-1), n: s.length };
};
const r1 = (o) => JSON.parse(JSON.stringify(o, (k, v) => (typeof v === 'number' ? Math.round(v * 10) / 10 : v)));

const out = { args: a, started: new Date().toISOString() };

// 1. new visitors
const n = Number(a.visitors);
const visitors = [];
for (let i = 0; i < n; i++) {
  const k = Math.floor((i * queries.length) / n);
  const agent = new https.Agent({ keepAlive: true, maxSockets: 1 });
  const first = await get(agent, queries[k]);
  const second = await get(agent, queries[(k + 1) % queries.length]);
  agent.destroy();
  visitors.push({ visitor: i, label: queries[k].label, first, second });
  if (i < 2 || i % 10 === 0) console.log(JSON.stringify(r1({ i, first: first.ms, d1: first.d1_ms, second: second.ms, error: first.error ?? second.error })));
}
if (n) {
  out.visitors = {
    first_after_idle: r1(visitors[0].first),
    first: r1(stat(visitors.map((v) => v.first.ms))),
    second: r1(stat(visitors.map((v) => v.second.ms))),
    first_d1_ms: r1(stat(visitors.map((v) => v.first.d1_ms ?? 0))),
    first_worker_ms: r1(stat(visitors.map((v) => v.first.worker_ms ?? 0))),
    errors: visitors.flatMap((v) => [v.first.error, v.second.error].filter(Boolean)),
    rows: visitors,
  };
  console.log('visitors', JSON.stringify(r1({ ...out.visitors, rows: undefined })));
}

// 2. warm passes
const passes = Number(a.passes);
if (passes) {
  const agent = new https.Agent({ keepAlive: true, maxSockets: 1 });
  const runs = queries.map(() => []);
  for (let p = 0; p < passes; p++) {
    for (const [i, q] of queries.entries()) runs[i].push(await get(agent, q));
    console.log(`pass ${p + 1}: median ${stat(runs.map((r) => r[p].ms)).median.toFixed(1)} ms`);
  }
  agent.destroy();
  const best = (i, f) => Math.min(...runs[i].filter((r) => !r.error).map(f));
  const ok = queries.map((_, i) => runs[i].some((r) => !r.error));
  const idx = queries.map((_, i) => i).filter((i) => ok[i]);
  out.warm = {
    first_pass: r1(stat(runs.map((r) => r[0].ms))),
    total: r1(stat(idx.map((i) => best(i, (r) => r.ms)))),
    worker: r1(stat(idx.map((i) => best(i, (r) => r.worker_ms)))),
    d1: r1(stat(idx.map((i) => best(i, (r) => r.d1_ms)))),
    rows_read: r1(stat(idx.map((i) => runs[i].find((r) => !r.error).rows_read))),
    rows_read_mean: idx.reduce((s, i) => s + runs[i].find((r) => !r.error).rows_read, 0) / idx.length,
    statements: r1(stat(idx.map((i) => runs[i].find((r) => !r.error).statements))),
    errors: runs.flat().filter((r) => r.error).map((r) => r.error),
    region: [...new Set(runs.flat().map((r) => `${r.colo}->${r.region}${r.primary ? ' primary' : ' replica'}`))],
    by_notes: Object.fromEntries([4, 6, 8, 12, 16, 32].map((nn) => [nn, r1(stat(idx.filter((i) => queries[i].notes === nn).map((i) => best(i, (r) => r.ms))))])),
    rows: queries.map((q, i) => ({ label: q.label, notes: q.notes, runs: runs[i] })),
  };
  console.log('warm', JSON.stringify(r1({ ...out.warm, rows: undefined })));
}
if (a.out) writeFileSync(a.out, JSON.stringify(out, null, 1));
