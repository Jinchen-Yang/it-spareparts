export interface Machine {
  id: string;
  brand: string;
  name: string;
  aliases: string[];
}

export interface Part {
  id: string;
  pn: string;
  name: string;
  aliases: string[];
  category: string;
  specs: string[];
  good: number | null;
  bad: number | null;
}

export interface Evidence {
  rawPns: string[];
  position: string;
  condition: string;
  source: string;
  status: "confirmed" | "needs_review";
}

export interface Member {
  modelId: string;
  partId: string;
  membershipVersion?: string;
  quantity?: number | null;
  note?: string;
  evidence: Evidence[]; // 部位、配置、来源和原号属于同一份适用记录。
}

export interface Pending {
  id: string;
  modelId: string;
  rawPn: string;
  position: string;
  condition: string;
  source: string;
  reason: "unknown" | "ambiguous";
  candidateIds: string[];
}

export interface Catalog {
  version: 2 | 3;
  revision: number;
  models: Machine[];
  parts: Part[];
  members: Member[];
  pending: Pending[];
}

export interface SearchFilters {
  q: string;
  modelId: string; // 空字符串表示全部机型。
  category: string; // 空字符串表示全部部件类别。
  stock: "all" | "good" | "bad" | "zero" | "unknown";
}

export interface SearchResult {
  part: Part;
  members: Member[]; // 只包含满足本次查询的机型归属。
  reasons: string[];
}

export type ImportChoices = Record<number, { ignore?: boolean; partId?: string }>;
export interface ImportRow {
  line: number; // 从 1 起，指向原始输入行，跳过表头也保留原行号。
  rawPn: string;
  reviewDecision?: string; // 有此列的核对表保留原结论，仅“确认纳入”继续匹配。
  position: string;
  condition: string;
  source: string;
  status: "match" | "evidence" | "duplicate" | "ambiguous" | "unknown" | "pending" | "invalid" | "ignored";
  partId?: string;
  candidateIds: string[];
  note: string;
}
