/**
 * 从 src/api/index.ts 的 CONTRACT 生成 docs/api-contract.md。
 * 运行：npm run api-contract（node --experimental-strip-types）
 */
import { writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { CONTRACT, type EndpointSpec } from "../src/api/index.ts";

const byPage = new Map<string, EndpointSpec[]>();
for (const e of CONTRACT) {
  for (const p of e.pages) {
    const list = byPage.get(p) ?? [];
    if (!list.includes(e)) list.push(e);
    byPage.set(p, list);
  }
}
const esc = (s?: string) => (s ?? "—").replace(/\|/g, "\\|").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/\n/g, " ");

const lines: string[] = [];
lines.push("# 前端对后端的接口契约（由 frontend/src/api/index.ts 自动生成）");
lines.push("");
lines.push("> 页面接口有变更时执行：`cd frontend && npm run api-contract`。这里只列当前前端已接入的接口；后端基础设施接口和后续步骤的计划接口不在本清单中。");
lines.push("");
lines.push(`共 ${CONTRACT.length} 个接口，涉及 ${byPage.size} 个页面。`);
lines.push("");
lines.push("## 按接口");
lines.push("");
lines.push("| 方法 | 路径 | 用途 | 请求 | 响应 | 备注 | 使用页面 |");
lines.push("| --- | --- | --- | --- | --- | --- | --- |");
for (const e of CONTRACT) {
  lines.push(`| ${e.method} | \`${e.path}\` | ${esc(e.summary)} | ${esc(e.request)} | ${esc(e.response)} | ${esc(e.notes)} | ${e.pages.join("、")} |`);
}
lines.push("");
lines.push("## 按页面");
lines.push("");
for (const [page, list] of byPage) {
  lines.push(`### ${page}`);
  lines.push("");
  for (const e of list) lines.push(`- \`${e.method} ${e.path}\` — ${e.summary}`);
  lines.push("");
}
lines.push("## 响应类型");
lines.push("");
lines.push("响应类型定义在 `frontend/src/api/types.ts`，HTTP 客户端在 `frontend/src/api/client.ts`。后端完整契约可在运行服务的 `/api/docs` 和 `/api/openapi.json` 查看。所有请求使用同源会话 cookie；登录之外的写请求同时携带 `X-CSRF-Token`。");
lines.push("");

const out = resolve(import.meta.dirname, "../../docs/api-contract.md");
writeFileSync(out, lines.join("\n"), "utf-8");
console.log(`written ${out}: ${CONTRACT.length} endpoints, ${byPage.size} pages`);
