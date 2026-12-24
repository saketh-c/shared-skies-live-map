import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://localhost:8000",
        changeOrigin: true,
      },
    },
  },
  build: {
    target: "es2022",
    // One small style sheet: a tab whose own failed to load would come up unstyled.
    cssCodeSplit: false,
    sourcemap: false,
    minify: "esbuild",
    rollupOptions: {
      output: {
        // React on its own, or Rollup folds it into the Leaflet chunk and every
        // visitor downloads Leaflet, which only the classic map needs.
        manualChunks(id) {
          if (/node_modules\/(react|react-dom|scheduler)\//.test(id)) return "react-vendor";
          if (/node_modules\/(leaflet|react-leaflet|@react-leaflet)\//.test(id)) return "leaflet-vendor";
        },
      },
    },
  },
});
