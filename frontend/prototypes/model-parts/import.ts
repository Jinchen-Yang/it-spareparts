import type { Catalog, ImportChoices, ImportRow, Member, Part, Pending } from "./types.ts";
import { key } from "./search.ts";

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

function ensureModel(state: Catalog, modelId: string) {
  if (!state.models.some((model) => model.id === modelId)) throw new Error("请先选择一个机型");
}

export function previewImport(state: Catalog, modelId: string, text: string, choices: ImportChoices = {}, exactMatches?: ReadonlyMap<string, Part[]>): ImportRow[] {
  ensureModel(state, modelId);
  const lines = readClipboard(text);
  const header = columnLayout(lines[0]);
  if (header) lines.shift();
  const columns = header ?? { rawPn: 0, position: 1, condition: 2, source: 3 };
  const scoped = state.members.filter((m) => m.modelId === modelId);
  const members = new Set(scoped.map((m) => m.partId));
  const confirmedRaw = new Map<string, string[]>();
  for (const member of scoped) {
    for (const raw of member.rawPns ?? []) {
      const id = key(raw);
      const ids = confirmedRaw.get(id) ?? [];
      if (!ids.includes(member.partId)) ids.push(member.partId);
      confirmedRaw.set(id, ids);
    }
  }
  const waiting = new Set(state.pending.filter((p) => p.modelId === modelId).map((p) => key(p.rawPn)));
  const batchParts = new Set<string>(), batchRaw = new Set<string>();
  return lines.map(({ line, cells, error }): ImportRow => {
    const rawPn = cells[columns.rawPn] ?? "";
    const input = key(rawPn);
    const reviewDecision = header && header.reviewDecision >= 0 ? (cells[header.reviewDecision] ?? "") : undefined;
    const base = {
      line, rawPn, position: cells[columns.position] ?? "", condition: cells[columns.condition] ?? "",
      source: cells[columns.source] ?? "", candidateIds: [] as string[], reviewDecision,
    };
    if (reviewDecision !== undefined && reviewDecision !== "确认纳入") {
      return { ...base, status: "ignored", note: "请先在源表标记「确认纳入」，再粘贴预览" };
    }
    if (choices[line]?.ignore) return { ...base, status: "ignored", note: "本次跳过" };
    if (error || !rawPn || (!header && cells.slice(4).some(Boolean))) {
      return { ...base, status: "invalid", note: error || (!rawPn ? "缺少 PN" : "无表头时请按 PN、部位、适用配置、来源四列粘贴") };
    }
    let candidates = exactMatches?.get(input);
    if (!exactMatches) {
      const exact = state.parts.filter((part) => key(part.pn) === input);
      candidates = exact.length ? exact : state.parts.filter((part) => part.aliases.some((alias) => key(alias) === input));
    }
    if (!candidates) throw new Error("主库缺少该 PN 的匹配结果，请重新预览。");
    const candidateIds = candidates.map((part) => part.id);
    const choice = choices[line]?.partId;
    if (choice && !candidateIds.includes(choice)) {
      return { ...base, candidateIds, status: "invalid", note: "所选档案与此行 PN 不匹配，请重新核对" };
    }
    const prior = confirmedRaw.get(input);
    if (prior && !choice) {
      const pns = prior.map((id) => state.parts.find((part) => part.id === id)?.pn ?? id);
      return { ...base, candidateIds, partId: prior.length === 1 ? prior[0] : undefined, status: "duplicate", note: "此原号已在本机型核定为 " + pns.join("、") };
    }
    const partId = choice ?? (candidates.length === 1 ? candidates[0].id : undefined);
    const row = { ...base, partId, candidateIds };
    if (waiting.has(input)) return { ...row, status: "pending", note: "已在本机型待核清单" };
    // 同一个歧义别名的两行可以由人分别指向两个料号。已消歧的行按档案身份去重。
    if (partId ? batchParts.has(partId) : batchRaw.has(input)) {
      return { ...row, status: "duplicate", note: "与本批前一行重复" };
    }
    batchRaw.add(input);
    if (partId) batchParts.add(partId);
    if (partId && members.has(partId)) return { ...row, status: "duplicate", note: "已在本机型池中" };
    if (!partId) {
      return candidates.length
        ? { ...row, status: "ambiguous", note: "别名对应多个档案" }
        : { ...row, status: "unknown", note: "档案中未找到此 PN" };
    }
    const isStandard = candidates.some(part => part.id === partId && key(part.pn) === input);
    const note = isStandard ? "标准 PN 精确匹配" : (choice ? "已选择对应的档案" : "按原号匹配档案");
    return { ...row, status: "match", note };
  });
}

export function applyImport(state: Catalog, modelId: string, text: string, choices: ImportChoices = {}) {
  const rows = previewImport(state, modelId, text, choices);
  const additions: Member[] = [];
  const toCheck: Pending[] = [];
  for (const row of rows) {
    const fields = { modelId, position: row.position, condition: row.condition, source: row.source };
    if (row.status === "match" && row.partId) {
      additions.push({ ...fields, partId: row.partId, rawPns: [row.rawPn] });
    } else if (row.status === "ambiguous" || row.status === "unknown") {
      toCheck.push({
        ...fields, id: "pending:" + modelId + ":" + key(row.rawPn), rawPn: row.rawPn,
        reason: row.status, candidateIds: row.candidateIds,
      });
    }
  }
  const next: Catalog = additions.length || toCheck.length ? {
    ...state, revision: state.revision + 1, members: [...state.members, ...additions], pending: [...state.pending, ...toCheck],
  } : state;
  return { state: next, added: additions.length, pending: toCheck.length, skipped: rows.length - additions.length - toCheck.length };
}

export function resolvePending(state: Catalog, pendingId: string, partId: string, source: string): Catalog {
  const row = state.pending.find((p) => p.id === pendingId);
  if (!row) throw new Error("这条待核记录已处理，请刷新清单");
  const part = state.parts.find((p) => p.id === partId);
  if (!part || (row.reason === "ambiguous" && !row.candidateIds.includes(partId))) {
    throw new Error("请选择这条记录对应的有效档案");
  }
  if (!source.trim()) throw new Error("请填写核对依据或来源");
  const evidence = [...new Set([row.source.trim(), source.trim()].filter(Boolean))].join(" / ");
  const confirmed: Member = {
    modelId: row.modelId, partId, position: row.position, condition: row.condition, rawPns: [row.rawPn],
    source: key(part.pn) === key(row.rawPn) ? evidence : evidence + "（录入原号 " + row.rawPn + "）",
  };
  const existing = state.members.find((m) => m.modelId === row.modelId && m.partId === partId);
  let members: Member[];
  if (existing) {
    const position = row.position && row.position !== existing.position ? "部位 " + row.position : "";
    const condition = row.condition && row.condition !== existing.condition ? "配置 " + row.condition : "";
    const note = [confirmed.source, position, condition].filter(Boolean).join("，");
    const source = [existing.source, note].filter(Boolean).join(" / ");
    const previous = existing.rawPns ?? [];
    const rawPns = previous.some((raw) => key(raw) === key(row.rawPn)) ? previous : [...previous, row.rawPn];
    members = state.members.map((m) => m === existing ? { ...m, source, rawPns } : m);
  } else {
    members = [...state.members, confirmed];
  }
  return {
    ...state, revision: state.revision + 1, pending: state.pending.filter((p) => p.id !== pendingId),
    members,
  };
}
