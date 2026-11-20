// The SQLite backend: the databases of whatthemidi/sqlite_export.py (one per
// mode, one of files), read from a bucket by the reduck-sqlite reader
// (SQLite in WebAssembly, range GETs, no server). The reader is a private
// package: the page gets it from a sibling checkout (vite.config.js alias
// "reduck-reader"); Node tests pass it as `reader`.

import { parseRecord, rangeSafeFetch } from '../../static-index.js';
import { FILES_CAP } from '../core.js';

const hex = (v) => Array.from(v, (x) => x.toString(16).padStart(2, '0')).join('');

/** The phrase of the tokens of w values of a pattern. */
const phrase = (values, w) => {
  const out = [];
  for (let i = 0; i + w <= values.length; i++) out.push(hex(values.subarray(i, i + w)));
  return `"${out.join(' ')}"`;
};

function varintIds(b) {
  const out = [];
  let id = 0;
  for (let o = 0; o < b.length;) {
    let v = 0;
    let shift = 0;
    for (;;) {
      const x = b[o++];
      v += (x & 0x7f) * 2 ** shift;
      if (x < 0x80) break;
      shift += 7;
    }
    out.push((id += v));
  }
  return out;
}

export async function sqliteBackend(base, name, { reader, store, prefix = 'sqlite/v1' } = {}) {
  const mod = reader ?? (await import('reduck-reader'));
  const st = store ?? mod.httpStore(base, { fetch: rangeSafeFetch });
  const opened = [];
  const open = async (id) => {
    const d = await mod.Database.open({ store: st, prefix, databaseId: id, readAhead: 0 });
    opened.push(d);
    return d;
  };
  const files = await open(`${name}-files`);
  const meta = Object.fromEntries((await files.all('SELECT key, value FROM meta')).map((r) => [r.key, r.value]));
  const tokens = JSON.parse(meta.tokens);
  const sources = JSON.parse(meta.sources);
  const modes = new Map();
  const db = (mode) => {
    if (!tokens[mode]) throw new Error(`no ${mode} mode`);
    if (!modes.has(mode)) {
      const p = open(`${name}-${mode}`);
      p.catch(() => modes.delete(mode));
      modes.set(mode, p);
    }
    return modes.get(mode);
  };
  const families = new Map();
  const records = new Map();
  const stats = {
    get requests() { return opened.reduce((s, d) => s + (d.stats.chunks?.gets ?? 0), 0); },
    get bytes() { return opened.reduce((s, d) => s + (d.stats.chunks?.bytes ?? 0), 0); },
  };

  async function findOne(d, mode, values, k, allCap) {
    const w = tokens[mode];
    if (values.length < w) {
      const [row] = await d.all('SELECT files, ids FROM short WHERE p = ?', [hex(values)]);
      if (!row) return { files: 0, ids: [] };
      const ids = varintIds(row.ids);
      if (allCap) return { files: row.files, ids: row.files <= allCap && ids.length === row.files ? ids : null };
      return { files: row.files, ids: ids.slice(0, k) };
    }
    const q = phrase(values, w);
    if (allCap) {
      const rows = await d.all(`SELECT rowid AS id FROM m WHERE m MATCH ? LIMIT ${allCap + 1}`, [q]);
      return { files: rows.length, ids: rows.length > allCap ? null : rows.map((r) => r.id) };
    }
    const [count, first] = await Promise.all([
      d.all(`SELECT count(*) AS n FROM (SELECT rowid FROM m WHERE m MATCH ? LIMIT ${FILES_CAP + 1})`, [q]),
      d.all(`SELECT rowid AS id FROM m WHERE m MATCH ? ORDER BY rowid LIMIT ${k}`, [q]),
    ]);
    return { files: count[0].n, ids: first.map((r) => r.id) };
  }

  return {
    id: 'sqlite',
    stats,
    info: async () => ({ name: meta.name, files: meta.files, notes: meta.notes, modes: Object.keys(tokens) }),
    async find(mode, patterns, { k = 50, allCap = 0 } = {}) {
      const d = await db(mode);
      return Promise.all(patterns.map((p) => findOne(d, mode, Uint8Array.from(p), k, allCap)));
    },
    async families(ids) {
      const missing = [...new Set(ids.filter((id) => !families.has(id)))];
      if (missing.length) {
        const rows = await files.all(`SELECT id, family FROM files WHERE id IN (${missing.map(() => '?').join(',')})`, missing);
        for (const r of rows) families.set(r.id, r.family);
      }
      return ids.map((id) => families.get(id));
    },
    async records(ids) {
      const missing = [...new Set(ids.filter((id) => !records.has(id)))];
      if (missing.length) {
        // one statement per file: the reader GETs the pages of all of them in parallel
        const rows = await Promise.all(missing.map((id) => files.all('SELECT id, family, record FROM files WHERE id = ?', [id])));
        for (const [r] of rows) {
          records.set(r.id, parseRecord(r.record, r.id, r.family, sources));
          families.set(r.id, r.family);
        }
      }
      return ids.map((id) => records.get(id));
    },
  };
}
