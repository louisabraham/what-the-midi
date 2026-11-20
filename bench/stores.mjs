// A folder as an object store (get, getRange): a static index, or the copy
// that sqlite-convert writes with -to file://. A missing key gives undefined.

import { open as openFile, readFile } from 'node:fs/promises';
import { join } from 'node:path';

export function folderStore(dir) {
  const missing = (e) => { if (e.code === 'ENOENT') return undefined; throw e; };
  return {
    async get(key) {
      const b = await readFile(join(dir, key)).catch(missing);
      return b && new Uint8Array(b.buffer, b.byteOffset, b.length);
    },
    async getRange(key, off, n) {
      const f = await openFile(join(dir, key));
      try {
        const b = new Uint8Array(n);
        const { bytesRead } = await f.read(b, 0, n, off);
        return b.subarray(0, bytesRead);
      } finally {
        await f.close();
      }
    },
  };
}
