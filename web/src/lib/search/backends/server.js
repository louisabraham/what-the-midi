// The server backend: `what-the-midi serve` answers the primitives of
// core.js over HTTP (whatthemidi/server.py), from the numpy index.

export function serverBackend(base = '') {
  base = base.replace(/\/+$/, '');
  const families = new Map();
  const records = new Map();
  const stats = { requests: 0, bytes: 0 };

  async function call(path, body) {
    const res = await fetch(`${base}${path}`, body === undefined ? {} : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const text = await res.text();
    stats.requests++;
    stats.bytes += text.length;
    const data = (() => { try { return JSON.parse(text); } catch { return { error: text || res.statusText }; } })();
    if (!res.ok) throw new Error(data.error || res.statusText);
    return data;
  }

  return {
    id: 'server',
    stats,
    info() {
      return (this._info ??= call('/api/info'));
    },
    async find(mode, patterns, { k = 50, allCap = 0 } = {}) {
      const out = await call('/api/find', { mode, patterns: patterns.map((p) => Array.from(p)), k, all_cap: allCap });
      for (const r of out) r.families?.forEach((f, i) => families.set(r.ids[i], f));
      return out;
    },
    async families(ids) {
      const missing = ids.filter((id) => !families.has(id));
      if (missing.length) await this.records(missing);
      return ids.map((id) => families.get(id));
    },
    async records(ids) {
      const missing = [...new Set(ids.filter((id) => !records.has(id)))];
      if (missing.length) {
        for (const r of await call('/api/records', { ids: missing })) {
          records.set(r.id, r);
          families.set(r.id, r.family);
        }
      }
      return ids.map((id) => records.get(id));
    },
  };
}
