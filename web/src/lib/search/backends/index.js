// The backends of the page. Each one gives the primitives of core.js.
//
// URL parameters (else the values of the build, else the defaults):
//   ?backend=server|static|sqlite
//   ?static=<url of a static index>      VITE_STATIC_URL
//   ?sqlite=<url of the bucket>          VITE_SQLITE_BASE, with ?db=<database prefix> (VITE_SQLITE_DB)

const params = new URLSearchParams(globalThis.location?.search ?? '');
const env = import.meta.env ?? {};

export const config = {
  static: params.get('static') ?? env.VITE_STATIC_URL ?? 'http://127.0.0.1:8766',
  sqliteBase: params.get('sqlite') ?? env.VITE_SQLITE_BASE ?? 'http://127.0.0.1:8768',
  sqliteDb: params.get('db') ?? env.VITE_SQLITE_DB ?? 'what-the-midi-dev',
};

export const BACKENDS = [
  {
    id: 'server',
    label: 'Server',
    about: 'what-the-midi serve: suffix arrays in the memory of a server',
    load: async () => (await import('./server.js')).serverBackend(''),
  },
  {
    id: 'static',
    label: 'Static index',
    about: 'suffix array in blocks, read from a bucket with range GETs, no server',
    load: async () => (await import('./static.js')).staticBackend(config.static),
  },
  env.VITE_HAS_READER !== false && {
    id: 'sqlite',
    label: 'SQLite in browser',
    about: 'FTS5 in SQLite (WebAssembly), read from a bucket with range GETs, no server',
    load: async () => (await import('./sqlite.js')).sqliteBackend(config.sqliteBase, config.sqliteDb),
  },
].filter(Boolean);
