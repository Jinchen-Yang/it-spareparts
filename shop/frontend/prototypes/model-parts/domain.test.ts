import assert from "node:assert/strict";
import { test } from "vitest";
import { applyImport, createModel, previewImport, removeMember, resolvePending, searchCatalog } from "./domain.ts";
import { seedCatalog } from "./sample.ts";
import type { Catalog, Part, SearchFilters } from "./types.ts";

const all: SearchFilters = { q: "", category: "", modelId: "" };
const g3 = "r6900-g3", g5 = "r6900-g5", power = "DEMO-P1600-A";
const ids = (state: Catalog, filters: Partial<SearchFilters>) => searchCatalog(state, { ...all, ...filters }).map((hit) => hit.part.id);

test("中文、品牌别名、紧邻型号与规格在同一关系上组合，可继续叠加品类条件", () => {
  const state = seedCatalog();
  for (const q of ["华三6900G3 电源1600W", "华三 R6900 G3 PSU 1600 W", "H3C UniServer R6900 G3 电源 １６００Ｗ"]) {
    const hits = searchCatalog(state, { ...all, q, category: "电源" });
    assert.deepEqual(hits.map((r) => r.part.id), [power]);
    assert.deepEqual(hits[0].members.map((m) => m.modelId), [g3]);
    assert.ok(hits[0].reasons.some((r) => r.includes("规格")));
    assert.ok(hits[0].reasons.some((r) => r.includes("机型")));
  }
  assert.deepEqual(ids(state, { q: "华三6900G3 电源1600W", category: "风扇" }), []);
  assert.deepEqual(ids(state, { q: "1400W" }), []);
});

test("明确的机型优先于备注中的机型字样，同一部件的两个归属不能拼成命中", () => {
  const state = seedCatalog();
  const other = state.members.find((m) => m.modelId === g5 && m.partId === power)!;
  other.evidence[0].source = "复核 G3 与 G5 共有的说明";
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

test("竖线并列整组查询，每组内部求交；品类约束所有组，结果按 PN 和归属去重", () => {
  const state = seedCatalog();
  const pair = { q: "DEMO-P1600-A ｜ DEMO-FAN-A | DEMO-P1600-A" };
  assert.deepEqual(new Set(ids(state, pair)), new Set([power, "DEMO-FAN-A"]));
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

test("自定义组检索保留可见的其他文字、组合 emoji 和标点，查询仍按宽窄与大小写归一", () => {
  const state = seedCatalog();
  const member = state.members.find(m => m.modelId === g3 && m.partId === power)!;
  for (const [name, query] of [
    ["🧑🏽‍🔧", "🧑🏽‍🔧"], ["⚡备用", "⚡"], ["キット", "キット"], ["부품", "부품"],
    ["СЕРВИС", "сервис"], ["مُعَدّات", "مُعَدّات"], ["Café", "Cafe\u0301"],
    ["＋＋", "++"], ["【？！】", "?!"], ["[α]+(A&B)", "[Α]+(a&b)"],
  ]) {
    member.groupName = name;
    const hits = searchCatalog(state, { ...all, q: query });
    assert.deepEqual(hits.map(hit => hit.part.id), [power], name);
    assert.deepEqual(hits[0].members.map(m => m.modelId), [g3], name);
    assert.ok(hits[0].reasons.includes("自定义组 · " + name), name);
  }
  assert.deepEqual(ids(state, { q: "\u200d" }), []);
});

test("符号组名按字面匹配，保留多个查询条件之间的常用分隔符", () => {
  const state = seedCatalog();
  state.members.find(m => m.modelId === g3 && m.partId === power)!.groupName = "A&B";
  state.members.find(m => m.partId === "DEMO-FAN-A")!.groupName = "AB";
  state.members.find(m => m.partId === "DEMO-FAN-B")!.groupName = "+";
  assert.deepEqual(ids(state, { q: "A&B" }), [power]);
  assert.deepEqual(ids(state, { q: "+" }), ["DEMO-FAN-B"]);
  assert.deepEqual(ids(state, { q: "电源，1600W" }), [power]);
});

test("融合查询不丢组名中的特殊字符，词间求交、竖线求并，PN 和机型约束仍生效", () => {
  const state = seedCatalog();
  state.members.find(m => m.modelId === g3 && m.partId === power)!.groupName = "⚡急件";
  state.members.find(m => m.modelId === g5 && m.partId === power)!.groupName = "🧊急件";
  state.members.find(m => m.partId === "DEMO-FAN-A")!.groupName = "キット";
  assert.deepEqual(ids(state, { q: "⚡ 电源" }), [power]);
  assert.deepEqual(ids(state, { q: "⚡ 急件 高密配置" }), []);
  assert.deepEqual(ids(state, { q: "⚡急件", modelId: g5 }), []);
  assert.deepEqual(ids(state, { q: "R6900G5 ⚡急件" }), []);
  assert.deepEqual(ids(state, { q: "⚡急件 电源 ｜ キット 风扇" }), ["DEMO-FAN-A", power]);
  assert.deepEqual(ids(state, { q: "⚡急件 | キット", category: "风扇" }), ["DEMO-FAN-A"]);
  const found = searchCatalog(state, { ...all, q: power + " ⚡ | キット" });
  assert.deepEqual(found.map(hit => hit.part.id), [power, "DEMO-FAN-A"]);
  assert.deepEqual(found[0].members.map(m => m.modelId), [g3]);
  assert.ok(found[0].reasons.includes("标准 PN 精确匹配"));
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
  state.members.push(...extras.map((p) => ({ modelId: g5, partId: p.id, evidence: [] })));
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
  for (const identity of [mixed.pn, mixed.aliases[0]]) {
    const scoped = searchCatalog(state, { ...all, q: identity + " 高密配置" });
    assert.deepEqual(scoped.map(hit => hit.part.id), [mixed.id]);
    assert.deepEqual(scoped[0].members.map(member => member.modelId), [g5]);
    assert.deepEqual(ids(state, { q: identity + " DDR4" }), []);
  }
});

test("未接入任何库存的 PN 仍可按机型和类别查出", () => {
  const state = seedCatalog();
  assert.deepEqual(ids(state, { q: "网卡", modelId: g3 }), ["DEMO-NIC10-A"]);
  assert.ok(ids(state, { modelId: g3 }).includes("DEMO-MGMT-A"));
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
  assert.deepEqual(applied.state.members.at(-1), { modelId: g3, partId: "DEMO-SAS-12G", evidence: [{ rawPns: ["DEMO-SAS-12G"], position: "", condition: "后置槽", source: "演示手册", status: "confirmed" }] });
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
  assert.deepEqual(applied.state.members.at(-1), { modelId: g3, partId: "DEMO-SAS-12G", evidence: [{ rawPns: ["DEMO-SAS-12G"], position: "扩展槽", condition: "外接柜", source: "演示手册", status: "confirmed" }] });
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
  assert.equal(current.evidence[0].position, "后置电源仓");
  assert.deepEqual(current.evidence[1], {
    rawPns: ["DEMO-FIELD-07"], position: "前置盘笼", condition: "", source: "演示现场抄录 / 演示核对凭证", status: "confirmed",
  });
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
  assert.deepEqual(added.members.at(-1)?.evidence.flatMap(detail => detail.rawPns), ["psu-lab-16"]);
  assert.equal(added.members.at(-1)?.evidence[0].source, "手册第 3 页");
  const waiting = applyImport(added, modelId, "FIELD-ORIGINAL").state;
  const item = waiting.pending.find((p) => p.rawPn === "FIELD-ORIGINAL")!;
  const resolved = resolvePending(waiting, item.id, power, "实体标签");
  assert.deepEqual(resolved.members.at(-1)?.evidence.flatMap(detail => detail.rawPns), ["psu-lab-16", "FIELD-ORIGINAL"]);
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
  assert.deepEqual(confirmed.members.at(-1)?.evidence.flatMap(detail => detail.rawPns), ["DEMO-DUAL"]);
  const known = previewImport(confirmed, g3, "DEMO-DUAL")[0];
  assert.equal(known.status, "duplicate");
  assert.equal(known.partId, "DEMO-FAN-B");
  assert.deepEqual(known.candidateIds, ["DEMO-FAN-B", "DEMO-FAN-C"]);
  assert.equal(applyImport(confirmed, g3, "DEMO-DUAL").state, confirmed);
  const second = applyImport(confirmed, g3, "DEMO-DUAL", { 1: { partId: "DEMO-FAN-C" } });
  assert.deepEqual([second.added, second.pending], [1, 0]);
  assert.deepEqual(second.state.members.at(-1)?.evidence.flatMap(detail => detail.rawPns), ["DEMO-DUAL"]);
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

test("同一机型和料号的多条适用明细独立求交并按 PN 去重，待核笔记不参与适用查询", () => {
  const state = seedCatalog();
  const member = state.members.find(m => m.modelId === g3 && m.partId === power)!;
  member.evidence = [
    { rawPns: ["原号甲"], position: "前仓", condition: "低温", source: "手册甲", status: "confirmed" },
    { rawPns: ["原号乙"], position: "后仓", condition: "高温", source: "手册乙", status: "confirmed" },
    { rawPns: ["历史原号"], position: "旧仓", condition: "待辨配置", source: "旧表", status: "needs_review" },
  ];
  for (const q of ["前仓 高温", "原号乙 低温", "旧仓", "待辨配置", "旧表"]) {
    assert.deepEqual(ids(state, { modelId: g3, q }), []);
  }
  const found = searchCatalog(state, { ...all, modelId: g3, q: "前仓 低温 | 后仓 高温" });
  assert.equal(found.length, 1);
  assert.equal(found[0].members.length, 1);
  assert.equal(found[0].part.pn, power);
  assert.deepEqual(ids(state, { modelId: g3, q: "原号甲 手册甲" }), [power]);
  member.evidence = member.evidence.slice(-1);
  assert.deepEqual(ids(state, { modelId: g3, q: power }), [power]);
  assert.ok(ids(state, { q: "华三6900G3" }).includes(power));
});

test("组合查询识别带空格和中英文混排的完整现场原号，部位配置只取同一条依据", () => {
  const state = seedCatalog();
  const member = state.members.find(m => m.modelId === g3 && m.partId === power)!;
  const raws = ["FIELD 17", "现场A-17"];
  member.evidence = [
    { rawPns: raws, position: "前仓", condition: "低温", source: "手册甲", status: "confirmed" },
    { rawPns: ["其他件"], position: "后仓", condition: "高温", source: "FIELD 17、现场A-17 曾误记在此", status: "confirmed" },
  ];
  for (const raw of raws) {
    for (const q of [raw + " 低温", "R6900G3 低温 " + raw]) {
      const hits = searchCatalog(state, { ...all, q });
      assert.deepEqual(hits.map(hit => hit.part.id), [power]);
      assert.deepEqual(hits[0].members[0].evidence, [member.evidence[0]]);
      assert.ok(hits[0].reasons.includes("机型清单原号 · " + raw));
    }
    assert.deepEqual(ids(state, { q: raw + " 高温" }), []);
    assert.deepEqual(ids(state, { q: "后仓 " + raw }), []);
  }
  const archived = state.parts.find(p => p.id === "DEMO-FAN-A")!;
  archived.aliases.push(raws[0]);
  assert.deepEqual(ids(state, { q: "FIELD 17 标准散热配置" }), [archived.id]);
  assert.deepEqual(ids(state, { q: "FIELD 17 高温" }), []);
});

test.each(["unknown", "ambiguous"] as const)("历史现场原号带资料可重新核对，按确认后的完整来源判重（%s）", reason => {
  const state = seedCatalog(), raw = "现场A-17";
  const member = state.members.find(m => m.modelId === g3 && m.partId === power)!;
  member.evidence = [{ rawPns: [raw], position: "前仓", condition: "低温", source: "交接表", status: "needs_review" }];
  if (reason === "ambiguous") {
    state.parts.find(p => p.id === power)!.aliases.push(raw);
    state.parts.find(p => p.id === "DEMO-FAN-A")!.aliases.push(raw);
  }
  assert.equal(previewImport(state, g3, raw)[0].status, "duplicate");
  const input = [raw, "前仓", "低温", "交接表"].join("\t");
  const [row] = previewImport(state, g3, input);
  assert.equal(row.status, reason);
  assert.equal(row.partId, undefined);
  const imported = applyImport(state, g3, input);
  assert.deepEqual([imported.added, imported.evidenceAdded, imported.pending], [0, 0, 1]);
  const waiting = imported.state.pending.find(p => p.rawPn === raw)!;
  const resolved = resolvePending(imported.state, waiting.id, power, "实物核对", row.candidateIds);
  const updated = resolved.members.find(m => m.modelId === g3 && m.partId === power)!;
  assert.deepEqual(updated.evidence.map(d => [d.status, d.source]), [
    ["needs_review", "交接表"], ["confirmed", "交接表 / 实物核对"],
  ]);
  const exact = [raw.toLowerCase(), "前仓", "低温", "交接表 / 实物核对"].join("\t");
  assert.equal(previewImport(resolved, g3, exact)[0].status, "duplicate");
  assert.equal(previewImport(resolved, g3, raw)[0].status, "duplicate");
  for (const text of [input, exact.replace("前仓", "后仓"), exact.replace("低温", "高温")]) {
    assert.equal(previewImport(resolved, g3, text)[0].status, reason);
  }
});

test("同批歧义号可同时保留未选的新资料和另一行的明确选档", () => {
  const state = seedCatalog(), raw = "DEMO-DUAL";
  const chosen = raw + "\t前仓\t低温\t手册甲", unselected = raw + "\t后仓\t高温\t手册乙";
  for (const lines of [[chosen, unselected], [unselected, chosen]]) {
    const text = lines.join("\n");
    const choice = { [lines.indexOf(chosen) + 1]: { partId: "DEMO-FAN-B" } };
    const rows = previewImport(state, g3, text, choice);
    assert.equal(rows.find(row => row.position === "前仓")?.status, "match");
    assert.equal(rows.find(row => row.position === "后仓")?.status, "ambiguous");
    const result = applyImport(state, g3, text, choice);
    assert.deepEqual([result.added, result.pending, result.skipped], [1, 1, 0]);
  }
  const repeat = previewImport(state, g3, [chosen, chosen, raw].join("\n"), { 1: { partId: "DEMO-FAN-B" } });
  assert.deepEqual(repeat.map(r => r.status), ["match", "duplicate", "duplicate"]);
});

test("同批首次入池、不同适用明细追加、整条重复和仅重复 PN 分别计数，重复提交不改数据", () => {
  const state = seedCatalog();
  const text = ["DEMO-SAS-12G\t前仓\t低温\t手册甲", "DEMO-SAS-12G\t后仓\t高温\t手册乙",
    "demo-sas-12g\t后仓\t高温\t手册乙", "DEMO-SAS-12G",
    power + "\t扩展仓\t双路\t核对记录"].join("\n");
  assert.deepEqual(previewImport(state, g3, text).map(r => r.status), ["match", "evidence", "duplicate", "duplicate", "evidence"]);
  const result = applyImport(state, g3, text);
  assert.deepEqual([result.added, result.evidenceAdded, result.skipped], [1, 2, 2]);
  assert.equal(result.state.members.length, state.members.length + 1);
  assert.equal(applyImport(result.state, g3, text).state, result.state);
  assert.deepEqual(ids(result.state, { modelId: g3, q: "前仓 高温" }), []);
});

test("待处理行在预览按 Unicode 字符校验，跳过行不携带原字段", async () => {
  const { commandBody } = await import("./operations");
  const long = "部".repeat(513);
  const valid = "𠮷".repeat(512);
  const text = "PN\t部位\t核对结果\nA\t" + long + "\t排除\nB\t" + long + "\t确认纳入\nDEMO-SAS-12G\t" + valid + "\t确认纳入";
  const rows = previewImport(seedCatalog(), g3, text);
  assert.deepEqual(rows.map(row => row.status), ["ignored", "invalid", "match"]);
  assert.match(rows[1].note, /部位.*512/);
  const body = commandBody({ action: "import", modelId: g3, choices: {}, rows, text });
  assert.deepEqual((body.rows as object[]).slice(0, 2), [{ line: 2, ignore: true }, { line: 3, ignore: true }]);
});
