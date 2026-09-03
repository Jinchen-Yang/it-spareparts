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
const esc = (s?: string) => (s ?? "—").replace(/\|/g, "\\|").replace(/\n/g, " ");

const lines: string[] = [];
lines.push("# 前端对后端的接口契约（由 frontend/src/api/index.ts 自动生成）");
lines.push("");
lines.push("> 每改一次页面就重新生成一次：`cd frontend && npm run api-contract`。这份清单就是「前端反推出来的后端功能」——列出的每个接口都有页面在用；没有页面用的接口不要做。");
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
lines.push("## 实体类型");
lines.push("");
lines.push("字段级定义见 `frontend/src/domain/types.ts`（与 `docs/02-电商系统结构草案.md` §2 对应）。后端响应按该文件的接口形状返回即可，前端不需要改页面。");
lines.push("");

const out = resolve(import.meta.dirname, "../../docs/api-contract.md");
writeFileSync(out, lines.join("\n"), "utf-8");
console.log(`written ${out}: ${CONTRACT.length} endpoints, ${byPage.size} pages`);
