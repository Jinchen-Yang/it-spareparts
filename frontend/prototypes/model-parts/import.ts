import type { Catalog, Evidence, ImportChoices, ImportRow, Member, Part, Pending } from "./types.ts";
import { key } from "./search.ts";
import { parseImportRows } from "./importRows.ts";

type SourceFields = Pick<Pending, "rawPn" | "position" | "condition" | "source">;

function confirmedDetail(row: SourceFields): Evidence {
  return { rawPns: [row.rawPn], position: row.position, condition: row.condition, source: row.source, status: "confirmed" };
}

export function exactLocalParts(parts: Part[], rawPn: string) {
  const pn = key(rawPn);
  const exact = parts.filter(part => key(part.pn) === pn);
  return exact.length ? exact : parts.filter(part => part.aliases.some(alias => key(alias) === pn));
}

function evidenceKey(rawPn: string, detail: Omit<SourceFields, "rawPn">) {
  return JSON.stringify([key(rawPn), detail.position.trim(), detail.condition.trim(), detail.source.trim()]);
}

/** 记录逐行决定后的明细，供同一预览中后续各行准确判重。 */
function membershipIndex(members: Member[]) {
  const byPart = new Map<string, Set<string>>();
  const byRaw = new Map<string, Set<string>>();
  function rememberRaw(raw: string, partId: string) {
    const ids = byRaw.get(raw) ?? new Set<string>();
    ids.add(partId);
    byRaw.set(raw, ids);
  }
  for (const member of members) {
    const existing = new Set<string>();
    for (const detail of member.evidence) {
      for (const raw of detail.rawPns) {
        rememberRaw(key(raw), member.partId);
        if (detail.status === "confirmed") existing.add(evidenceKey(raw, detail));
      }
    }
    byPart.set(member.partId, existing);
  }
  return { byPart, byRaw, rememberRaw };
}

export function previewImport(state: Catalog, modelId: string, text: string, choices: ImportChoices = {}, exactMatches?: ReadonlyMap<string, Part[]>): ImportRow[] {
  if (!state.models.some(model => model.id === modelId)) throw new Error("请先选择一个机型");
  const index = membershipIndex(state.members.filter(m => m.modelId === modelId));
  const waiting = new Set(state.pending.filter(p => p.modelId === modelId).map(p => key(p.rawPn)));
  const queued = new Set<string>();
  return parseImportRows(text).map(({ issue, ...fields }): ImportRow => {
    const base = { ...fields, candidateIds: [] as string[] };
    if (issue) return { ...base, ...issue };
    const choice = choices[fields.line];
    if (choice?.ignore) return { ...base, status: "ignored", note: "本次跳过" };
    const raw = key(fields.rawPn);
    const candidates = exactMatches ? exactMatches.get(raw) : exactLocalParts(state.parts, raw);
    if (!candidates) throw new Error("主库缺少该 PN 的匹配结果，请重新预览。");
    const candidateIds = candidates.map(part => part.id);
    if (choice?.partId && !candidateIds.includes(choice.partId)) {
      return { ...fields, candidateIds, status: "invalid", note: "所选档案与此行 PN 不匹配，请重新核对" };
    }
    const partId = choice?.partId ?? (candidateIds.length === 1 ? candidateIds[0] : undefined);
    const row = { ...fields, partId, candidateIds };
    if (waiting.has(raw)) return { ...row, status: "pending", note: "已在本机型待核清单" };
    const value = evidenceKey(fields.rawPn, fields);
    const bare = !(fields.position || fields.condition || fields.source);
    if (!partId) {
      const prior = [...(index.byRaw.get(raw) ?? [])];
      const duplicates = bare ? prior : prior.filter(id => index.byPart.get(id)?.has(value));
      if (duplicates.length) {
        return { ...row, partId: duplicates.length === 1 ? duplicates[0] : undefined, status: "duplicate",
          note: bare ? "本机型已有此原号，可补充部位、适用配置或来源后再核对" : "本机型或本批已含此原号与相同适用明细" };
      }
      if (queued.has(raw)) return { ...row, status: "duplicate", note: "本批已有此原号待核" };
      queued.add(raw);
      return candidates.length
        ? { ...row, status: "ambiguous", note: "别名对应多个档案" }
        : { ...row, status: "unknown", note: "档案中未找到此 PN" };
    }
    const existing = index.byPart.get(partId);
    if (existing) {
      if (existing.has(value) || bare) {
        return { ...row, status: "duplicate", note: "本机型或本批已含此归属与资料" };
      }
      existing.add(value);
      index.rememberRaw(raw, partId);
      return { ...row, status: "evidence", note: "保留原归属，追加本行的适用明细" };
    }
    index.byPart.set(partId, new Set([value]));
    index.rememberRaw(raw, partId);
    const isStandard = candidates.some(part => part.id === partId && key(part.pn) === raw);
    return { ...row, status: "match", note: isStandard ? "标准 PN 精确匹配" : "已匹配对应档案" };
  });
}

export function applyImport(state: Catalog, modelId: string, text: string, choices: ImportChoices = {}) {
  const rows = previewImport(state, modelId, text, choices);
  const members = new Map(state.members.filter(m => m.modelId === modelId).map(m => [m.partId, m]));
  const changes = new Map<string, Member>();
  const toCheck: Pending[] = [];
  let added = 0, evidenceAdded = 0;
  for (const row of rows) {
    if ((row.status === "match" || row.status === "evidence") && row.partId) {
      const existing = changes.get(row.partId) ?? members.get(row.partId);
      const detail = confirmedDetail(row);
      changes.set(row.partId, existing ? { ...existing, evidence: [...existing.evidence, detail] }
        : { modelId, partId: row.partId, evidence: [detail] });
      if (existing) evidenceAdded++;
      else added++;
    } else if (row.status === "ambiguous" || row.status === "unknown") {
      toCheck.push({
        modelId, id: "pending:" + modelId + ":" + key(row.rawPn), rawPn: row.rawPn,
        position: row.position, condition: row.condition, source: row.source, reason: row.status, candidateIds: row.candidateIds,
      });
    }
  }
  const next: Catalog = changes.size || toCheck.length ? {
    ...state, revision: state.revision + 1,
    members: [...state.members.map(m => m.modelId === modelId ? changes.get(m.partId) ?? m : m),
      ...[...changes.values()].filter(m => !members.has(m.partId))],
    pending: [...state.pending, ...toCheck],
  } : state;
  return { state: next, added, evidenceAdded, pending: toCheck.length, skipped: rows.length - added - evidenceAdded - toCheck.length };
}

export function resolvePending(state: Catalog, pendingId: string, partId: string, source: string, expectedCandidateIds?: string[]): Catalog {
  const row = state.pending.find(p => p.id === pendingId);
  if (!row) throw new Error("这条待核记录已处理，请刷新清单");
  const ids = exactLocalParts(state.parts, row.rawPn).map(part => part.id);
  if (expectedCandidateIds && (ids.length !== expectedCandidateIds.length || ids.some(id => !expectedCandidateIds.includes(id)))) {
    throw Object.assign(new Error("候选已变更，请重新核对"), { status: 409 });
  }
  if (!state.parts.some(p => p.id === partId) || (ids.length && !ids.includes(partId))) throw new Error("请选择这条记录对应的有效档案");
  if (!source.trim()) throw new Error("请填写核对依据或来源");
  const confirmed = confirmedDetail({ ...row, source: [...new Set([row.source.trim(), source.trim()].filter(Boolean))].join(" / ") });
  const existing = state.members.find(m => m.modelId === row.modelId && m.partId === partId);
  const duplicate = existing?.evidence.some(detail => detail.status === "confirmed" && detail.rawPns.some(raw =>
    evidenceKey(raw, detail) === evidenceKey(row.rawPn, confirmed)));
  const members = existing
    ? state.members.map(m => m === existing && !duplicate ? { ...m, evidence: [...m.evidence, confirmed] } : m)
    : [...state.members, { modelId: row.modelId, partId, evidence: [confirmed] }];
  return { ...state, revision: state.revision + 1, pending: state.pending.filter(p => p.id !== pendingId), members };
}
