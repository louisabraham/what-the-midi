// The backends of the page. Each one gives the primitives of core.js.
//
// URL parameters (else the values of the build, else the defaults):
//   ?backend=server|static
//   ?static=<url of a static index>      VITE_STATIC_URL
//
// The server backend is only in a build with VITE_SERVER (npm run build:server);
// it is then the default. The first backend of the list is the default.

const params = new URLSearchParams(globalThis.location?.search ?? '');
const env = import.meta.env ?? {};

export const config = {
  static: params.get('static') ?? env.VITE_STATIC_URL ?? 'http://127.0.0.1:8766',
};

export const BACKENDS = [
  import.meta.env.VITE_SERVER && {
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
].filter(Boolean);
