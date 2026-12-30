// Reads a static index (whatthemidi/static.py, version 3) with HTTP GETs
// only: S3, R2, a CDN, or any static host that answers range requests. No
// server, no dependency: it runs in a browser and in Node (18 or later:
// DecompressionStream).
//
//   const ix = await StaticIndex.open(httpStore('https://<bucket host>/<prefix>'));
//   await ix.find('exact', [76, 75, 76, 75, 76, 71, 74, 72, 69], 50)   {matches, files, ids}
//   await ix.find('octave', [76, 75, 76, 75, 76, 71, 74, 72, 69], 50)  the same at every octave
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
// "octave" searches the exact tree once per octave shift, at the same time.

import { octaveShifts } from './search/modes.js';

const LESS = -1;
const EQUAL = 0;
const GREATER = 1;
const UNKNOWN = 2;
const SEP = 255;
const FORMAT = 'what-the-midi-static';
const VERSION = 3;
const CACHE_BYTES = 16e6; // bytes read (compressed) that the cache keeps

/**
 * A cache with a limit on the total size of its entries. The entry with the
 * oldest use goes first; the newest entry always stays.
 */
class Cache {
  constructor(max) {
    this.max = max;
    this.size = 0;
    this.map = new Map(); // in order of use
  }

  get(key) {
    const e = this.map.get(key);
    if (!e) return undefined;
    this.map.delete(key);
    this.map.set(key, e);
    return e.value;
  }

  set(key, value, size) {
    this.delete(key);
    this.map.set(key, { value, size });
    this.size += size;
    for (const k of this.map.keys()) {
      if (this.size <= this.max || k === key) break;
      this.delete(k);
    }
  }

  delete(key) {
    this.size -= this.map.get(key)?.size ?? 0;
    this.map.delete(key);
  }
}

/** A node of the index: raw deflate (static.py deflate()). */
async function inflate(b) {
  const stream = new Blob([b]).stream().pipeThrough(new DecompressionStream('deflate-raw'));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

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
 * GETs <base>/<key>: a public bucket, a CDN, a static server. Some hosts
 * (Hugging Face) redirect each GET to an address of their CDN that is valid
 * for the whole file for some time: the range GETs after the first one go
 * directly to that address, until it fails.
 */
export function httpStore(base, { headers = {}, fetch: f = (...a) => globalThis.fetch(...a) } = {}) {
  base = base.replace(/\/+$/, '');
  const addresses = new Map(); // key -> the address after the redirect
  const load = async (key, url, init) => {
    const res = await f(url, init);
    if (!res.ok) throw new Error(`GET ${key}: ${res.status} ${res.statusText}`);
    return { res, b: new Uint8Array(await res.arrayBuffer()) };
  };
  return {
    async get(key) {
      return (await retryNetwork(() => load(key, `${base}/${key}`, { headers }))).b;
    },
    async getRange(key, off, n) {
      // no-store: with its cache, Chrome does the GETs of one file one after the other (100 GETs: 10 s, not 1 s)
      const init = { cache: 'no-store', headers: { ...headers, Range: `bytes=${off}-${off + n - 1}` } };
      const address = addresses.get(key);
      if (address) {
        try {
          const { res, b } = await load(key, address, init);
          if (res.status === 206) return b;
        } catch { /* too old: ask for a new address */ }
        if (addresses.get(key) === address) addresses.delete(key);
      }
      const { res, b } = await retryNetwork(() => load(key, `${base}/${key}`, init));
      if (res.redirected) addresses.set(key, res.url);
      return res.status === 206 ? b : b.subarray(off, off + n); // a server that ignores Range
    },
  };
}

function u32(bytes, off, n) {
  const at = bytes.byteOffset + off;
  if (at % 4 === 0) return new Uint32Array(bytes.buffer, at, n);
  return new Uint32Array(bytes.slice(off, off + 4 * n).buffer);
}

/**
 * The keys of a node: c[i] values of the key before, then len[i] values from
 * the node. Key i is b[at[i]] to b[at[i + 1] - 1]: one array for all the
 * keys, because one array per key takes 10 times more memory.
 */
function keys(bytes, off, n, c, len) {
  const at = new Uint32Array(n + 1);
  for (let i = 0; i < n; i++) at[i + 1] = at[i] + c[i] + len[i];
  const b = new Uint8Array(at[n]);
  for (let i = 0; i < n; i++) {
    if (c[i]) b.copyWithin(at[i], at[i - 1], at[i - 1] + c[i]);
    b.set(bytes.subarray(off, off + len[i]), at[i] + c[i]);
    off += len[i];
  }
  return [{ b, at }, off];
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

/** octave: the summaries have a second histogram (dupo). */
function internalNode(b, octave) {
  const [n, first] = u32(b, 0, 2);
  let o = 8;
  const arr = () => { const a = u32(b, o, n); o += 4 * n; return a; };
  const pos = arr(), part = arr(), off = arr(), size = arr();
  const c = b.subarray(o, o + n);
  const len = b.subarray(o + n, o + 2 * n);
  const [ks, end] = keys(b, o + 2 * n, n, c, len);
  // summaries: ids (the k smallest distinct file ids), hist (#{dup >= m}, m = 1..) and histo (dupo)
  const at = { o: end };
  const sums = new Array(n);
  const counts = () => {
    const h = varint(b, at);
    const out = new Array(h);
    for (let j = 0; j < h; j++) out[j] = varint(b, at);
    return out;
  };
  for (let i = 0; i < n; i++) {
    const count = varint(b, at);
    const ids = new Array(count);
    for (let j = 0, id = 0; j < count; j++) ids[j] = id += varint(b, at);
    const hist = counts();
    sums[i] = { ids, hist, histo: octave ? counts() : null };
  }
  return { n, first, pos, part, off, size, keys: ks, sums };
}

/** A leaf: no positions, but the file (ids) and the start in the file (off) of each suffix. */
function leafNode(b, first, idBytes, octave) {
  const n = u32(b, 0, 1)[0];
  let o = 4;
  const ids = new Uint32Array(n);
  for (let k = 0; k < idBytes; k++, o += n) for (let i = 0; i < n; i++) ids[i] += b[o + i] * 2 ** (8 * k);
  const off = new Uint32Array(n);
  const at = { o };
  for (let i = 0; i < n; i++) off[i] = varint(b, at);
  o = at.o;
  const c = b.subarray(o, o + n);
  const len = b.subarray(o + n, o + 2 * n);
  const dup = b.subarray(o + 2 * n, o + 3 * n);
  o += 3 * n;
  const dupo = octave ? b.subarray(o, o + n) : null;
  if (octave) o += n;
  return { n, first, ids, off, dup, dupo, keys: keys(b, o, n, c, len)[0] };
}

/** Compares the suffix that starts with b[from] to b[to - 1] to the query, on the first q.length values. */
function cmp(b, from, to, q) {
  const n = Math.min(to - from, q.length);
  for (let i = 0; i < n; i++) {
    if (b[from + i] !== q[i]) return b[from + i] < q[i] ? LESS : GREATER;
  }
  return to - from >= q.length ? EQUAL : UNKNOWN;
}

/** The values of a mode from the exact text t (n values; t has one more byte for the intervals). */
function modeValues(t, mode, n) {
  const out = new Uint8Array(n);
  for (let i = 0; i < n; i++) {
    const p = t[i];
    if (mode === 'exact') out[i] = p;
    else {
      const next = t[i + 1];
      out[i] = p === SEP || next === undefined || next === SEP ? SEP : next - p + 127;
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
  constructor(store, prefix, cacheBytes = CACHE_BYTES) {
    this.store = store;
    this.prefix = prefix ? prefix.replace(/\/*$/, '/') : '';
    this.roots = new Map(); // always kept: one per mode
    this.cache = new Cache(cacheBytes); // nodes, blocks of docs entries, records
    this.stats = { requests: 0, bytes: 0, rounds: 0, checks: 0 };
  }

  /** Reads manifest.json and the root of the exact mode (1 round of 2 GETs). */
  static async open(store, { prefix = '', cacheBytes } = {}) {
    const ix = new StaticIndex(store, prefix, cacheBytes);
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
    const packed = this.m?.pack?.at[key];
    if (packed) return this.range(key, 0, packed[1]);
    const b = await this.store.get(this.prefix + key);
    if (!b) throw new Error(`no object ${this.prefix + key}`);
    this.stats.requests++;
    this.stats.bytes += b.length;
    return b;
  }

  async range(key, off, n) {
    const pack = this.m.pack; // all the objects in one file (static.py pack()): at[key] = [start, size]
    if (pack) {
      off += pack.at[key][0];
      key = pack.file;
    }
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

  /** The promise of load(), from the cache if it is there. size: the bytes that load() reads. */
  cached(key, size, load) {
    let p = this.cache.get(key);
    if (!p) {
      p = load();
      p.catch(() => this.cache.delete(key));
      this.cache.set(key, p, size);
    }
    return p;
  }

  root(mode) {
    if (!this.m.modes[mode]) throw new Error(`this index has no ${mode} mode`);
    let p = this.roots.get(mode);
    if (!p) {
      p = this.get(this.m.modes[mode].root).then(inflate).then((b) => internalNode(b, this.m.modes[mode].octave));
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
    return this.cached(`${mode}/${level}/${index}`, node.size[i], async () => {
      const { levels, octave, id_bytes: idBytes } = this.m.modes[mode];
      const b = await inflate(await this.range(levels[level].parts[node.part[i]], node.off[i], node.size[i]));
      return level === 0 ? leafNode(b, index * this.m.leaf, idBytes, octave) : internalNode(b, octave);
    });
  }

  /**
   * cmp of the suffix of entry i of node, with the text when its key is
   * shorter than the query. A leaf has the start of the suffix in its file:
   * the docs entry of the file gives the start of the file in the text.
   */
  compare(mode, node, i, q, checked) {
    const { b, at } = node.keys;
    const r = cmp(b, at[i], at[i + 1], q);
    if (r !== UNKNOWN) return r;
    const id = node.pos ? `p${node.pos[i]}` : `f${node.ids[i]}+${node.off[i]}`;
    let p = checked.get(id);
    if (p === undefined) {
      this.stats.checks++;
      p = (async () => {
        const pos = node.pos ? node.pos[i] : (await this.docs([node.ids[i]]))[0].start + node.off[i];
        const n = Math.min(q.length + 1, this.m.notes - pos);
        const [t] = await this.round([this.bytes('text', pos, n)]);
        const values = modeValues(t, mode, Math.min(q.length, n));
        const v = cmp(values, 0, values.length, q);
        return v === UNKNOWN ? LESS : v; // a suffix shorter than the query comes first
      })();
      checked.set(id, p);
    }
    return p;
  }

  /** The first entry of the node for which test(compare) is true (or node.n). */
  async first(mode, node, q, test, checked) {
    let lo = 0;
    let hi = node.n;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      let r = this.compare(mode, node, mid, q, checked);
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
    if (mode === 'octave') return this.findOctave(Uint8Array.from(q), k);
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

  /**
   * find() of "octave": the exact tree at each octave shift of q, at the same
   * time. dupo counts the files of the ranges of 2 shifts once.
   */
  async findOctave(q, k) {
    if (!this.m.modes.exact?.octave) throw new Error('this index has no octave mode');
    const m = q.length;
    const found = await Promise.all(octaveShifts(q).map((s) => this.locate('exact', q.map((v) => v + s))));
    let matches = 0;
    let dups = 0;
    const lists = [];
    for (const { start, end, inner, edges } of found) {
      matches += end - start;
      for (const { sum } of inner) {
        dups += sum.histo[m - 1] ?? 0;
        lists.push(sum.ids);
      }
      for (const { leaf, from, to } of edges) {
        for (let r = from; r < to; r++) if (leaf.dupo[r] >= m) dups++;
        lists.push(leaf.ids.subarray(from, to));
      }
    }
    return { matches, files: matches - dups, ids: SMALLEST(lists, k) };
  }

  /** {files, ids}: all the files with the values q, ascending, or ids null when more than cap. */
  async findAll(mode, q, cap) {
    const r = await this.find(mode, q, this.m.k);
    if (r.files > cap) return { files: r.files, ids: null };
    if (r.files <= this.m.k) return { files: r.files, ids: r.ids };
    if (mode === 'octave') {
      // each shift has at most r.files <= cap files
      const parts = await Promise.all(octaveShifts(q).map((s) => this.findAll('exact', Array.from(q, (v) => v + s), cap)));
      const ids = new Set(parts.flatMap((p) => p.ids));
      return { files: ids.size, ids: [...ids].sort((a, b) => a - b) };
    }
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
    const numbers = [...new Set(ids.flatMap((id) => [Math.floor(id / BLOCK), Math.floor((id + 1) / BLOCK)]))];
    const views = await this.round(numbers.map((k) => {
      const size = Math.min(BLOCK, total - k * BLOCK) * 16;
      return this.cached(`docs/${k}`, size, async () => {
        const raw = await this.bytes('docs', k * BLOCK * 16, size);
        return new DataView(raw.buffer, raw.byteOffset, raw.length);
      });
    }));
    const blocks = new Map(numbers.map((k, j) => [k, views[j]]));
    const entry = (id) => {
      const v = blocks.get(Math.floor(id / BLOCK));
      const o = (id % BLOCK) * 16;
      return { start: v.getUint32(o, true), family: v.getUint32(o + 4, true), record: Number(v.getBigUint64(o + 8, true)) };
    };
    return ids.map((id) => ({ ...entry(id), end: entry(id + 1).record }));
  }

  /** The records of file ids (1 round for the docs entries, 1 for the records). */
  async records(ids) {
    const found = new Map(ids.map((id) => [id, this.cache.get(`record/${id}`)]));
    const missing = [...found.keys()].filter((id) => !found.get(id));
    if (missing.length) {
      const entries = await this.docs(missing);
      const raws = await this.round(entries.map((e) => this.bytes('records', e.record, e.end - e.record)));
      const records = await Promise.all(raws.map(inflate)); // each record is compressed alone
      missing.forEach((id, j) => {
        const r = parseRecord(records[j], id, entries[j].family, this.m.sources);
        found.set(id, r);
        this.cache.set(`record/${id}`, r, raws[j].length);
      });
    }
    return ids.map((id) => found.get(id));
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
