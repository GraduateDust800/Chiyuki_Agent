import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// The panel is served by FastAPI through ``StaticFiles`` at ``/``, so every
// asset URL must stay relative. ``panel_dist`` is what the plugin actually
// serves; this project is the editable source for it.
export default defineConfig({
  base: './',
  plugins: [vue()],
  build: {
    outDir: '../panel_dist',
    emptyOutDir: true,
  },
})
