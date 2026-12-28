import type { Evidence, ImportChoices, ImportRow, Part } from "./types";
import { key } from "./search";

export interface VersionedItem { partId: string; expectedMembershipVersion: string }
export type ManagementAction =
  | { action: "group"; modelId: string; groupName: string | null; items: VersionedItem[] }
  | { action: "rename"; modelId: string; name: string }
  | { action: "archive" | "restore"; modelId: string }
  | { action: "merge"; modelId: string; targetModelId: string }
  | { action: "transfer"; mode: "add" | "move" | "remove"; modelId: string; targetModelId?: string; items: VersionedItem[] }
  | { action: "copy" | "split"; modelId: string; brand: string; name: string; items: VersionedItem[]; keepSource?: boolean }
  | { action: "annotate"; modelId: string; partId: string; expectedMembershipVersion: string; quantity: number | null; note?: string; evidence?: Evidence[] };

export type PoolAction = ManagementAction
  | { action: "create"; brand: string; name: string; aliases: string[] }
  | { action: "import"; modelId: string; text: string; choices: ImportChoices; rows: ImportRow[] }
  | { action: "resolve"; pendingId: string; partId: string; source: string; expectedCandidateIds: string[] }
  | { action: "remove"; modelId: string; partId: string; expectedMembershipVersion?: string };

export interface Receipt {
  revision: number;
  modelId?: string;
  added?: number;
  evidenceAdded?: number;
  pending?: number;
  skipped?: number;
}

export type Commit = (action: PoolAction, expectedRevision: number) => Promise<Receipt>;
export type CandidateReply = { parts: Part[]; matches?: Record<string, string[]> };
export type FindCandidates = (input: { q?: string; pns?: string[] }, signal: AbortSignal) => Promise<CandidateReply>;

export function validMembershipVersion(value: string | undefined): boolean {
  return typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
}

/** 精确批查按服务端对每个输入的档案判定预览；一项缺失时保留草稿供重试。 */
export function exactPartsByPn(pns: string[], reply: CandidateReply): Map<string, Part[]> {
  const failure = "主库返回的 PN 匹配信息不完整，请重试查询。";
  if (!reply.matches || !Array.isArray(reply.parts)) throw new Error(failure);
  const parts = new Map(reply.parts.map(part => [part.id, part]));
  const matched = new Map<string, Part[]>();
  for (const input of pns) {
    const pn = key(input);
    if (matched.has(pn)) continue;
    if (!Object.prototype.hasOwnProperty.call(reply.matches, pn)) throw new Error(failure);
    const ids = reply.matches[pn];
    if (!Array.isArray(ids) || new Set(ids).size !== ids.length) throw new Error(failure);
    matched.set(pn, ids.map(id => {
      const part = parts.get(id);
      if (!part) throw new Error(failure);
      return part;
    }));
  }
  return matched;
}
export interface Examples {
  defaultModel: string;
  queries: { title: string; caption: string; q: string }[];
  paste: string;
  sheet: string;
}

export function commandBody(action: PoolAction): Record<string, unknown> {
  if (action.action !== "import") return { ...action };
  return {
    action: "import", modelId: action.modelId,
    rows: action.rows.map(row => {
      if (["ignored", "invalid", "duplicate", "pending"].includes(row.status)) return { line: row.line, ignore: true };
      return {
        line: row.line, rawPn: row.rawPn, position: row.position, condition: row.condition, source: row.source,
        reviewDecision: row.reviewDecision, partId: row.partId, candidateIds: row.candidateIds,
      };
    }),
  };
}
