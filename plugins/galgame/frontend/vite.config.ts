import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import { fileURLToPath, URL } from "node:url";

// The backend serves the build output from plugins/galgame/static.
export default defineConfig({
  plugins: [vue()],
  base: "./",
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  build: {
    outDir: "../static",
    emptyOutDir: true,
    assetsDir: "app",
    chunkSizeWarningLimit: 900,
  },
  server: {
    port: 5199,
    proxy: {
      "/api": "http://127.0.0.1:8092",
      "/assets": "http://127.0.0.1:8092",
    },
  },
});
