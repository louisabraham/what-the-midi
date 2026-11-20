// what-the-midi search on Cloudflare D1.
//
// GET /search?q=<MIDI numbers, space or comma separated>
//   The search of the old web page (demo/sqlite-s3/app.js, in the git history), on the D1 database:
//   1. one count per distinct token (one db.batch),
//   2. the phrase: number of files and the first 10 rowids (one db.batch),
//   3. the row of each of those files (one db.batch).
//   &mode=one     steps 2 and 3 in one db.batch, no step 1 (one round trip to D1)
//   &session=1    D1 Sessions API ('first-unconstrained'): reads can go to a replica
// The answer: the count, the first 10 files, the time of each step in the
// Worker, and the D1 meta of each statement.
//
// POST /load and POST /admin are only for the import. They need the secret
// LOAD_KEY and exist only when WRITES is true.

const WRITES = false;
const LIMIT = 10;
const COUNT = 'SELECT count(*) AS n FROM m WHERE m MATCH ?';
const FIRST = `SELECT rowid AS id FROM m WHERE m MATCH ? LIMIT ${LIMIT}`;
const FILE = 'SELECT id, name, title, copies FROM files WHERE id = ?';
const ONE = `SELECT id, name, title, copies FROM files WHERE id IN (${FIRST}) ORDER BY id`;
const HEX = Array.from({ length: 256 }, (_, i) => i.toString(16).padStart(2, '0'));
const HEXB = new TextEncoder().encode('0123456789abcdef');
const CORS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
  'Access-Control-Allow-Headers': 'Content-Type, Authorization',
  'Access-Control-Max-Age': '86400',
};

const json = (body, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store', ...CORS } });

/** One token for each 4 consecutive pitches: 8 hex digits ("3c3e4043" is C4 D4 E4 G4). */
function tokens(pitches) {
  const out = [];
  for (let i = 0; i + 4 <= pitches.length; i++) out.push(HEX[pitches[i]] + HEX[pitches[i + 1]] + HEX[pitches[i + 2]] + HEX[pitches[i + 3]]);
  return out;
}

function parseQuery(q) {
  const pitches = (q ?? '').split(/[\s,]+/).filter(Boolean).map(Number);
  if (pitches.some((p) => !Number.isInteger(p) || p < 0 || p > 127)) throw new Error('q: MIDI numbers from 0 to 127');
  if (pitches.length < 4) throw new Error('q: give at least 4 notes');
  return pitches;
}

const metaOf = (sql, r) => ({
  sql,
  duration: r.meta.duration,
  rows_read: r.meta.rows_read,
  served_by_region: r.meta.served_by_region,
  served_by_primary: r.meta.served_by_primary,
});

async function search(db, pitches, mode) {
  const toks = tokens(pitches);
  const phrase = `"${toks.join(' ')}"`;
  const statements = [];
  const steps = {};
  let count;
  let files;
  const t0 = Date.now();
  if (mode === 'one') {
    const [rc, rf] = await db.batch([db.prepare(COUNT).bind(phrase), db.prepare(ONE).bind(phrase)]);
    steps.batch = Date.now() - t0;
    statements.push(metaOf('count phrase', rc), metaOf('files of first 10', rf));
    count = rc.results[0].n;
    files = rf.results;
  } else {
    const distinct = [...new Set(toks)];
    const r1 = await db.batch(distinct.map((t) => db.prepare(COUNT).bind(`"${t}"`)));
    const t1 = Date.now();
    r1.forEach((r, i) => statements.push(metaOf(`count ${distinct[i]}`, r)));
    const [rc, rr] = await db.batch([db.prepare(COUNT).bind(phrase), db.prepare(FIRST).bind(phrase)]);
    const t2 = Date.now();
    statements.push(metaOf('count phrase', rc), metaOf('first 10', rr));
    count = rc.results[0].n;
    const ids = rr.results.map((r) => r.id);
    const r3 = ids.length ? await db.batch(ids.map((id) => db.prepare(FILE).bind(id))) : [];
    const t3 = Date.now();
    r3.forEach((r) => statements.push(metaOf('file', r)));
    files = r3.map((r) => r.results[0]);
    Object.assign(steps, { tokens: t1 - t0, phrase: t2 - t1, names: t3 - t2 });
  }
  steps.total = Date.now() - t0;
  const d1 = {
    duration: statements.reduce((s, x) => s + x.duration, 0),
    rows_read: statements.reduce((s, x) => s + x.rows_read, 0),
    statements,
  };
  return { notes: pitches.length, tokens: toks.length, count, files, mode, steps, d1 };
}

// ---------------------------------------------------------------- import only

/** The token text of a melody, as bench/fts5.py tokens(). */
function tokenText(p) {
  const n = p.length - 3;
  if (n <= 0) return '';
  const out = new Uint8Array(n * 9 - 1);
  for (let i = 0; i < n; i++) {
    const o = i * 9;
    for (let j = 0; j < 4; j++) {
      const v = p[i + j];
      out[o + 2 * j] = HEXB[v >> 4];
      out[o + 2 * j + 1] = HEXB[v & 15];
    }
    if (i < n - 1) out[o + 8] = 32;
  }
  return new TextDecoder().decode(out);
}

// D1: a value has at most 8,388,640 bytes
const MAX_PARAM = 8_300_000;

/**
 * Body: gzip of records [rowid u32 LE][n u32 LE][n pitches].
 * FTS5 writes one segment per statement (each statement of a batch is a
 * savepoint, and FTS5 flushes at a savepoint), so all the rows go in ONE
 * statement: parameters of up to 8.3 MB of JSON [[rowid, "tokens"], ...],
 * read with json_each. A melody longer than one parameter goes alone.
 */
async function load(env, request) {
  const t0 = Date.now();
  const buf = new Uint8Array(await new Response(request.body.pipeThrough(new DecompressionStream('gzip'))).arrayBuffer());
  const view = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  const rows = [];
  for (let o = 0; o < buf.length;) {
    const rowid = view.getUint32(o, true);
    const n = view.getUint32(o + 4, true);
    rows.push([rowid, buf.subarray(o + 8, o + 8 + n)]);
    o += 8 + n;
  }
  const statements = [];
  const params = [];
  let part = [];
  let size = 2;
  let chars = 0;
  for (const [rowid, p] of rows) {
    const text = tokenText(p);
    chars += text.length;
    const item = `[${rowid},"${text}"]`;
    if (item.length + 2 > MAX_PARAM) {
      statements.push(env.DB.prepare('INSERT INTO m(rowid, grams) VALUES (?, ?)').bind(rowid, text));
      continue;
    }
    if (part.length && size + item.length + 1 > MAX_PARAM) {
      params.push(`[${part.join(',')}]`);
      part = [];
      size = 2;
    }
    part.push(item);
    size += item.length + 1;
  }
  if (part.length) params.push(`[${part.join(',')}]`);
  if (params.length) {
    const sql = 'INSERT INTO m(rowid, grams) '
      + params.map((_, i) => `SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]') FROM json_each(?${i + 1})`).join(' UNION ALL ');
    statements.unshift(env.DB.prepare(sql).bind(...params));
  }
  const t1 = Date.now();
  const res = await env.DB.batch(statements);
  const t2 = Date.now();
  return {
    rows: rows.length, first: rows[0]?.[0], last: rows.at(-1)?.[0], chars, statements: statements.length, params: params.length,
    duration: res.reduce((s, r) => s + r.meta.duration, 0),
    rows_written: res.reduce((s, r) => s + r.meta.rows_written, 0),
    size_after: res.at(-1)?.meta.size_after,
    prepare_ms: t1 - t0, batch_ms: t2 - t1,
  };
}

/** Body: {sql, params} or {batch: [{sql, params}]}. */
async function admin(env, request) {
  const body = await request.json();
  const list = body.batch ?? [body];
  const t0 = Date.now();
  const res = await env.DB.batch(list.map((s) => env.DB.prepare(s.sql).bind(...(s.params ?? []))));
  return { ms: Date.now() - t0, results: res.map((r) => ({ results: r.results, meta: r.meta })) };
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === 'OPTIONS') return new Response(null, { status: 204, headers: CORS });
    try {
      if (url.pathname === '/search' && request.method === 'GET') {
        let pitches;
        try {
          pitches = parseQuery(url.searchParams.get('q'));
        } catch (e) {
          return json({ error: e.message }, 400);
        }
        const db = url.searchParams.get('session') === '1' ? env.DB.withSession('first-unconstrained') : env.DB;
        const out = await search(db, pitches, url.searchParams.get('mode') === 'one' ? 'one' : 'page');
        return json({ ...out, colo: request.cf?.colo });
      }
      if (WRITES && request.method === 'POST' && (url.pathname === '/load' || url.pathname === '/admin')) {
        if (!env.LOAD_KEY || request.headers.get('Authorization') !== `Bearer ${env.LOAD_KEY}`) return json({ error: 'forbidden' }, 403);
        return json(url.pathname === '/load' ? await load(env, request) : await admin(env, request));
      }
      if (url.pathname === '/') return json({ usage: 'GET /search?q=76 75 76 75 76 71 74 72 69' });
      return json({ error: 'not found' }, 404);
    } catch (e) {
      return json({ error: String(e?.message ?? e) }, 500);
    }
  },
};
