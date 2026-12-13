import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

// The built bundle is served by the Python WebUI server under /static/dist/,
// while the dev server proxies API + Socket.IO calls to the running backend.
export default defineConfig({
  base: '/static/dist/',
  plugins: [react(), tailwindcss()],
  build: {
    outDir: '../plugins/web_ui/static/dist',
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://localhost:8080', changeOrigin: true },
      '/avatars': { target: 'http://localhost:8080', changeOrigin: true },
      '/socket.io': { target: 'http://localhost:8080', ws: true },
    },
  },
});
