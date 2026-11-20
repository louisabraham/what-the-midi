import { existsSync } from 'node:fs';
import { resolve } from 'node:path';
import { defineConfig } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';

// The SQLite backend needs the reduck-sqlite reader, a private package: from
// a sibling checkout (READER, default ../../reduck-sqlite/reader, built with
// `npm run build:ts`), else a stub, and the page hides that backend.
const reader = resolve(import.meta.dirname, process.env.READER ?? '../../reduck-sqlite/reader');
const readerEntry = resolve(reader, 'dist/index.js');
const hasReader = existsSync(readerEntry);

// `npm run dev` proxies the API to `what-the-midi serve` (port 8765)
export default defineConfig({
  plugins: [svelte()],
  resolve: { alias: { 'reduck-reader': hasReader ? readerEntry : resolve(import.meta.dirname, 'src/lib/search/backends/no-reader.js') } },
  define: { 'import.meta.env.VITE_HAS_READER': JSON.stringify(hasReader) },
  // the Bravura music font is embedded in VexFlow
  build: { chunkSizeWarningLimit: 1500 },
  server: { proxy: { '/api': 'http://127.0.0.1:8765' }, fs: { allow: ['.', reader] } },
});
