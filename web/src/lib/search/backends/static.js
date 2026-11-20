// The static backend: a static index (whatthemidi/static.py) on a bucket or
// a CDN, read with range GETs (web/src/lib/static-index.js). No server.

import { StaticIndex, httpStore } from '../../static-index.js';

export async function staticBackend(url, { store } = {}) {
  const ix = await StaticIndex.open(store ?? httpStore(url));
  const m = ix.manifest;
  return {
    id: 'static',
    index: ix,
    stats: ix.stats,
    info: async () => ({ name: url, files: m.files, notes: m.notes - m.files, modes: Object.keys(m.modes) }),
    find(mode, patterns, { k = 50, allCap = 0 } = {}) {
      return Promise.all(patterns.map((p) => (allCap ? ix.findAll(mode, p, allCap) : ix.find(mode, p, k))));
    },
    async families(ids) {
      return (await ix.docs(ids)).map((d) => d.family);
    },
    records: (ids) => ix.records(ids),
  };
}
