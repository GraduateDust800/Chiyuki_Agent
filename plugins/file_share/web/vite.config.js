import { defineConfig } from 'vite';
import vue from '@vitejs/plugin-vue';

// The bundle is served by the standalone file_share HTTP server at ``/``.
// ``npm run dev`` proxies API + downloads to the plugin server on :8090.
export default defineConfig({
  base: '/',
  plugins: [vue()],
  build: {
    outDir: '../static',
    emptyOutDir: true,
    assetsDir: 'assets',
  },
  server: {
    port: 5190,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8090', changeOrigin: true },
      '/f': { target: 'http://127.0.0.1:8090', changeOrigin: true },
    },
  },
});
