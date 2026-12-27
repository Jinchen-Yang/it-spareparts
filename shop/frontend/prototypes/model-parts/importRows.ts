import { key } from "./search.ts";
import type { ImportRow } from "./types.ts";

type ParsedLine = { line: number; cells: string[]; error?: string };

/** Excel 剪贴板使用 TSV，带换行或制表符的单元格可用双引号包裹。 */
function readClipboard(text: string): ParsedLine[] {
  const input = text.replace(/^\uFEFF/, "").replace(/\r\n?/g, "\n");
  const result: ParsedLine[] = [];
  let line = 1, start = 1;
  let cells: string[] = [], field = "", quoted = false, closed = false, error = "";
  function finishRow() {
    cells.push(field.trim());
    if (error || cells.some(Boolean)) result.push({ line: start, cells, error });
    cells = []; field = ""; closed = false; error = "";
  }
  for (let i = 0; i < input.length; i++) {
    const char = input[i];
    if (quoted) {
      if (char === '"') {
        if (input[i + 1] === '"') { field += '"'; i++; }
        else { quoted = false; closed = true; }
      } else {
        field += char;
        if (char === "\n") line++;
      }
    } else if (char === "\t") {
      cells.push(field.trim()); field = ""; closed = false;
    } else if (char === "\n") {
      finishRow(); start = ++line;
    } else if (char === '"' && !field && !closed) {
      quoted = true;
    } else {
      if (closed && char.trim()) error = "带引号的单元格后有多余内容";
      field += char;
    }
  }
  if (quoted) error = "有一个单元格的引号未闭合";
  finishRow();
  return result;
}

const headerNames = {
  rawPn: ["pn", "备件pn", "料号", "备件料号", "原文编号"],
  position: ["部件", "部位", "位置", "部件位置", "安装位置"],
  condition: ["配置", "适用配置", "条件", "适用配置或位置"],
  source: ["来源", "依据", "核对依据", "核对依据与版本", "来源版本", "来源/版本", "来源与版本"],
  reviewDecision: ["核对结果", "核对结论"],
};

function columnLayout(first: ParsedLine | undefined) {
  const headers = first?.cells.map((name) => key(name).replace(/\s+/g, "")) ?? [];
  const indices = Object.fromEntries(Object.entries(headerNames).map(([field, names]) => [
    field, headers.findIndex((name) => names.includes(name)),
  ])) as Record<keyof typeof headerNames, number>;
  return indices.rawPn >= 0 && !first?.error ? indices : null;
}

type SourceRow = Pick<ImportRow, "line" | "rawPn" | "position" | "condition" | "source" | "reviewDecision">;
type ParsedRow = SourceRow & { issue?: { status: "invalid" | "ignored"; note: string } };

function fieldError(row: SourceRow): string | undefined {
  const fields: [string, string, number][] = [
    ["PN", row.rawPn, 256], ["部位", row.position, 512],
    ["适用配置", row.condition, 512], ["来源", row.source, 2048],
  ];
  for (const [label, text, limit] of fields) {
    if (Array.from(text).length > limit) return label + "最多 " + limit + " 个字符";
    if (/[\u0000\ud800-\udfff]/u.test(text)) return label + "包含无效字符";
  }
  if (new TextEncoder().encode(key(row.rawPn)).length > 2048) return "规范化后的原号过长";
}

/** 先处理源表结论，再校验需要处理的行。候选查询与逐行预览复用相同的输入。 */
export function parseImportRows(text: string): ParsedRow[] {
  const lines = readClipboard(text);
  const header = columnLayout(lines[0]);
  if (header) lines.shift();
  const columns = header ?? { rawPn: 0, position: 1, condition: 2, source: 3 };
  return lines.map(({ line, cells, error }) => {
    const reviewDecision = header && header.reviewDecision >= 0 ? (cells[header.reviewDecision] ?? "") : undefined;
    const row = { line, rawPn: cells[columns.rawPn] ?? "", position: cells[columns.position] ?? "",
      condition: cells[columns.condition] ?? "", source: cells[columns.source] ?? "", reviewDecision };
    if (reviewDecision !== undefined && reviewDecision !== "确认纳入") {
      return { ...row, issue: { status: "ignored", note: "请先在源表标记「确认纳入」，再粘贴预览" } };
    }
    const issue = error || (!row.rawPn && "缺少 PN")
      || (!header && cells.slice(4).some(Boolean) && "无表头时请按 PN、部位、适用配置、来源四列粘贴") || fieldError(row);
    return issue ? { ...row, issue: { status: "invalid", note: issue } } : row;
  });
}
