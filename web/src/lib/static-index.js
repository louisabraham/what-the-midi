// Reads a static index (whatthemidi/static.py, version 2) with HTTP GETs
// only: S3, R2, a CDN, or any static host that answers range requests. No
// server, no dependency: it runs in a browser and in Node.
//
//   const ix = await StaticIndex.open(httpStore('https://<bucket host>/<prefix>'));
//   await ix.find('exact', [76, 75, 76, 75, 76, 71, 74, 72, 69], 50)   {matches, files, ids}
//   await ix.findAll('transpose', values, 5000)                        {files, ids or null}
//   await ix.docs(ids)        {start, family, record, end} of each file
//   await ix.records(ids)     name, metadata, pitches, ticks, tempo of each file
//
// A search goes down the tree of its mode from the root to the 2 leaves at
// the ends of its range: one round of GETs per level, the nodes of the first
// and of the last match in parallel. The nodes on the way hold the summaries
// of the children between them (file ids and dup counts), so the search has
// the number of files and the first files with no other read. It reads the
// text only to check the one key that can be shorter than the query.

const LESS = -1;
const EQUAL = 0;
const GREATER = 1;
const UNKNOWN = 2;
const SEP = 255;
const FORMAT = 'what-the-midi-static';
const VERSION = 2;

/** Runs fn again after a network error (for example a connection reset): 3 tries at most. */
export async function retryNetwork(fn) {
  for (let i = 0; ; i++) {
    try {
      return await fn();
    } catch (e) {
      if (!(e instanceof TypeError) || i >= 2) throw e;
      await new Promise((r) => setTimeout(r, 250 * (i + 1)));
    }
  }
}

/**
 * fetch for range GETs: a response shorter than its Range is fetched again
 * with no cache (a browser cache can join cached and new pieces of an
 * object wrongly). For stores that take a fetch, as the reduck-sqlite reader.
 */
export function rangeSafeFetch(url, init = {}) {
  return retryNetwork(async () => {
    const res = await fetch(url, init);
    const range = /bytes=(\d+)-(\d+)/.exec(new Headers(init.headers).get('Range') ?? '');
    if (!range || res.status !== 206) return res;
    const b = new Uint8Array(await res.arrayBuffer());
    if (b.length >= Number(range[2]) - Number(range[1]) + 1) return new Response(b, { status: 206, headers: res.headers });
    return fetch(url, { ...init, cache: 'no-store' });
  });
}

/** GETs <base>/<key>: a public bucket, a CDN, a static server. */
export function httpStore(base, { headers = {}, fetch: f = (...a) => globalThis.fetch(...a) } = {}) {
  base = base.replace(/\/+$/, '');
  const load = (key, init) =>
    retryNetwork(async () => {
      const res = await f(`${base}/${key}`, init);
      if (!res.ok) throw new Error(`GET ${key}: ${res.status} ${res.statusText}`);
      return { res, b: new Uint8Array(await res.arrayBuffer()) };
    });
  return {
    async get(key) {
      return (await load(key, { headers })).b;
    },
    async getRange(key, off, n) {
      const get = async (init) => {
        const { res, b } = await load(key, { ...init, headers: { ...headers, Range: `bytes=${off}-${off + n - 1}` } });
        return res.status === 206 ? b : b.subarray(off, off + n); // a server that ignores Range
      };
      const b = await get({});
      // a browser cache can join cached and new pieces of an object wrongly: GET it again
      return b.length < n ? get({ cache: 'no-store' }) : b;
    },
  };
}

function u32(bytes, off, n) {
  const at = bytes.byteOffset + off;
  if (at % 4 === 0) return new Uint32Array(bytes.buffer, at, n);
  return new Uint32Array(bytes.slice(off, off + 4 * n).buffer);
}

/** The keys of a node: c[i] values of the key before, then len[i] values from the node. */
function keys(bytes, off, n, c, len) {
  const out = new Array(n);
  let prev = new Uint8Array(0);
  for (let i = 0; i < n; i++) {
    const k = new Uint8Array(c[i] + len[i]);
    k.set(prev.subarray(0, c[i]));
    k.set(bytes.subarray(off, off + len[i]), c[i]);
    off += len[i];
    out[i] = prev = k;
  }
  return [out, off];
}

function varint(b, at) {
  let v = 0;
  let shift = 0;
  for (;;) {
    const x = b[at.o++];
    v += (x & 0x7f) * 2 ** shift;
    if (x < 0x80) return v;
    shift += 7;
  }
}

function internalNode(b) {
  const [n, first] = u32(b, 0, 2);
  let o = 8;
  const arr = () => { const a = u32(b, o, n); o += 4 * n; return a; };
  const pos = arr(), part = arr(), off = arr(), size = arr();
  const c = b.subarray(o, o + n);
  const len = b.subarray(o + n, o + 2 * n);
  const [ks, end] = keys(b, o + 2 * n, n, c, len);
  // summaries: ids (the k smallest distinct file ids) and hist (#{dup >= m}, m = 1..)
  const at = { o: end };
  const sums = new Array(n);
  for (let i = 0; i < n; i++) {
    const count = varint(b, at);
    const ids = new Array(count);
    for (let j = 0, id = 0; j < count; j++) ids[j] = id += varint(b, at);
    const h = varint(b, at);
    const hist = new Array(h);
    for (let j = 0; j < h; j++) hist[j] = varint(b, at);
    sums[i] = { ids, hist };
  }
  return { n, first, pos, part, off, size, keys: ks, sums };
}

function leafNode(b, first) {
  const n = u32(b, 0, 1)[0];
  const pos = u32(b, 4, n);
  let o = 4 + 4 * n;
  const ids = u32(b, o, n);
  o += 4 * n;
  const c = b.subarray(o, o + n);
  const len = b.subarray(o + n, o + 2 * n);
  const dup = b.subarray(o + 2 * n, o + 3 * n);
  return { n, first, pos, ids, dup, keys: keys(b, o + 3 * n, n, c, len)[0] };
}

/** Compares the suffix that starts with key to the query, on the first q.length values. */
function cmp(key, q) {
  const n = Math.min(key.length, q.length);
  for (let i = 0; i < n; i++) {
    if (key[i] !== q[i]) return key[i] < q[i] ? LESS : GREATER;
  }
  return key.length >= q.length ? EQUAL : UNKNOWN;
}

/** The values of a mode from the exact text t (n values; t has one more byte for the intervals). */
function modeValues(t, mode, n) {
  const out = new Uint8Array(n);
  for (let i = 0; i < n; i++) {
    const p = t[i];
    if (mode === 'exact') out[i] = p;
    else if (mode === 'octave') out[i] = p === SEP ? SEP : p % 12;
    else {
      const next = t[i + 1];
      if (p === SEP || next === undefined || next === SEP) out[i] = SEP;
      else out[i] = mode === 'transpose' ? next - p + 127 : (((next - p) % 12) + 12) % 12;
    }
  }
  return out;
}

const SMALLEST = (lists, k) => {
  const all = new Set();
  for (const l of lists) for (const id of l) all.add(id);
  return [...all].sort((a, b) => a - b).slice(0, k);
};

export class StaticIndex {
  constructor(store, prefix) {
    this.store = store;
    this.prefix = prefix ? prefix.replace(/\/*$/, '/') : '';
    this.nodes = new Map(); // "mode/level/index" -> Promise of a node
    this.roots = new Map();
    this.docBlocks = new Map();
    this.recordCache = new Map();
    this.stats = { requests: 0, bytes: 0, rounds: 0, checks: 0 };
  }

  /** Reads manifest.json and the root of the exact mode (1 round of 2 GETs). */
  static async open(store, { prefix = '' } = {}) {
    const ix = new StaticIndex(store, prefix);
    const [m] = await ix.round([ix.get('manifest.json')]);
    ix.m = JSON.parse(new TextDecoder().decode(m));
    if (ix.m.format !== FORMAT || ix.m.version !== VERSION) {
      throw new Error(`not a static index of version ${VERSION}: ${ix.m.format} ${ix.m.version}`);
    }
    if (ix.m.modes.exact) await ix.root('exact');
    return ix;
  }

  get manifest() {
    return this.m;
  }

  async get(key) {
    const b = await this.store.get(this.prefix + key);
    if (!b) throw new Error(`no object ${this.prefix + key}`);
    this.stats.requests++;
    this.stats.bytes += b.length;
    return b;
  }

  async range(key, off, n) {
    const b = await this.store.getRange(this.prefix + key, off, n);
    if (!b || b.length !== n) throw new Error(`${this.prefix + key}: ${b?.length} bytes at ${off}, expected ${n}`);
    this.stats.requests++;
    this.stats.bytes += n;
    return b;
  }

  /** Waits for GETs sent at the same time: one round trip. */
  async round(promises) {
    const requests = this.stats.requests;
    const out = await Promise.all(promises);
    if (this.stats.requests > requests) this.stats.rounds++;
    return out;
  }

  root(mode) {
    if (!this.m.modes[mode]) throw new Error(`this index has no ${mode} mode`);
    let p = this.roots.get(mode);
    if (!p) {
      p = this.get(this.m.modes[mode].root).then(internalNode);
      p.catch(() => this.roots.delete(mode));
      this.roots.set(mode, p);
    }
    return p;
  }

  /** n bytes of a stream cut in parts (text, docs, records) from offset start. */
  async bytes(kind, start, n) {
    const { part_bytes: size, parts } = this.m[kind];
    const pieces = [];
    for (let s = start; s < start + n;) {
      const k = Math.floor(s / size);
      const len = Math.min(start + n - s, (k + 1) * size - s);
      pieces.push(this.range(parts[k], s - k * size, len));
      s += len;
    }
    const got = await Promise.all(pieces);
    if (got.length === 1) return got[0];
    const out = new Uint8Array(n);
    let o = 0;
    for (const g of got) { out.set(g, o); o += g.length; }
    return out;
  }

  /** Child i of an internal node; its nodes are at level `level` of the mode. */
  child(mode, node, i, level) {
    const index = node.first + i;
    const id = `${mode}/${level}/${index}`;
    let p = this.nodes.get(id);
    if (!p) {
      const part = this.m.modes[mode].levels[level].parts[node.part[i]];
      p = this.range(part, node.off[i], node.size[i]).then((b) =>
        level === 0 ? leafNode(b, index * this.m.leaf) : internalNode(b));
      p.catch(() => this.nodes.delete(id));
      this.nodes.set(id, p);
    }
    return p;
  }

  /** cmp of the suffix at pos, with the text when its key is shorter than the query. */
  compare(mode, pos, key, q, checked) {
    const r = cmp(key, q);
    if (r !== UNKNOWN) return r;
    let p = checked.get(pos);
    if (p === undefined) {
      this.stats.checks++;
      const n = Math.min(q.length + 1, this.m.notes - pos);
      p = this.round([this.bytes('text', pos, n)]).then(([t]) => {
        const v = cmp(modeValues(t, mode, Math.min(q.length, n)), q);
        return v === UNKNOWN ? LESS : v; // a suffix shorter than the query comes first
      });
      checked.set(pos, p);
    }
    return p;
  }

  /** The first entry of the node for which test(compare) is true (or node.n). */
  async first(mode, node, q, test, checked) {
    let lo = 0;
    let hi = node.n;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      let r = this.compare(mode, node.pos[mid], node.keys[mid], q, checked);
      if (typeof r !== 'number') r = await r;
      if (test(r)) hi = mid;
      else lo = mid + 1;
    }
    return lo;
  }

  /**
   * The range of the suffixes that start with q: {start, end, inner, edges}.
   * inner: the children fully inside the range, {sum, mode, node, i, level};
   * edges: the ranks of the 2 leaves at its ends that are in the range,
   * {leaf, from, to}.
   */
  async locate(mode, q) {
    if (q.length < 1 || q.length > this.m.cap) throw new RangeError(`1 to ${this.m.cap} values`);
    const checked = new Map();
    const notLess = (r) => r !== LESS;
    const greater = (r) => r === GREATER;
    const inner = [];
    const levels = this.m.modes[mode].levels.length;
    let lo = await this.root(mode);
    let hi = lo;
    for (let level = levels - 1; level >= 0; level--) {
      const a = Math.max(0, (await this.first(mode, lo, q, notLess, checked)) - 1);
      const b = Math.max(0, (await this.first(mode, hi, q, greater, checked)) - 1);
      const add = (node, i) => inner.push({ sum: node.sums[i], node, i, level });
      if (lo === hi) for (let i = a + 1; i < b; i++) add(lo, i);
      else {
        for (let i = a + 1; i < lo.n; i++) add(lo, i);
        for (let i = 0; i < b; i++) add(hi, i);
      }
      [lo, hi] = await this.round([this.child(mode, lo, a, level), this.child(mode, hi, b, level)]);
    }
    const s = await this.first(mode, lo, q, notLess, checked);
    const e = await this.first(mode, hi, q, greater, checked);
    const start = lo.first + s;
    const end = hi.first + e;
    const edges = [];
    if (start < end) {
      if (lo === hi) edges.push({ leaf: lo, from: s, to: e });
      else edges.push({ leaf: lo, from: s, to: lo.n }, { leaf: hi, from: 0, to: e });
    }
    return { start, end, inner: start < end ? inner : [], edges };
  }

  /** {matches, files, ids}: the number of files with the values q, and the k smallest file ids. */
  async find(mode, q, k) {
    q = Uint8Array.from(q);
    const { start, end, inner, edges } = await this.locate(mode, q);
    const m = q.length;
    let dups = 0;
    const lists = [];
    for (const { sum } of inner) {
      dups += sum.hist[m - 1] ?? 0;
      lists.push(sum.ids);
    }
    for (const { leaf, from, to } of edges) {
      for (let r = from; r < to; r++) if (leaf.dup[r] >= m) dups++;
      lists.push(leaf.ids.subarray(from, to));
    }
    return { matches: end - start, files: end - start - dups, ids: SMALLEST(lists, k) };
  }

  /** {files, ids}: all the files with the values q, ascending, or ids null when more than cap. */
  async findAll(mode, q, cap) {
    const r = await this.find(mode, q, this.m.k);
    if (r.files > cap) return { files: r.files, ids: null };
    if (r.files <= this.m.k) return { files: r.files, ids: r.ids };
    const { inner, edges } = await this.locate(mode, Uint8Array.from(q));
    const ids = new Set();
    for (const { leaf, from, to } of edges) for (let i = from; i < to; i++) ids.add(leaf.ids[i]);
    // a child with fewer than k files has them all in its summary; open the others
    let todo = inner;
    while (todo.length) {
      const open = todo.filter((x) => x.sum.ids.length >= this.m.k);
      for (const x of todo) if (x.sum.ids.length < this.m.k) x.sum.ids.forEach((id) => ids.add(id));
      const nodes = await this.round(open.map((x) => this.child(mode, x.node, x.i, x.level)));
      todo = [];
      nodes.forEach((node, j) => {
        if (open[j].level === 0) node.ids.forEach((id) => ids.add(id));
        else for (let i = 0; i < node.n; i++) todo.push({ sum: node.sums[i], node, i, level: open[j].level - 1 });
      });
    }
    return { files: ids.size, ids: [...ids].sort((a, b) => a - b) };
  }

  /** The docs entries of file ids: {start, family, record, end} (1 round, blocks of 256 files). */
  async docs(ids) {
    const BLOCK = 256;
    const total = this.m.files + 1; // one more entry: the end of the last record
    const blocks = [...new Set(ids.flatMap((id) => [Math.floor(id / BLOCK), Math.floor((id + 1) / BLOCK)]))];
    await this.round(blocks.map((b) => {
      let p = this.docBlocks.get(b);
      if (!p) {
        const n = Math.min(BLOCK, total - b * BLOCK);
        p = this.bytes('docs', b * BLOCK * 16, n * 16).then((raw) => new DataView(raw.buffer, raw.byteOffset, raw.length));
        p.catch(() => this.docBlocks.delete(b));
        this.docBlocks.set(b, p);
      }
      return p;
    }));
    const entry = async (id) => {
      const v = await this.docBlocks.get(Math.floor(id / BLOCK));
      const o = (id % BLOCK) * 16;
      return { start: v.getUint32(o, true), family: v.getUint32(o + 4, true), record: Number(v.getBigUint64(o + 8, true)) };
    };
    return Promise.all(ids.map(async (id) => ({ ...(await entry(id)), end: (await entry(id + 1)).record })));
  }

  /** The records of file ids (1 round for the docs entries, 1 for the records). */
  async records(ids) {
    const missing = [...new Set(ids.filter((id) => !this.recordCache.has(id)))];
    if (missing.length) {
      const entries = await this.docs(missing);
      const raws = await this.round(entries.map((e) => this.bytes('records', e.record, e.end - e.record)));
      missing.forEach((id, j) => this.recordCache.set(id, parseRecord(raws[j], id, entries[j].family, this.m.sources)));
    }
    return ids.map((id) => this.recordCache.get(id));
  }
}

/** A record of static.py record(). */
export function parseRecord(b, id, family, sources) {
  const v = new DataView(b.buffer, b.byteOffset, b.length);
  const dec = new TextDecoder();
  let o = 0;
  const ppq = v.getUint32(0, true);
  const copies = v.getUint32(4, true);
  const versions = v.getUint32(8, true);
  const source = v.getUint16(12, true);
  o = 14;
  const nameLen = v.getUint16(o, true);
  const name = dec.decode(b.subarray(o + 2, o + 2 + nameLen));
  o += 2 + nameLen;
  const text = () => {
    const n = v.getUint16(o, true);
    const out = n === 65535 ? null : dec.decode(b.subarray(o + 2, o + 2 + n));
    o += 2 + (n === 65535 ? 0 : n);
    return out;
  };
  const title = text();
  const label = text();
  const t = v.getUint16(o, true);
  o += 2;
  const tempo = { ticks: [], mspq: [] };
  for (let i = 0; i < t; i++) tempo.ticks.push(v.getUint32(o + 4 * i, true));
  for (let i = 0; i < t; i++) tempo.mspq.push(v.getUint32(o + 4 * (t + i), true));
  o += 8 * t;
  const n = v.getUint32(o, true);
  o += 4;
  const pitches = b.slice(o, o + n);
  o += n;
  const ticks = new Array(n);
  const at = { o };
  for (let i = 0, tick = 0; i < n; i++) ticks[i] = tick += varint(b, at);
  return {
    id, name, title, label, source: source === 65535 ? null : sources[source], copies, versions, family, ppq,
    pitches: [...pitches], ticks, tempo,
  };
}
