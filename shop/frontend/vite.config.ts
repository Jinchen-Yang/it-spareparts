import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { shopBreakpoints } from "./scripts/shopBreakpoints";

export default defineConfig({
  plugins: [react()],
  css: { postcss: { plugins: [shopBreakpoints()] } },
  base: process.env.VITE_BASE || "/",
  server: {
    host: "127.0.0.1",
    port: Number(process.env.VITE_PORT) || 28080,
    strictPort: true,
    proxy: {
      "/api": {
        target: process.env.VITE_API_PROXY_TARGET || "http://127.0.0.1:28081",
        changeOrigin: true,
      },
    },
  },
  preview: { host: "127.0.0.1", port: 28080, strictPort: true },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id: string) {
          if (!id.includes("node_modules")) return undefined;
          if (/node_modules\/(react|react-dom|scheduler)\//.test(id)) return "vendor-react";
          return undefined;
        },
      },
    },
  },
});
