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

/**
 * Statements at a time for a phrase: each reads the rows of one range of
 * file ids. SQLite learns the next page of a doclist only after it reads
 * the one before, so one statement makes one GET at a time; 8 ranges make
 * 8 GETs at a time, for about the same pages.
 */
export const SLICES = 8;

/**
 * The smallest file ids of the phrase q, at most cap + 1 of them, read in
 * SLICES ranges of ids at the same time. A range stops at its share of
 * cap + 1; the ranges that reach it continue only while the total is at
 * most cap. Returns {files: min(files, cap + 1), ids}: with files <= cap,
 * all the ids; else at least the first ceil((cap + 1) / SLICES) ids.
 */
export async function phraseIds(d, q, cap, n) {
  const share = Math.ceil((cap + 1) / SLICES);
  const bounds = Array.from({ length: SLICES + 1 }, (_, i) => (i === SLICES ? Number.MAX_SAFE_INTEGER : Math.floor((i * n) / SLICES)));
  const sql = 'SELECT rowid AS id FROM m WHERE m MATCH ? AND rowid >= ? AND rowid < ? LIMIT ?';
  const read = (from, i, limit) => d.all(sql, [q, from, bounds[i + 1], limit]).then((rows) => rows.map((r) => r.id));
  const parts = await Promise.all(bounds.slice(0, -1).map((a, i) => read(a, i, share)));
  let total = parts.reduce((t, p) => t + p.length, 0);
  // the ranges that stopped at their share, while the total leaves room
  const open = parts.map((p, i) => (p.length === share ? i : -1)).filter((i) => i >= 0);
  if (open.length && total <= cap) {
    const more = await Promise.all(open.map((i) => read(parts[i].at(-1) + 1, i, cap + 1 - total)));
    open.forEach((i, j) => parts[i].push(...more[j]));
    total = parts.reduce((t, p) => t + p.length, 0);
  }
  // the ranges before the first one that stopped are complete: their ids come first
  return { files: Math.min(total, cap + 1), ids: parts.flat() };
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
  // a mode database: {d, w: the token width, short: the lengths of the table short}
  const openMode = async (mode) => {
    const d = await open(`${name}-${mode}`);
    let m = {};
    try {
      m = Object.fromEntries((await d.all('SELECT key, value FROM meta')).map((r) => [r.key, r.value]));
    } catch {
      // the databases before the table meta: the widths of the files database, short patterns of 1 to w - 1 values
    }
    const w = Number(m.token ?? tokens[mode]);
    return { d, w, short: m.short ? JSON.parse(m.short) : Array.from({ length: w - 1 }, (_, i) => i + 1) };
  };
  const db = (mode) => {
    if (!tokens[mode]) throw new Error(`no ${mode} mode`);
    if (!modes.has(mode)) {
      const p = openMode(mode);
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

  async function findOne({ d, w, short }, mode, values, k, allCap) {
    if (values.length < w) {
      if (!short.includes(values.length)) throw new Error(`${mode}: no patterns of ${values.length} values in this database`);
      const [row] = await d.all('SELECT files, ids FROM short WHERE p = ?', [hex(values)]);
      if (!row) return { files: 0, ids: [] };
      const ids = varintIds(row.ids);
      if (allCap) return { files: row.files, ids: row.files <= allCap && ids.length === row.files ? ids : null };
      return { files: row.files, ids: ids.slice(0, k) };
    }
    const q = phrase(values, w);
    if (allCap) {
      const r = await phraseIds(d, q, allCap, Number(meta.files));
      return { files: r.files, ids: r.files > allCap ? null : r.ids };
    }
    const r = await phraseIds(d, q, FILES_CAP, Number(meta.files));
    return { files: r.files, ids: r.ids.slice(0, k) };
  }

  return {
    id: 'sqlite',
    stats,
    info: async () => ({ name: meta.name, files: meta.files, notes: meta.notes, modes: Object.keys(tokens) }),
    async find(mode, patterns, { k = 50, allCap = 0 } = {}) {
      const m = await db(mode);
      return Promise.all(patterns.map((p) => findOne(m, mode, Uint8Array.from(p), k, allCap)));
    },
    async families(ids) {
      const missing = [...new Set(ids.filter((id) => !families.has(id)))];
      if (missing.length) {
        // one statement per file: the reader GETs their pages in parallel
        const rows = await Promise.all(missing.map((id) => files.all('SELECT id, family FROM files WHERE id = ?', [id])));
        for (const [r] of rows) if (r) families.set(r.id, r.family);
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
