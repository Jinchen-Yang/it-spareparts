import type { Catalog, Machine, Member, Part, SearchFilters, SearchResult } from "./types.ts";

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

function extractModels(query: string, state: Catalog) {
  const phrase = key(query);
  const identities = new Set(state.parts.flatMap((part) => [part.pn, ...part.aliases]).map(key));
  const spans = new Map<string, { start: number; end: number; modelIds: Set<string> }>();
  for (const model of state.models) {
    for (const name of [model.name, ...model.aliases]) {
      const chunks = key(name).match(/[a-z]+|[0-9]+|[\p{Script=Han}]+|[^\s]/gu) ?? [];
      if (!chunks.length) continue;
      const pattern = new RegExp("(?<![a-z0-9._/+\\-])" + chunks.map(escaped).join("\\s*") + "(?![a-z0-9._/+\\-])", "gu");
      for (const match of phrase.matchAll(pattern)) {
        if (identities.has(key(match[0]))) continue; // 和 PN 整值相同优先走 PN 通道。
        const start = match.index!, end = start + match[0].length;
        const range = start + "/" + end;
        const span = spans.get(range) ?? { start, end, modelIds: new Set<string>() };
        span.modelIds.add(model.id);
        spans.set(range, span);
      }
    }
  }
  const constraints: Set<string>[] = [], remaining: string[] = [];
  let offset = 0;
  for (const span of [...spans.values()].sort((a, b) => a.start - b.start || b.end - a.end)) {
    if (span.start < offset) continue;
    remaining.push(phrase.slice(offset, span.start));
    constraints.push(span.modelIds);
    offset = span.end;
  }
  remaining.push(phrase.slice(offset));
  return { constraints, remaining: remaining.join(" ") };
}

function queryTerms(query: string, state: Catalog): string[] {
  // 识别紧邻的机型品牌和部件词，保留其他中文串，不任意拆分字母数字料号。
  const dictionary = new Set([
    ...synonyms.flat(),
    ...state.models.map((model) => key(model.brand)),
    ...state.parts.map((part) => key(part.category)),
  ]);
  const chinese = [...dictionary].filter((word) => /^\p{Script=Han}+$/u.test(word)).sort((a, b) => b.length - a.length);
  const phrase = searchable(query).replace(/\bpower\s+supply\b/g, "psu");
  const runs = phrase.match(/[\p{Script=Han}]+|[a-z0-9][a-z0-9._/+\-]*/gu) ?? [];
  const terms: string[] = [];
  for (const run of runs) {
    if (!/^\p{Script=Han}/u.test(run)) {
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

function inStock(part: Part, stock: SearchFilters["stock"]): boolean {
  switch (stock) {
    case "all": return true;
    case "good": return part.good !== null && part.good > 0;
    case "bad": return part.bad !== null && part.bad > 0;
    case "zero": return part.good === 0 && part.bad === 0;
    case "unknown": return part.good === null || part.bad === null;
  }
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

function memberIdentity(term: string, member: Member): Match | undefined {
  const raw = member.rawPns?.find((pn) => key(pn) === term);
  return raw ? { rank: 3, reason: "机型清单原号 · " + raw } : undefined;
}

function matchTerm(term: string, part: Part, model: Machine, member: Member, localOnly: Set<string>): Match | undefined {
  const pn = key(part.pn);
  if (pn === term) return { rank: 4, reason: "标准 PN 精确匹配" };
  const alias = part.aliases.find((item) => key(item) === term);
  if (alias) return { rank: 3, reason: "PN 别名 · " + alias };
  const local = memberIdentity(term, member);
  if (local || localOnly.has(term)) return local;
  if (pn.startsWith(term)) return { rank: 2, reason: "标准 PN 前缀" };

  const variations = synonyms.find((group) => group.includes(term)) ?? [term];
  const matches = (value: string) => variations.some((word) => textMatches(value, word));
  const fields: [string, string[]][] = [
    ["品牌", [model.brand]],
    ["机型", [model.name]],
    ["机型别名", model.aliases],
    ["部件", [part.category]],
    ["规格", part.specs],
    ["描述", [part.name]],
    ["部位", [member.position]],
    ["配置", [member.condition]],
    ["来源", [member.source]],
  ];
  for (const [label, values] of fields) {
    const value = values.find(matches);
    if (value) return { rank: 1, reason: label + " · " + value };
  }
  return undefined;
}

type QueryGroup = { literal: string; constraints: Set<string>[]; terms: string[] };

function matchGroup(group: QueryGroup, part: Part, model: Machine, member: Member, localOnly: Set<string>): Match[] | undefined {
  if (group.literal === key(part.pn)) return [{ rank: 4, reason: "标准 PN 精确匹配" }];
  const exactAlias = part.aliases.find((alias) => group.literal === key(alias));
  if (exactAlias) return [{ rank: 3, reason: "PN 别名 · " + exactAlias }];
  const raw = memberIdentity(group.literal, member);
  if (raw) return [raw];
  if (localOnly.has(group.literal)) return undefined;
  if (group.literal && !group.terms.length && !group.constraints.length) return undefined;
  if (group.constraints.some((ids) => !ids.has(model.id))) return undefined;
  const evidence: Match[] = [];
  if (group.constraints.length) evidence.push({ rank: 1, reason: "机型 · " + model.name });
  for (const term of group.terms) {
    const match = matchTerm(term, part, model, member, localOnly);
    if (!match) return undefined;
    evidence.push(match);
  }
  return evidence;
}

export function searchCatalog(state: Catalog, filters: SearchFilters): SearchResult[] {
  const query = key(filters.q);
  const alternatives = query.includes("|") ? query.split("|").map((item) => item.trim()).filter(Boolean) : [query];
  const groups: QueryGroup[] = [];
  for (const alternative of alternatives) {
    if (!alternative) {
      groups.push({ literal: "", constraints: [], terms: [] });
      continue;
    }
    const { constraints, remaining } = extractModels(alternative, state);
    const terms = queryTerms(remaining, state);
    groups.push({ literal: alternative, constraints, terms });
  }
  if (!groups.length) return [];
  const models = new Map(state.models.map((model) => [model.id, model]));
  const parts = new Map(state.parts.map((part) => [part.id, part]));
  // 依某机型资料核实的现场原号，只解释这条机型关系。正式档案的 PN/别名仍全局可查。
  const globalIds = new Set(state.parts.flatMap((p) => [p.pn, ...p.aliases]).map(key));
  const localOnly = new Set(state.members.flatMap((m) => m.rawPns ?? []).map(key).filter((pn) => !globalIds.has(pn)));
  const hits = new Map<string, SearchResult & { rank: number }>();
  for (const member of state.members) {
    if (filters.modelId && member.modelId !== filters.modelId) continue;
    const model = models.get(member.modelId);
    const part = parts.get(member.partId);
    if (!model || !part || (filters.category && part.category !== filters.category) || !inStock(part, filters.stock)) continue;
    // 每组的全部条件必须落在同一条归属。多组同时命中这条归属也只收录一次。
    const matches = groups.map((group) => matchGroup(group, part, model, member, localOnly)).filter((match): match is Match[] => match !== undefined);
    if (!matches.length) continue;
    const evidence = matches.flat();
    const rank = Math.max(0, ...evidence.map((item) => item.rank));
    const hit = hits.get(part.id) ?? { part, members: [], reasons: [], rank: 0 };
    hit.rank = Math.max(hit.rank, rank);
    hit.members.push(member);
    hit.reasons = [...new Set([...hit.reasons, ...evidence.map((item) => item.reason)])];
    hits.set(part.id, hit);
  }
  return [...hits.values()]
    .sort((a, b) => b.rank - a.rank || (query ? a.part.pn.localeCompare(b.part.pn, "en") : 0))
    .map(({ part, members, reasons }) => ({ part, members, reasons }));
}
