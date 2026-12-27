import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { shopBreakpoints } from "./scripts/shopBreakpoints";

const unified = process.env.VITE_UNIFIED_MODE === "true";
const base = unified ? "/shop/" : process.env.VITE_BASE || "/";

export default defineConfig({
  plugins: [react()],
  css: { postcss: { plugins: [shopBreakpoints()] } },
  base,
  server: {
    host: "127.0.0.1",
    port: Number(process.env.VITE_PORT) || 28080,
    strictPort: true,
    proxy: {
      [base + "api"]: {
        target: process.env.VITE_API_PROXY_TARGET || "http://127.0.0.1:28081",
        changeOrigin: true,
        rewrite: (path) => path.slice(base.length - 1),
      },
      ...(unified ? { "/api/": { target: process.env.VITE_MAIN_PROXY_TARGET || "http://127.0.0.1:8000" } } : {}),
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
