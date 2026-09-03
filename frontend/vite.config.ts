import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { viteSingleFile } from "vite-plugin-singlefile";

// 原型期：所有数据来自 src/mock（内存），不代理后端。
// 后端就绪后在这里加 /api 代理，并把 src/api 里的 mock 实现换成 fetch。
// VITE_SINGLEFILE=1 时把整个原型打成一个 HTML（dist/index.html），可直接发给业务方双击打开。
const singleFile = process.env.VITE_SINGLEFILE === "1";

export default defineConfig({
  plugins: [react(), ...(singleFile ? [viteSingleFile()] : [])],
  base: process.env.VITE_BASE || "/",
  server: { port: Number(process.env.VITE_PORT) || 5174 },
  build: singleFile
    ? {}
    : {
        rollupOptions: {
          output: {
            manualChunks(id: string) {
              if (!id.includes("node_modules")) return undefined;
              if (/node_modules\/(react|react-dom|react-router|react-router-dom|scheduler)\//.test(id)) return "vendor-react";
              return undefined;
            },
          },
        },
      },
});
