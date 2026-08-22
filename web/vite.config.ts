import { defineConfig } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';

/**
 * Two ways this app reaches the API, and only two:
 *
 *  - `npm run dev` serves on 5173 and proxies /api to the Python process, so
 *    the two halves are developed independently.
 *  - `npm run build` emits ./dist, which the Python process serves itself at
 *    the same origin as /api.
 *
 * Either way the frontend only ever knows relative /api URLs. There is no
 * build-time host, no generated client, and no import that crosses into the
 * Python source tree.
 */
export default defineConfig({
  plugins: [svelte()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: process.env.KB_API ?? 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: true,
  },
});
