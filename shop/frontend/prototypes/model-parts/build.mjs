import { mkdir, writeFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "vite";

// 交付为单个离线 HTML，复用商城锁定的 React、图标和设计变量。
const root = fileURLToPath(new URL(".", import.meta.url));
const target = process.argv[2];
if (!target) throw new Error("请传入输出 HTML 的路径。");
const result = await build({
  root,
  configFile: false,
  logLevel: "warn",
  define: { "process.env.NODE_ENV": JSON.stringify("production") },
  esbuild: { jsx: "automatic" },
  build: {
    write: false,
    target: "es2022",
    cssCodeSplit: false,
    lib: { entry: resolve(root, "main.tsx"), name: "ModelPartsPrototype", formats: ["iife"] },
    rollupOptions: { output: { inlineDynamicImports: true } },
  },
});
const files = (Array.isArray(result) ? result : [result]).flatMap(bundle => bundle.output);
const script = files.find(file => file.type === "chunk" && file.isEntry);
const css = files.find(file => file.type === "asset" && file.fileName.endsWith(".css"));
if (!script || !css || files.length !== 2) throw new Error("原型构建产物必须只包含一个脚本和一个样式。");
const html = `<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'">
<link rel="icon" href="data:,"><title>机型备件池 · 备件图库原型</title>
<style>${String(css.source).replace(/<\/style/gi, "<\\/style")}</style>
</head><body><div id="root"></div><noscript>请启用浏览器 JavaScript 来操作机型备件池原型。</noscript>
<script>${script.code.replace(/<\/script/gi, "<\\/script")}</script></body></html>`;
const path = resolve(target);
await mkdir(dirname(path), { recursive: true });
await writeFile(path, html, { mode: 0o600 });
console.log(path);
