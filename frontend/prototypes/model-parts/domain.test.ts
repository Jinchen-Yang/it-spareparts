import assert from "node:assert/strict";
import { test } from "vitest";
import { applyImport, createModel, previewImport, removeMember, resolvePending, searchCatalog } from "./domain.ts";
import { seedCatalog } from "./sample.ts";
import type { Catalog, Part, SearchFilters } from "./types.ts";

const all: SearchFilters = { q: "", stock: "all", category: "", modelId: "" };
const g3 = "r6900-g3", g5 = "r6900-g5", power = "DEMO-P1600-A";
const ids = (state: Catalog, filters: Partial<SearchFilters>) => searchCatalog(state, { ...all, ...filters }).map((hit) => hit.part.id);

test("中文、品牌别名、紧邻型号与规格在同一关系上组合，可继续叠加库存和品类条件", () => {
  const state = seedCatalog();
  for (const q of ["华三6900G3 电源1600W", "华三 R6900 G3 PSU 1600 W", "H3C UniServer R6900 G3 电源 １６００Ｗ"]) {
    const hits = searchCatalog(state, { ...all, q, stock: "good", category: "电源" });
    assert.deepEqual(hits.map((r) => r.part.id), [power]);
    assert.deepEqual(hits[0].members.map((m) => m.modelId), [g3]);
    assert.ok(hits[0].reasons.some((r) => r.includes("规格")));
    assert.ok(hits[0].reasons.some((r) => r.includes("机型")));
  }
  assert.deepEqual(ids(state, { q: "华三6900G3 电源1600W", category: "风扇" }), []);
  assert.deepEqual(ids(state, { q: "华三6900G3 电源1600W", stock: "zero" }), []);
  assert.deepEqual(ids(state, { q: "1400W" }), []);
});

test("明确的机型优先于备注中的机型字样，同一部件的两个归属不能拼成命中", () => {
  const state = seedCatalog();
  const other = state.members.find((m) => m.modelId === g5 && m.partId === power)!;
  other.source = "复核 G3 与 G5 共有的说明";
  for (const q of ["R6900 G3 高密配置", "6900G3 高密配置", "华三6900G3 高密配置"]) {
    assert.deepEqual(ids(state, { q }), []);
  }
  assert.deepEqual(ids(state, { q: "R6900 G5 高密配置" }), [power]);
  assert.deepEqual(ids(state, { q: "后置电源仓 高密配置" }), []);
  assert.deepEqual(ids(state, { q: "R6900 G30" }), []);
  assert.deepEqual(ids(state, { q: "R6900G3A" }), []);
});

test("跨品牌同别名可检出多个机型，同一标准 PN 跨机型只显示一项", () => {
  const state = seedCatalog();
  const extra = createModel(state, { brand: "样例品牌", name: "示例整机", aliases: ["6900G3"] });
  const imported = applyImport(extra.state, extra.modelId, power).state;
  const hits = searchCatalog(imported, { ...all, q: "6900G3 1600W" });
  assert.equal(hits.length, 1);
  assert.deepEqual(hits[0].members.map((m) => m.modelId), [g3, extra.modelId]);
  assert.deepEqual(searchCatalog(imported, { ...all, q: "样例品牌 6900G3 1600W" })[0].members.map((m) => m.modelId), [extra.modelId]);
  const reverse = searchCatalog(imported, { ...all, q: power });
  assert.equal(reverse.length, 1);
  assert.deepEqual(reverse[0].members.map((m) => m.modelId), [g3, g5, extra.modelId]);
  assert.deepEqual(ids(state, { q: "DEMO-CABLE-01" }), []);
  assert.deepEqual(ids(state, { q: "DEMO-FIELD-07" }), []);
});

test("竖线并列整组查询，每组内部求交；库存和品类约束所有组，结果按 PN 和归属去重", () => {
  const state = seedCatalog();
  const pair = { q: "DEMO-P1600-A ｜ DEMO-FAN-A | DEMO-P1600-A" };
  assert.deepEqual(new Set(ids(state, pair)), new Set([power, "DEMO-FAN-A"]));
  assert.deepEqual(ids(state, { ...pair, stock: "good" }), [power]);
  assert.deepEqual(ids(state, { ...pair, category: "风扇" }), ["DEMO-FAN-A"]);
  const machines = searchCatalog(state, { ...all, q: "R6900G3 电源 | R6900G5 风扇" });
  assert.deepEqual(new Set(machines.map((hit) => hit.part.pn)), new Set([power, "DEMO-P1200-B", "DEMO-FAN-B"]));
  assert.deepEqual(machines.find((hit) => hit.part.pn === power)?.members.map((m) => m.modelId), [g3]);
  const shared = searchCatalog(state, { ...all, q: power + "| R6900G5 1600W | R6900G3 1600W" });
  assert.deepEqual(shared[0].members.map((m) => m.modelId), [g3, g5]);
  assert.deepEqual(ids(state, { q: "  |  ｜ " }), []);
  assert.deepEqual(ids(state, { q: "| ! | " }), []);
  assert.deepEqual(ids(state, { q: "|R6900G3 1600W|" }), [power]);
});

test("标准 PN 和后缀完整比较，多个召回渠道按标准整值、别名、前缀、描述排序", () => {
  const state = seedCatalog();
  const base = state.parts[0];
  const extras: Part[] = [
    { ...base, id: "description", pn: "Z-DESCR", name: "DEMO-Q-C 配件", aliases: [] },
    { ...base, id: "prefix", pn: "DEMO-Q-C1", aliases: [] },
    { ...base, id: "alias", pn: "A-OTHER", aliases: ["DEMO-Q-C"] },
    { ...base, id: "canonical", pn: "DEMO-Q-C", aliases: [] },
    { ...base, id: "embeddedModel", pn: "DEMO-R6900G3-X", aliases: [] },
  ];
  state.parts.push(...extras);
  state.members.push(...extras.map((p) => ({ modelId: g5, partId: p.id, condition: "", source: "", position: "" })));
  assert.deepEqual(ids(state, { q: "demo-q-c" }), ["canonical", "alias", "prefix", "description"]);
  assert.deepEqual(ids(state, { q: "DEMO-R6900G3-X" }), ["embeddedModel"]);
  assert.deepEqual(ids(state, { q: "DEMOQC" }), []);
});

test("含中文或内部空格的整值 PN 优先，型号字样不会截走其他机型上的 PN", () => {
  const state = seedCatalog();
  const mixed = { ...state.parts[0], id: "mixed", pn: "组件 R6900 G3 / B", aliases: ["模块 G3_侧"] };
  state.parts.push(mixed);
  state.members.push({ ...state.members.find((m) => m.modelId === g5)!, partId: mixed.id });
  const found = searchCatalog(state, { ...all, q: mixed.pn });
  assert.equal(found[0].part.id, mixed.id);
  assert.equal(found[0].members[0].modelId, g5);
  assert.ok(found[0].reasons.includes("标准 PN 精确匹配"));
  assert.equal(ids(state, { q: "模块 G3_侧" })[0], mixed.id);
});

test("零库存只命中明确的双零；缺少库存映射和只存坏件分别处理", () => {
  const state = seedCatalog();
  assert.ok(ids(state, { q: "R6900G3", stock: "zero" }).includes("DEMO-FAN-A"));
  assert.ok(!ids(state, { q: "R6900G3", stock: "zero" }).includes("DEMO-MGMT-A"));
  assert.deepEqual(ids(state, { modelId: g3, stock: "unknown" }), ["DEMO-MGMT-A"]);
  assert.deepEqual(ids(state, { q: "网卡", modelId: g3, stock: "good" }), []);
  assert.deepEqual(ids(state, { q: "网卡", modelId: g3, stock: "bad" }), ["DEMO-NIC10-A"]);
});

test("同品牌的规范名称与别名均防重；新机型从空目录开始", () => {
  const state = seedCatalog();
  assert.throws(() => createModel(state, { brand: "H3C", name: " r6900 g3 ", aliases: [] }), /同名/);
  assert.throws(() => createModel(state, { brand: "华三", name: "新的名称", aliases: ["6900G3"] }), /同名/);
  const next = createModel(state, { brand: "演示厂商", name: " T1 ", aliases: [" T1 ", "T-One", "t-one"] });
  assert.deepEqual(next.state.models.at(-1)?.aliases, ["T-One"]);
  assert.deepEqual(ids(next.state, { modelId: next.modelId }), []);
  assert.equal(state.models.length, 3);
});

test("TSV 识别 BOM、表头和列顺序，保留 Excel 引号、换行及原行号", () => {
  const rows = previewImport(seedCatalog(), g3, '\uFEFF部位\t备件 PN\t适用配置\t核对依据与版本\r\n控制槽\tDEMO-SAS-12G\t双卡\t"演示\n第 ""2"" 页"\r\n\tDEMO-UNLISTED\t\t');
  assert.deepEqual(rows.map((r) => [r.line, r.status, r.position, r.condition, r.source]), [
    [2, "match", "控制槽", "双卡", '演示\n第 "2" 页'], [4, "unknown", "", "", ""],
  ]);
  assert.equal(previewImport(seedCatalog(), g3, '"DEMO-UNCLOSED')[0].status, "invalid");
  assert.equal(previewImport(seedCatalog(), g3, '\t有部位缺少料号')[0].status, "invalid");
});

test("输入 PN 的标准整值优先于别名，不通过描述或前缀自动确认", () => {
  const state = seedCatalog();
  state.parts[0].aliases.push("DEMO-CABLE-01");
  const rows = previewImport(state, g3, "DEMO-CABLE-01\nDEMO-CABLE\n电源1600W\nDEMOQ");
  assert.deepEqual(rows.map((r) => r.status), ["match", "unknown", "unknown", "unknown"]);
  assert.equal(rows[0].partId, "DEMO-CABLE-01");
});

test("已带人工核对结果的宽表逐行保留原判，只有确认纳入可入池", () => {
  const state = seedCatalog();
  const head = "备件 PN\t商城描述（首行）\t好件在手\t核对结果\t适用配置或位置\t核对依据与版本";
  const tsv = [
    head, "DEMO-SAS-12G\t外置卡\t999\t排除\t后置槽\t演示手册",
    "DEMO-CABLE-01\t信号线\t123\t待核对", "DEMO-DUAL\t模糊简称", "DEMO-UNKNOWN\t新料号\t0\t复核中",
    "DEMO-SAS-12G\t外置卡\t999\t确认纳入\t后置槽\t演示手册",
  ].join("\n");
  const choices = { 2: { partId: "DEMO-SAS-12G" }, 4: { partId: "DEMO-FAN-B" } };
  const rows = previewImport(state, g3, tsv, choices);
  assert.deepEqual(rows.map((r) => [r.reviewDecision, r.status]), [
    ["排除", "ignored"], ["待核对", "ignored"], ["", "ignored"], ["复核中", "ignored"], ["确认纳入", "match"],
  ]);
  const applied = applyImport(state, g3, tsv, choices);
  assert.equal(applied.pending, 0);
  assert.deepEqual([applied.added, applied.skipped], [1, 4]);
  assert.deepEqual(applied.state.members.at(-1), { modelId: g3, partId: "DEMO-SAS-12G", rawPns: ["DEMO-SAS-12G"], position: "", condition: "后置槽", source: "演示手册" });
  assert.equal(applied.state.parts, state.parts);
  assert.equal(previewImport(state, g3, "DEMO-CABLE-01")[0].reviewDecision, undefined);
});

test("确认与重复提交只增加归属或待核，不修改图库、库存或原有对象", () => {
  const state = seedCatalog(), before = structuredClone(state);
  const input = "PN\t部位\t适用配置\t来源\nDEMO-SAS-12G\t扩展槽\t外接柜\t演示手册\nDEMO-DUAL\nDEMO-NEW-01\nDEMO-SAS-12G\nDEMO-P1600-A";
  const preview = previewImport(state, g3, input);
  assert.deepEqual(preview.map((r) => r.status), ["match", "ambiguous", "unknown", "duplicate", "duplicate"]);
  const applied = applyImport(state, g3, input);
  assert.deepEqual([applied.added, applied.pending, applied.skipped], [1, 2, 2]);
  assert.equal(applied.state.parts, state.parts);
  assert.deepEqual(state, before);
  assert.deepEqual(applied.state.members.at(-1), { modelId: g3, partId: "DEMO-SAS-12G", rawPns: ["DEMO-SAS-12G"], position: "扩展槽", condition: "外接柜", source: "演示手册" });
  const replay = applyImport(applied.state, g3, input);
  assert.deepEqual([replay.added, replay.pending, replay.skipped], [0, 0, 5]);
  assert.equal(replay.state, applied.state);
});

test("歧义行的明确选择按档案 ID 去重，不丢弃同一别名承载的第二种配件", () => {
  const state = seedCatalog();
  const text = "DEMO-DUAL\nDEMO-DUAL\nDEMO-DUAL\nDEMO-DUAL\nDEMO-SAS-12G\nDEMO-SAS-12G";
  const choices = { 1: { partId: "DEMO-FAN-B" }, 2: { partId: "DEMO-FAN-C" }, 3: { partId: "DEMO-FAN-B" }, 4: { partId: power }, 5: { ignore: true } };
  const preview = previewImport(state, g3, text, choices);
  assert.deepEqual(preview.map((r) => r.status), ["match", "match", "duplicate", "invalid", "ignored", "match"]);
  const applied = applyImport(state, g3, text, choices);
  assert.equal(applied.added, 3);
  assert.equal(applied.pending, 0);
});

test("未决原号及依据保留；确认到已有归属仍可追溯，其他机型的关系和库存不动", () => {
  const state = seedCatalog();
  const pendingId = state.pending[0].id;
  assert.throws(() => resolvePending(state, pendingId, power, " "), /依据/);
  const resolved = resolvePending(state, pendingId, power, "演示核对凭证");
  assert.equal(resolved.members.length, state.members.length);
  assert.equal(resolved.pending.length, 0);
  const current = resolved.members.find((m) => m.modelId === g3 && m.partId === power)!;
  assert.match(current.source, /DEMO-FIELD-07/);
  assert.match(current.source, /演示核对凭证/);
  assert.match(current.source, /演示现场抄录/);
  assert.equal(current.position, "后置电源仓");
  const after = removeMember(resolved, g3, power);
  assert.equal(after.parts, state.parts);
  assert.deepEqual(searchCatalog(after, { ...all, q: power })[0].members.map((m) => m.modelId), [g5]);
});

test("歧义待核只可选择原候选，陌生档案和其他档案均拒绝", () => {
  const next = applyImport(seedCatalog(), g3, "DEMO-DUAL").state;
  const item = next.pending.find((p) => p.rawPn === "DEMO-DUAL")!;
  assert.throws(() => resolvePending(next, item.id, power, "演示依据"), /有效档案/);
  const confirmed = resolvePending(next, item.id, "DEMO-FAN-C", "演示标签核实");
  assert.ok(confirmed.members.some((m) => m.modelId === g3 && m.partId === "DEMO-FAN-C"));
});

test("直接以唯一别名入池保留录入原文；已核定的陌生原号仅在相应机型内防重与反查", () => {
  const initial = seedCatalog();
  const { state, modelId } = createModel(initial, { brand: "演示", name: "原号核对机型", aliases: [] });
  const incoming = "psu-lab-16\t后置电源仓\t双电源\t手册第 3 页";
  const added = applyImport(state, modelId, incoming).state;
  assert.deepEqual(added.members.at(-1)?.rawPns, ["psu-lab-16"]);
  assert.equal(added.members.at(-1)?.source, "手册第 3 页");
  const waiting = applyImport(added, modelId, "FIELD-ORIGINAL").state;
  const item = waiting.pending.find((p) => p.rawPn === "FIELD-ORIGINAL")!;
  const resolved = resolvePending(waiting, item.id, power, "实体标签");
  assert.deepEqual(resolved.members.at(-1)?.rawPns, ["psu-lab-16", "FIELD-ORIGINAL"]);
  const replay = applyImport(resolved, modelId, "field-original\nPSU-LAB-16");
  assert.equal(replay.state, resolved);
  assert.deepEqual([replay.added, replay.pending, replay.skipped], [0, 0, 2]);
  assert.equal(previewImport(resolved, g5, "field-original")[0].status, "unknown");
  const reverse = searchCatalog(resolved, { ...all, q: "FIELD-ORIGINAL" });
  assert.deepEqual(reverse.map((h) => h.part.id), [power]);
  assert.deepEqual(reverse[0].members.map((m) => m.modelId), [modelId]);
  // 删除此机型的关联也会解除此处的原号记忆，不给其他机型添加别名。
  assert.deepEqual(ids(removeMember(resolved, modelId, power), { q: "FIELD-ORIGINAL" }), []);
});

test("已核定的歧义原号默认显示已存在，显式选择另一个合法档案仍可加入同机型", () => {
  const initial = applyImport(seedCatalog(), g3, "DEMO-DUAL").state;
  const row = initial.pending.find((p) => p.rawPn === "DEMO-DUAL")!;
  const confirmed = resolvePending(initial, row.id, "DEMO-FAN-B", "演示核对");
  assert.deepEqual(confirmed.members.at(-1)?.rawPns, ["DEMO-DUAL"]);
  const known = previewImport(confirmed, g3, "DEMO-DUAL")[0];
  assert.equal(known.status, "duplicate");
  assert.equal(known.partId, "DEMO-FAN-B");
  assert.deepEqual(known.candidateIds, ["DEMO-FAN-B", "DEMO-FAN-C"]);
  assert.equal(applyImport(confirmed, g3, "DEMO-DUAL").state, confirmed);
  const second = applyImport(confirmed, g3, "DEMO-DUAL", { 1: { partId: "DEMO-FAN-C" } });
  assert.deepEqual([second.added, second.pending], [1, 0]);
  assert.deepEqual(second.state.members.at(-1)?.rawPns, ["DEMO-DUAL"]);
  assert.equal(previewImport(second.state, g3, "DEMO-DUAL")[0].status, "duplicate");
});

test("清单里原有待核行不会占用另一行明确标准 PN 的入池名额，顺序无关", () => {
  const created = createModel(seedCatalog(), { brand: "新品牌", name: "机型一", aliases: [] });
  const waiting = applyImport(created.state, created.modelId, "现场原号").state;
  const part = waiting.parts.find(item => item.id === power)!;
  part.aliases.push("现场原号");
  for (const lines of [["现场原号", part.pn], [part.pn, "现场原号"]]) {
    const text = lines.join("\n");
    const rows = previewImport(waiting, created.modelId, text);
    assert.equal(rows.find(row => row.rawPn === part.pn)?.status, "match");
    assert.equal(rows.find(row => row.rawPn === "现场原号")?.status, "pending");
    assert.equal(applyImport(waiting, created.modelId, text).added, 1);
  }
});
