import type { Catalog, Evidence, Machine, Part, SearchFilters, SearchResult } from "./types.ts";

const synonyms = [
  ["新华三", "华三", "h3c"],
  ["电源", "psu"],
  ["风扇", "fan"],
  ["主板", "motherboard"],
  ["网卡", "nic"],
  ["阵列卡", "raid卡"],
];

/** PN 比较只统一宽窄、大小写和两端空白。型号后缀和 PN 内的分隔符有业务含义。 */
export function key(text: string): string {
  return text.normalize("NFKC").trim().toLowerCase();
}

function searchable(text: string): string {
  return key(text).replace(/(\d)\s+(kw|w|gbps|gb|tb|gbe|ghz|mhz|mm)(?![a-z0-9])/g, "$1$2");
}

function escaped(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

type PnIdentities = Map<string, "part" | "evidence">;

function pnIdentities(state: Catalog): PnIdentities {
  const identities: PnIdentities = new Map();
  for (const member of state.members) {
    for (const detail of member.evidence) {
      if (detail.status !== "confirmed") continue;
      for (const raw of detail.rawPns) identities.set(key(raw), "evidence");
    }
  }
  // 正式 PN 和档案别名在每个归属均可查，即使另一个机型也将其记作现场原号。
  for (const part of state.parts) {
    for (const pn of [part.pn, ...part.aliases]) identities.set(key(pn), "part");
  }
  return identities;
}

function insideWord(phrase: string, offset: number): boolean {
  if (!offset || offset === phrase.length) return false;
  return /[a-z0-9._/+\-]{2}|\p{Script=Han}{2}/u.test(phrase.slice(offset - 1, offset + 1));
}

function extractNames(phrase: string, state: Catalog, identities: PnIdentities) {
  const spans = new Map<string, { start: number; end: number; modelIds?: Set<string> }>();
  for (const model of state.models) {
    for (const name of [model.name, ...model.aliases]) {
      const chunks = key(name).match(/[a-z]+|[0-9]+|[\p{Script=Han}]+|[^\s]/gu) ?? [];
      if (!chunks.length) continue;
      const pattern = new RegExp("(?<![a-z0-9._/+\\-])" + chunks.map(escaped).join("\\s*") + "(?![a-z0-9._/+\\-])", "gu");
      for (const match of phrase.matchAll(pattern)) {
        const start = match.index!, end = start + match[0].length;
        const range = start + "/" + end;
        const modelIds = spans.get(range)?.modelIds ?? new Set<string>();
        modelIds.add(model.id);
        spans.set(range, { start, end, modelIds });
      }
    }
  }
  // 用字面量定位完整料号，保留其中的空格、标点和混合文字。相同跨度上，料号优先于机型。
  for (const pn of identities.keys()) {
    if (!pn || pn.length > phrase.length) continue;
    for (let start = phrase.indexOf(pn); start !== -1; start = phrase.indexOf(pn, start + 1)) {
      const end = start + pn.length;
      if (!insideWord(phrase, start) && !insideWord(phrase, end)) spans.set(start + "/" + end, { start, end });
    }
  }
  const constraints: Set<string>[] = [], pns: string[] = [], remaining: string[] = [];
  let offset = 0;
  for (const span of [...spans.values()].sort((a, b) => a.start - b.start || b.end - a.end)) {
    if (span.start < offset) continue;
    remaining.push(phrase.slice(offset, span.start));
    if (span.modelIds) constraints.push(span.modelIds);
    else pns.push(phrase.slice(span.start, span.end));
    offset = span.end;
  }
  remaining.push(phrase.slice(offset));
  return { constraints, pns, remaining: remaining.join(" ") };
}

function queryTerms(query: string, state: Catalog): string[] {
  // 识别紧邻的机型品牌和部件词，保留其他中文串，不任意拆分字母数字料号。
  const dictionary = new Set([
    ...synonyms.flat(),
    ...state.models.map((model) => key(model.brand)),
    ...state.parts.flatMap(part => [key(part.category), key(part.majorCategory ?? "")]),
  ]);
  const chinese = [...dictionary].filter((word) => /^\p{Script=Han}+$/u.test(word)).sort((a, b) => b.length - a.length);
  const phrase = searchable(query).replace(/\bpower\s+supply\b/g, "psu");
  const runs = phrase.split(/\s+/u).flatMap(token => {
    if (!/[^\p{C}\p{Z}\p{M}]/u.test(token)) return [];
    // 只忽略常用分隔符。其他文字、组合 emoji 和 A&B 等字面词不能拆掉或漏掉。
    const pattern = /\p{Script=Han}+|[a-z0-9][a-z0-9._/+\-]*/gu;
    if (/[^,;:、。]/u.test(token.replace(pattern, ""))) return [token];
    return token.match(pattern) ?? [token];
  });
  const terms: string[] = [];
  for (const run of runs) {
    if (!/^\p{Script=Han}+$/u.test(run)) {
      terms.push(run);
      continue;
    }
    let literal = "";
    for (let i = 0; i < run.length;) {
      const word = chinese.find((item) => run.startsWith(item, i));
      if (!word) {
        literal += run[i++];
        continue;
      }
      if (literal) terms.push(literal);
      literal = "";
      terms.push(word);
      i += word.length;
    }
    if (literal) terms.push(literal);
  }
  return [...new Set(terms)];
}

interface Match { rank: number; reason: string }

function textMatches(text: string, term: string): boolean {
  const value = searchable(text);
  // G3/G30、160W/1160W 等带数字规格应按完整数字匹配。长 PN 前缀由独立通道处理。
  if (/\d/.test(term)) {
    return new RegExp("(?<![0-9])" + escaped(term) + "(?![0-9])", "u").test(value);
  }
  return value.includes(term);
}

function evidenceIdentity(term: string, detail?: Evidence): Match | undefined {
  const raw = detail?.rawPns.find((pn) => key(pn) === term);
  return raw ? { rank: 3, reason: "机型清单原号 · " + raw } : undefined;
}

type RequiresEvidence = (pn: string) => boolean;

function matchTerm(term: string, part: Part, model: Machine, detail: Evidence | undefined, requiresEvidence: RequiresEvidence, groupName?: string | null): Match | undefined {
  const pn = key(part.pn);
  if (pn === term) return { rank: 4, reason: "标准 PN 精确匹配" };
  const alias = part.aliases.find((item) => key(item) === term);
  if (alias) return { rank: 3, reason: "PN 别名 · " + alias };
  const local = evidenceIdentity(term, detail);
  if (local || requiresEvidence(term)) return local;
  if (pn.startsWith(term)) return { rank: 2, reason: "标准 PN 前缀" };
  // 单独的符号可作为组名，不能让 “+” 误中 SFP+ 等规格。
  if (!/[\p{L}\p{N}]/u.test(term)) {
    return groupName && textMatches(groupName, term) ? { rank: 1, reason: "自定义组 · " + groupName } : undefined;
  }

  const variations = synonyms.find((group) => group.includes(term)) ?? [term];
  const matches = (value: string) => variations.some((word) => textMatches(value, word));
  const fields: [string, string[]][] = [
    ["品牌", [model.brand]],
    ["机型", [model.name]],
    ["机型别名", model.aliases],
    ["部件", [part.category, part.majorCategory ?? ""]],
    ["自定义组", [groupName ?? ""]],
    ["规格", part.specs],
    ["描述", [part.name]],
  ];
  if (detail) fields.push(["部位", [detail.position]], ["配置", [detail.condition]], ["来源", [detail.source]]);
  for (const [label, values] of fields) {
    const value = values.find(matches);
    if (value) return { rank: 1, reason: label + " · " + value };
  }
  return undefined;
}

type QueryGroup = { literal: string; constraints: Set<string>[]; terms: string[] };

function matchGroup(group: QueryGroup, part: Part, model: Machine, detail: Evidence | undefined, requiresEvidence: RequiresEvidence, groupName?: string | null): Match[] | undefined {
  if (group.literal && !group.terms.length && !group.constraints.length) return undefined;
  if (group.constraints.some((ids) => !ids.has(model.id))) return undefined;
  const evidence: Match[] = [];
  if (group.constraints.length) evidence.push({ rank: 1, reason: "机型 · " + model.name });
  for (const term of group.terms) {
    const match = matchTerm(term, part, model, detail, requiresEvidence, groupName);
    if (!match) return undefined;
    evidence.push(match);
  }
  return evidence;
}

export function searchCatalog(state: Catalog, filters: SearchFilters): SearchResult[] {
  const query = key(filters.q);
  const identities = pnIdentities(state);
  const alternatives = query.includes("|") ? query.split("|").map((item) => item.trim()).filter(Boolean) : [query];
  const groups: QueryGroup[] = [];
  for (const alternative of alternatives) {
    if (!alternative) {
      groups.push({ literal: "", constraints: [], terms: [] });
      continue;
    }
    const { constraints, pns, remaining } = extractNames(alternative, state, identities);
    const terms = [...new Set([...pns, ...queryTerms(remaining, state)])];
    groups.push({ literal: alternative, constraints, terms });
  }
  if (!groups.length) return [];
  const models = new Map(state.models.map((model) => [model.id, model]));
  const parts = new Map(state.parts.map((part) => [part.id, part]));
  const hits = new Map<string, SearchResult & { rank: number }>();
  for (const member of state.members) {
    if (filters.modelId && member.modelId !== filters.modelId) continue;
    const model = models.get(member.modelId);
    const part = parts.get(member.partId);
    if (!model || !part || (filters.category && part.category !== filters.category)) continue;
    // 同组的部位、条件、原号与来源必须出自同一条已核明细。无明细仍能按档案和机型查找。
    const confirmed = member.evidence.filter(detail => detail.status === "confirmed");
    const memberPns = new Set(confirmed.flatMap(detail => detail.rawPns.map(key)));
    const requiresEvidence = (pn: string) => identities.get(pn) === "evidence" || memberPns.has(pn);
    const matched = (confirmed.length ? confirmed : [undefined]).flatMap(detail => {
      const groupsMatched = groups.map(group => matchGroup(group, part, model, detail, requiresEvidence, member.groupName))
        .filter(result => result !== undefined);
      return groupsMatched.length ? [{ detail, reasons: groupsMatched.flat() }] : [];
    });
    if (!matched.length) continue;
    const matches = matched.flatMap(hit => hit.reasons);
    const rank = matches.reduce((best, item) => Math.max(best, item.rank), 0);
    const hit = hits.get(part.id) ?? { part, members: [], reasons: [], rank: 0 };
    hit.rank = Math.max(hit.rank, rank);
    hit.members.push({ ...member, evidence: matched.flatMap(hit => hit.detail ? [hit.detail] : []) });
    hit.reasons = [...new Set([...hit.reasons, ...matches.map((item) => item.reason)])];
    hits.set(part.id, hit);
  }
  return [...hits.values()]
    .sort((a, b) => b.rank - a.rank || (query ? a.part.pn.localeCompare(b.part.pn, "en") : 0))
    .map(({ part, members, reasons }) => ({ part, members, reasons }));
}
