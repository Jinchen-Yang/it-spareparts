// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import LivePage, { type PoolHost, type PoolView } from "./LivePage";
import { ExportPool } from "./PoolTools";
import type { Part } from "./types";

const psu: Part = { id: "15", pn: "P-1600", name: "1600W 电源", aliases: ["P-SOURCE"], category: "电源", specs: ["1600W"] };
function snapshot(edit = false): PoolView {
  return { catalog: {
    version: 2, revision: 8, models: [{ id: "m", name: "验收机型", brand: "样机", aliases: [] }],
    parts: [psu], members: [{ modelId: "m", partId: "15", evidence: [{ rawPns: ["P-1600"], position: "后置", condition: "", source: "厂商手册", status: "confirmed" }] }], pending: [],
  }, canMaintain: edit, maintenanceUrl: "https://itsp.example/model-parts?ticket=private" };
}
function hostFor(view: PoolView) {
  return {
    read: vi.fn<PoolHost["read"]>().mockResolvedValue(view),
    candidates: vi.fn<PoolHost["candidates"]>().mockImplementation(async input => ({
      parts: [], matches: Object.fromEntries((input.pns ?? []).map(pn => [pn.normalize("NFKC").trim().toLowerCase(), []])),
    })),
    command: vi.fn<PoolHost["command"]>().mockResolvedValue({ revision: 9 }),
  };
}
beforeEach(() => {
  window.history.replaceState(null, "", "/model-parts#model=m");
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value: function(this: HTMLDialogElement) { this.open = true; } },
    close: { configurable: true, value: function(this: HTMLDialogElement) { this.open = false; } },
  });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("旧主库忽略 v2 参数时显示可重试的版本提示，刷新后可读取新版清单", async () => {
  const current = snapshot(true);
  const legacy = { ...current, catalog: { ...current.catalog, version: 1,
    members: [{ modelId: "m", partId: "15", rawPns: ["P-1600"], position: "后置", condition: "", source: "旧表" }],
  } };
  const host = hostFor(current);
  host.read.mockResolvedValueOnce(legacy as unknown as PoolView);
  render(<LivePage host={host} />);
  expect((await screen.findByRole("alert")).textContent).toMatch(/版本.*刷新/);
  expect(screen.queryByRole("button", { name: "添加备件" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "刷新清单" }));
  expect(await screen.findByRole("button", { name: "查看 P-1600 详情" })).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("只读入口按主数据查件、忽略旧库存筛选，仅传查询上下文", async () => {
  const view = snapshot();
  window.history.replaceState(null, "", "/model-parts#model=m&stock=good");
  const storage = vi.spyOn(Storage.prototype, "getItem");
  render(<LivePage host={hostFor(view)} />);
  await screen.findByRole("table", { name: "备件查询结果" });
  expect(storage).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "添加备件" })).toBeNull();
  expect(screen.queryByText("查询示例")).toBeNull();
  fireEvent.change(screen.getByRole("textbox", { name: "融合查询" }), { target: { value: "P-1600" } });
  const url = new URL((screen.getByRole("link", { name: "在 itsp 维护" }) as HTMLAnchorElement).href);
  expect(url.origin).toBe("https://itsp.example");
  expect(url.search).toBe("");
  expect(Object.fromEntries(new URLSearchParams(url.hash.slice(1)))).toEqual({ model: "m", q: "P-1600" });
  expect(screen.queryByRole("combobox", { name: "库存条件" })).toBeNull();
  expect(screen.queryByRole("columnheader", { name: "好件" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "查看 P-1600 详情" }));
  expect(within(screen.getByRole("dialog")).queryByRole("button", { name: "移出此机型" })).toBeNull();
  expect(screen.queryByText("坏件在手")).toBeNull();
});

it("来源明确的批次先精确取主库候选，排除项跳过，提交结果取服务端回执", async () => {
  const host = hostFor(snapshot(true));
  const added = { ...psu, id: "58", pn: "BOARD-58", aliases: ["BOARD-B"] };
  // 主库已纠正旧原号的归属，本次精确判定可以与返回档案自带的别名不同。
  host.candidates.mockResolvedValue({ parts: [{ ...added, aliases: ["FIELD-X"] }], matches: { "board-b": ["58"], "field-x": [] } });
  host.command.mockResolvedValue({ revision: 9, added: 1, skipped: 1, pending: 1 });
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "添加备件" }));
  const d = within(screen.getByRole("dialog"));
  const sheet = "备件 PN\t核对结果\t核对依据与版本\nBOARD-B\t确认纳入\t手册甲\nSKIP-PN\t排除\t手册乙\nFIELD-X\t确认纳入\t现场抄录";
  fireEvent.change(d.getByLabelText("PN 清单"), { target: { value: sheet } });
  expect(d.queryByText("填入示例")).toBeNull();
  fireEvent.click(d.getByRole("button", { name: "预览清单" }));
  await d.findByText("导入预览");
  expect(host.candidates).toHaveBeenCalledTimes(1);
  expect(host.candidates.mock.calls[0][0]).toEqual({ pns: ["BOARD-B", "FIELD-X"] });
  expect(host.command).not.toHaveBeenCalled();
  fireEvent.click(d.getByRole("button", { name: "确认保存清单" }));
  await screen.findByText("已加入 1 条，保存待核 1 条，跳过 1 条。");
  const body = host.command.mock.calls[0][0];
  expect(body).toMatchObject({ action: "import", modelId: "m", expectedRevision: 8 });
  expect(body.requestId).toMatch(/^[a-f0-9-]{36}$/);
  expect(body.rows).toMatchObject([
    { line: 2, rawPn: "BOARD-B", source: "手册甲", partId: "58", candidateIds: ["58"] },
    { line: 3, ignore: true },
    { line: 4, rawPn: "FIELD-X", source: "现场抄录", candidateIds: [] },
  ]);
  expect((body.rows as object[])[1]).toEqual({ line: 3, ignore: true });
  await waitFor(() => expect(host.read).toHaveBeenCalledTimes(2));
});

it("相同写请求网络重试复用 UUID 和原始版本，服务端明确回执后才显示成功", async () => {
  const host = hostFor(snapshot(true));
  host.command.mockRejectedValueOnce(new Error("连接中断")).mockResolvedValue({ revision: 9, modelId: "m2" });
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "新建机型" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.change(d.getByLabelText("品牌"), { target: { value: "测试品牌" } });
  fireEvent.change(d.getByLabelText("正式型号"), { target: { value: "可重试机型" } });
  fireEvent.click(d.getByRole("button", { name: "创建机型" }));
  await d.findByText("连接中断");
  expect(screen.queryByText("已新建机型 可重试机型")).toBeNull();
  fireEvent.click(d.getByRole("button", { name: "创建机型" }));
  await screen.findByText("已新建机型 可重试机型");
  expect(host.command.mock.calls[0][0]).toEqual(host.command.mock.calls[1][0]);
});

it("后台刷新保留输入和预览版本，歧义候选故障不能变成未知或成功，失去读取权限清除旧目录", async () => {
  const first = snapshot(true);
  const host = hostFor(first);
  host.candidates.mockRejectedValueOnce(new Error("主库候选不可用"));
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "添加备件" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.change(d.getByLabelText("PN 清单"), { target: { value: "SOME-PN" } });
  fireEvent.click(d.getByRole("button", { name: "预览清单" }));
  await d.findByText("主库候选不可用");
  expect(d.queryByText("保存待核")).toBeNull();
  fireEvent.click(d.getByRole("button", { name: "预览清单" }));
  await d.findByText("导入预览");
  const newer = { ...first, catalog: { ...first.catalog, revision: 9 } };
  host.read.mockResolvedValueOnce(newer);
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(d.getByRole("button", { name: "重新预览" })).toBeTruthy();
  expect(d.queryByRole("button", { name: "保存待核" })).toBeNull();
  host.read.mockRejectedValueOnce(Object.assign(new Error("无访问权限"), { status: 403 }));
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.queryByRole("table")).toBeNull();
  expect(screen.getByRole("alert").textContent).toContain("无访问权限");
  expect(host.command).not.toHaveBeenCalled();
});

it("核对待核原号时可检索清单外的主库档案，逐条确认后重读归属", async () => {
  const view = snapshot(true);
  view.catalog.pending.push({ id: "wait-8", modelId: "m", rawPn: "FIELD-CARD", position: "扩展槽", condition: "", source: "现场单", reason: "unknown", candidateIds: [] });
  const part = { ...psu, id: "77", pn: "CARD-77", name: "备选网卡" };
  const host = hostFor(view);
  host.candidates.mockImplementation(async (input) => input.pns ? { parts: [], matches: { "field-card": [] } } : { parts: [part] });
  host.command.mockImplementation(async () => {
    host.read.mockResolvedValue({
      ...view, catalog: {
        ...view.catalog, revision: 9, parts: [...view.catalog.parts, part], pending: [],
        members: [...view.catalog.members, { modelId: "m", partId: "77", evidence: [{ rawPns: ["FIELD-CARD"], position: "扩展槽", condition: "", source: "现场签认", status: "confirmed" }] }],
      },
    });
    return { revision: 9 };
  });
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: /待核对 1/ }));
  fireEvent.click(screen.getByRole("button", { name: "核对归属" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.change(d.getByLabelText("筛选可选档案"), { target: { value: "CARD" } });
  await d.findByRole("option", { name: "CARD-77 · 备选网卡" });
  fireEvent.change(d.getByRole("combobox", { name: "归属 PN" }), { target: { value: "77" } });
  fireEvent.change(d.getByLabelText("核对依据"), { target: { value: "现场签认" } });
  fireEvent.click(d.getByRole("button", { name: "确认归属" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(host.command.mock.calls[0][0]).toMatchObject({ action: "resolve", pendingId: "wait-8", partId: "77", expectedRevision: 8, source: "现场签认", expectedCandidateIds: [] });
  expect(await screen.findByText("当前范围没有待核记录")).toBeTruthy();
  expect(screen.getByText("已确认 FIELD-CARD 的机型归属。")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /备件清单 2/ }));
  fireEvent.click(screen.getByRole("button", { name: "查看 CARD-77 详情" }));
  expect(within(screen.getByRole("dialog")).getByText("现场签认")).toBeTruthy();
});

it("原始歧义号以当前精确匹配为准，匹配已撤销时可按依据选择第三个档案", async () => {
  const view = snapshot(true);
  const current = { ...psu, id: "39", pn: "LATEST-PN", name: "新的归属候选" };
  view.catalog.pending.push({ id: "old", modelId: "m", rawPn: "PAST-ALIAS", source: "原表", reason: "ambiguous", candidateIds: ["15"], position: "", condition: "" });
  const host = hostFor(view);
  const verified = { ...psu, id: "42", pn: "VERIFIED-42", name: "已核实的第三个档案" };
  host.candidates.mockResolvedValueOnce({ parts: [current], matches: { "past-alias": ["39"] } })
    .mockResolvedValueOnce({ parts: [], matches: { "past-alias": [] } }).mockResolvedValue({ parts: [verified] });
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: /待核对 1/ }));
  fireEvent.click(screen.getByRole("button", { name: "核对归属" }));
  let d = within(screen.getByRole("dialog"));
  expect(await d.findByRole("option", { name: "LATEST-PN · 新的归属候选" })).toBeTruthy();
  expect(d.queryByRole("option", { name: "P-1600 · 1600W 电源" })).toBeNull();
  fireEvent.click(d.getByRole("button", { name: "保留待核" }));
  fireEvent.click(screen.getByRole("button", { name: "核对归属" }));
  d = within(screen.getByRole("dialog"));
  fireEvent.change(d.getByLabelText("筛选可选档案"), { target: { value: "VERIFIED-42" } });
  const option = await d.findByRole("option", { name: "VERIFIED-42 · 已核实的第三个档案" });
  expect(option).toBeTruthy();
  expect(d.queryByRole("option", { name: "P-1600 · 1600W 电源" })).toBeNull();
  expect(d.queryByRole("option", { name: "LATEST-PN · 新的归属候选" })).toBeNull();
  fireEvent.change(d.getByLabelText("归属 PN"), { target: { value: "42" } });
  fireEvent.change(d.getByLabelText("核对依据"), { target: { value: "已按维护手册核验" } });
  fireEvent.click(d.getByRole("button", { name: "确认归属" }));
  await waitFor(() => expect(host.command).toHaveBeenCalledTimes(1));
  expect(host.command.mock.calls[0][0]).toMatchObject({ action: "resolve", partId: "42" });
});

it("待核的搜索条件可在两个宿主之间往返并从地址恢复", async () => {
  window.history.replaceState(null, "", "/model-parts#model=m&view=pending&pendingQ=old");
  render(<LivePage host={hostFor(snapshot())} />);
  const q = await screen.findByRole("textbox", { name: "搜索待核对原号" });
  expect((q as HTMLInputElement).value).toBe("old");
  fireEvent.change(q, { target: { value: "P-8 后部" } });
  const link = new URL((screen.getByRole("link", { name: "在 itsp 维护" }) as HTMLAnchorElement).href);
  expect(new URLSearchParams(link.hash.slice(1)).get("pendingQ")).toBe("P-8 后部");
  expect(window.location.hash).toBe(link.hash);
});

it("在线移出携带打开确认时的归属版本，主库合并后同一 revision 也要重新选择", async () => {
  const first = snapshot(true);
  const before = "a".repeat(64), after = "b".repeat(64);
  first.catalog.members[0].membershipVersion = before;
  const host = hostFor(first);
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "查看 P-1600 详情" }));
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.click(dialog.getByRole("button", { name: "移出此机型" }));
  const updated = { ...first, catalog: { ...first.catalog, members: [{ ...first.catalog.members[0], membershipVersion: after }] } };
  host.read.mockResolvedValue(updated);
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect((dialog.getByRole("button", { name: "确认移出" }) as HTMLButtonElement).disabled).toBe(true);
  expect(host.command).not.toHaveBeenCalled();
  fireEvent.click(dialog.getByRole("button", { name: "取消" }));
  fireEvent.click(dialog.getByRole("button", { name: "移出此机型" }));
  fireEvent.click(dialog.getByRole("button", { name: "确认移出" }));
  await waitFor(() => expect(host.command).toHaveBeenCalledTimes(1));
  expect(host.command.mock.calls[0][0]).toMatchObject({ action: "remove", modelId: "m", partId: "15", expectedMembershipVersion: after, expectedRevision: 8 });
});

it("在线归属缺少服务端版本时禁用移出", async () => {
  const host = hostFor(snapshot(true));
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "查看 P-1600 详情" }));
  const d = within(screen.getByRole("dialog"));
  const remove = d.getByRole("button", { name: "移出此机型" }) as HTMLButtonElement;
  expect(remove.disabled).toBe(true);
  expect(d.queryByRole("button", { name: "确认移出" })).toBeNull();
  expect(host.command).not.toHaveBeenCalled();
});

it("主库未对输入 PN 给出现行匹配时终止预览", async () => {
  const host = hostFor(snapshot(true));
  host.candidates.mockResolvedValue({ parts: [psu], matches: {} });
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "添加备件" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.change(d.getByLabelText("PN 清单"), { target: { value: "__proto__" } });
  fireEvent.click(d.getByRole("button", { name: "预览清单" }));
  expect((await d.findByRole("alert")).textContent).toContain("匹配");
  expect(d.queryByText("导入预览")).toBeNull();
  expect(host.command).not.toHaveBeenCalled();
});

it("目录版本未变的候选冲突重新读取精确候选，保留搜索和依据，要求重新选择", async () => {
  const view = snapshot(true);
  view.catalog.pending.push({ id: "changing", modelId: "m", rawPn: "FIELD-CARD", position: "", condition: "", source: "原表", reason: "unknown", candidateIds: [] });
  const next = { ...psu, id: "42", pn: "P-4200" };
  const host = hostFor(view);
  let changed = false;
  host.candidates.mockImplementation(async input => input.pns
    ? changed ? { parts: [psu, next], matches: { "field-card": ["15", "42"] } } : { parts: [], matches: { "field-card": [] } }
    : { parts: [psu] });
  host.command.mockImplementationOnce(async () => {
    changed = true;
    throw Object.assign(new Error("候选已变化，请重新核对"), { status: 409 });
  });
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: /待核对 1/ }));
  fireEvent.click(screen.getByRole("button", { name: "核对归属" }));
  const d = within(screen.getByRole("dialog"));
  const query = d.getByLabelText("筛选可选档案") as HTMLInputElement;
  const source = d.getByLabelText("核对依据") as HTMLInputElement;
  const select = d.getByRole("combobox") as HTMLSelectElement;
  fireEvent.change(query, { target: { value: "P-" } });
  await d.findByRole("option", { name: /P-1600/ });
  fireEvent.change(select, { target: { value: "15" } });
  fireEvent.change(source, { target: { value: "核验后仓" } });
  fireEvent.click(d.getByRole("button", { name: "确认归属" }));
  await d.findByRole("option", { name: /P-4200/ });
  expect(host.command.mock.calls[0][0].expectedCandidateIds).toEqual([]);
  expect(select.value).toBe("");
  expect(query.value).toBe("P-");
  expect(source.value).toBe("核验后仓");
  expect((d.getByRole("button", { name: "确认归属" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(query, { target: { value: "4200" } });
  fireEvent.change(select, { target: { value: "42" } });
  fireEvent.click(d.getByRole("button", { name: "确认归属" }));
  await waitFor(() => expect(host.command).toHaveBeenCalledTimes(2));
  expect(host.command.mock.calls[1][0].expectedCandidateIds).toEqual(["15", "42"]);
});

it("原型读取旧浏览器资料保留待核原文，不用拼接备注作适用判断", async () => {
  const { default: App } = await import("./App");
  const legacy = { ...snapshot().catalog, version: 1, members: [{ modelId: "m", partId: "15", rawPns: ["一", "二"],
    position: "前仓 / 后仓", condition: "低温 / 高温", source: "厂商旧表" }] };
  const storageKey = "shop:prototype:model-parts:v1";
  localStorage.setItem(storageKey, JSON.stringify(legacy));
  try {
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "查看 P-1600 详情" }));
    const d = within(screen.getByRole("dialog"));
    expect(d.getByText("历史资料待核")).toBeTruthy();
    expect(d.getByText("前仓 / 后仓")).toBeTruthy();
    expect(d.getByText("厂商旧表")).toBeTruthy();
    fireEvent.click(d.getByRole("button", { name: "关闭弹窗" }));
    fireEvent.change(screen.getByRole("textbox", { name: "融合查询" }), { target: { value: "前仓 高温" } });
    expect(screen.getByText("没有符合条件的备件")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "添加备件" }));
    const editor = within(screen.getByRole("dialog"));
    fireEvent.change(editor.getByLabelText("PN 清单"), { target: { value: "P-1600\t前仓\t低温\t复核手册" } });
    fireEvent.click(editor.getByRole("button", { name: "预览清单" }));
    fireEvent.click(await editor.findByRole("button", { name: "确认追加明细" }));
    await screen.findByText("已加入 0 条，追加 1 条适用明细，保存待核 0 条，跳过 0 条。");
    const persisted = JSON.parse(localStorage.getItem(storageKey)!);
    expect(persisted.version).toBe(2);
    expect(persisted.members[0].evidence.map((detail: { status: string }) => detail.status)).toEqual(["needs_review", "confirmed"]);
    cleanup();
    render(<App />);
    fireEvent.change(screen.getByRole("textbox", { name: "融合查询" }), { target: { value: "前仓 低温" } });
    expect(screen.getByRole("button", { name: "查看 P-1600 详情" })).toBeTruthy();
  } finally { localStorage.removeItem(storageKey); }
});

it("导入回执丢失后，刷新读到已完成的导入仍可用原请求取回回执", async () => {
  const view = snapshot(true);
  const host = hostFor(view);
  const part = { ...psu, id: "80", pn: "BOARD-80" };
  host.candidates.mockResolvedValue({ parts: [part], matches: { "board-80": ["80"] } });
  host.command.mockRejectedValueOnce(new Error("连接中断")).mockResolvedValue({ revision: 9, added: 1, pending: 0, skipped: 0 });
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "添加备件" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.change(d.getByLabelText("PN 清单"), { target: { value: "BOARD-80" } });
  fireEvent.click(d.getByRole("button", { name: "预览清单" }));
  fireEvent.click(await d.findByRole("button", { name: "确认加入" }));
  await d.findByText("连接中断");
  host.read.mockResolvedValue({ ...view, catalog: { ...view.catalog, revision: 9, parts: [...view.catalog.parts, part], members: [
    ...view.catalog.members, { modelId: "m", partId: "80", evidence: [{ rawPns: ["BOARD-80"], position: "", condition: "", source: "", status: "confirmed" }] },
  ] } });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  fireEvent.click(d.getByRole("button", { name: "重试上次提交" }));
  await screen.findByText("已加入 1 条，保存待核 0 条，跳过 0 条。");
  expect(host.command.mock.calls[1][0]).toEqual(host.command.mock.calls[0][0]);
});

it("维护入口预览同 PN 的新增明细，跳过超长行后发送精确回执，详情逐条展示适用配置", async () => {
  const view = snapshot(true);
  const host = hostFor(view);
  host.candidates.mockImplementation(async input => input.pns
    ? { parts: [psu], matches: { "p-1600": ["15"] } } : { parts: [psu] });
  host.command.mockImplementationOnce(async () => {
    host.read.mockResolvedValue({ ...view, catalog: { ...view.catalog, revision: 9,
      members: [{ ...view.catalog.members[0], evidence: [...view.catalog.members[0].evidence,
        { rawPns: ["P-1600"], position: "前仓", condition: "低温", source: "手册甲", status: "confirmed" }] }],
    } });
    return { revision: 9, added: 0, evidenceAdded: 1, pending: 0, skipped: 2 };
  });
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "添加备件" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.click(d.getByRole("button", { name: "搜索 PN 档案" }));
  fireEvent.change(d.getByLabelText("搜索备件档案"), { target: { value: "P-1600" } });
  fireEvent.click(await d.findByRole("button", { name: "补充适用明细 P-1600" }));
  expect((d.getByLabelText("PN 清单") as HTMLTextAreaElement).value).toBe("P-1600\t");
  const over = "长".repeat(513);
  fireEvent.change(d.getByLabelText("PN 清单"), { target: { value: [
    "PN\t部位\t适用配置\t来源\t核对结果", "P-1600\t前仓\t低温\t手册甲\t确认纳入",
    "NOT-SENT\t" + over + "\t\t\t排除", "INVALID\t" + over + "\t\t\t确认纳入",
  ].join("\n") } });
  fireEvent.click(d.getByRole("button", { name: "预览清单" }));
  expect(await d.findByText(/部位最多 512 个字符/)).toBeTruthy();
  expect(host.candidates.mock.calls.map(([input]) => input)).toEqual([{ q: "P-1600" }, { pns: ["P-1600"] }]);
  fireEvent.click(d.getByRole("button", { name: "确认追加明细" }));
  expect(await screen.findByText("已加入 0 条，追加 1 条适用明细，保存待核 0 条，跳过 2 条。")).toBeTruthy();
  expect((host.command.mock.calls[0][0].rows as object[]).slice(1)).toEqual([{ line: 3, ignore: true }, { line: 4, ignore: true }]);
  await waitFor(() => expect(host.read).toHaveBeenCalledTimes(2));
  fireEvent.click(screen.getByRole("button", { name: "查看 P-1600 详情" }));
  const dl = screen.getByText("前仓").closest("dl")!;
  expect(within(dl).getByText("低温")).toBeTruthy();
  expect(within(dl).getByText("手册甲")).toBeTruthy();
  expect(within(dl).queryByText("厂商手册")).toBeNull();
});

function v3View(edit = true) {
  const view = snapshot(edit);
  view.catalog.version = 3;
  view.catalog.models.push({ id: "n", name: "目标机型", brand: "样机", aliases: [] });
  Object.assign(view.catalog.members[0], { membershipVersion: "a".repeat(64), quantity: 4 });
  return view;
}

it("批量移动分预览和提交两步，并提交当前归属版本和目标池", async () => {
  const host = hostFor(v3View()); render(<LivePage host={host} />);
  fireEvent.click(await screen.findByLabelText("选择 P-1600"));
  fireEvent.click(screen.getByRole("button", { name: "批量移动" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.change(d.getByLabelText("目标池"), { target: { value: "n" } });
  fireEvent.click(d.getByRole("button", { name: "核对变更" }));
  expect(host.command).not.toHaveBeenCalled();
  fireEvent.click(d.getByRole("button", { name: "确认批量移动" }));
  await waitFor(() => expect(host.command).toHaveBeenCalledTimes(1));
  expect(host.command.mock.calls[0][0]).toMatchObject({ action: "transfer", modelId: "m", targetModelId: "n", mode: "move", expectedRevision: 8, items: [{ partId: "15", expectedMembershipVersion: "a".repeat(64) }] });
});

it("只读员工可看图库，同一 PN 的其他机型不混入当前组合", async () => {
  const view = v3View(false);
  view.catalog.members.push({ ...view.catalog.members[0], modelId: "n", quantity: 2 });
  const host = { ...hostFor(view), images: vi.fn().mockResolvedValue({ items: [{ partId: "15", thumbnailUrl: "/t", imageUrl: "/o" }] }), exportWorkbook: vi.fn() };
  render(<LivePage host={host} />);
  await screen.findByAltText("P-1600 缩略图");
  expect(host.images.mock.calls[0][0]).toEqual(["15"]);
  expect(screen.queryByRole("img", { name: "P-1600 原图" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "查看 P-1600 原图" }));
  expect(await screen.findByAltText("P-1600 原图")).toBeTruthy();
  fireEvent.click(screen.getByLabelText("关闭弹窗"));
  expect(screen.queryByRole("button", { name: "改池名" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "组合与估价" }));
  const d = within(screen.getByRole("dialog"));
  const select = d.getByLabelText("后置 可选 PN") as HTMLSelectElement;
  fireEvent.change(select, { target: { value: select.options[1].value } });
  expect((d.getByLabelText("后置 用量") as HTMLInputElement).value).toBe("4");
  expect(d.getByText("所选配置参考价：待核实")).toBeTruthy();
  fireEvent.change(d.getByLabelText("后置 参考单价（元）"), {target:{value:"25.05"}});
  expect(d.getByText("所选配置参考价 ¥100.20")).toBeTruthy();
  expect(host.command).not.toHaveBeenCalled();
});

it("切换机型或筛选会清空历史勾选，图库失败不影响目录", async () => {
  const host = { ...hostFor(v3View()), images: vi.fn().mockRejectedValue(new Error("图库忙")) };
  render(<LivePage host={host} />);
  await screen.findByRole("button", { name: "重新载图" });
  fireEvent.click(screen.getByLabelText("选择 P-1600"));
  expect(screen.getByText("已选 1 个 PN")).toBeTruthy();
  fireEvent.change(screen.getByRole("combobox", { name: "部件类别" }), { target: { value: "电源" } });
  expect(screen.queryByText("已选 1 个 PN")).toBeNull();
  expect(screen.getByRole("button", { name: "查看 P-1600 详情" })).toBeTruthy();
});

it("跨池比较标记位置差异，加入时携带明确的源池和目标池", async () => {
  const view = v3View();
  view.catalog.members.push({ ...view.catalog.members[0], modelId: "n", evidence: [{ ...view.catalog.members[0].evidence[0], position: "前置" }] });
  const host = hostFor(view); render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "对比池" }));
  const d = within(screen.getByRole("dialog")); expect(d.getByText(/位置或配置不同/)).toBeTruthy();
  fireEvent.change(d.getByLabelText("显示范围"), { target: { value: "diff" } });
  expect(d.getByText(/后置 ·/)).toBeTruthy();
  expect(d.getByText(/前置 ·/)).toBeTruthy();
  fireEvent.click(d.getByLabelText("选择差异 P-1600"));
  fireEvent.click(d.getByRole("button", { name: "将所选左池差异加入右池" }));
  const transfer = within(screen.getByRole("dialog"));
  expect((transfer.getByLabelText("目标池") as HTMLSelectElement).value).toBe("n");
  fireEvent.click(transfer.getByRole("button", { name: "核对变更" }));
  fireEvent.click(transfer.getByRole("button", { name: "确认批量加入其他池" }));
  await waitFor(() => expect(host.command.mock.calls[0][0]).toMatchObject({ action: "transfer", mode: "add", modelId: "m", targetModelId: "n" }));
});

it("编辑归属保留原号及依据，选中项同时保存位置配置和单机用量", async () => {
  const host = hostFor(v3View()); render(<LivePage host={host} />);
  fireEvent.click(await screen.findByLabelText("编辑 P-1600 归属"));
  const d = within(screen.getByRole("dialog"));
  fireEvent.change(d.getByLabelText("适用配置"), { target: { value: "双电源" } });
  fireEvent.change(d.getByLabelText("整机标准用量"), { target: { value: "2" } });
  fireEvent.click(d.getByRole("button", { name: "核对变更" }));
  fireEvent.click(d.getByRole("button", { name: "确认编辑归属" }));
  await waitFor(() => expect(host.command.mock.calls[0][0]).toMatchObject({ action: "annotate", modelId: "m", partId: "15", quantity: 2, evidence: [{ position: "后置", condition: "双电源", source: "厂商手册", rawPns: ["P-1600"], status: "confirmed" }] }));
});

it("删除前显示影响条数，回收站恢复操作使用打开确认时的目录版本", async () => {
  const host = { ...hostFor(v3View()), archives: vi.fn().mockResolvedValue({ items: [{ id: "trash", name: "旧池", brand: "样机" }] }) };
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByText("管理池"));
  fireEvent.click(screen.getByRole("button", { name: "删除池" }));
  const archive = within(screen.getByRole("dialog")); expect(archive.getByText(/含 1 个 PN 和 0 条待核记录/)).toBeTruthy();
  fireEvent.click(archive.getByRole("button", { name: "取消" }));
  expect(host.command).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "回收站" }));
  fireEvent.click(await screen.findByRole("button", { name: "恢复" }));
  fireEvent.click(screen.getByRole("button", { name: "确认恢复" }));
  await waitFor(() => expect(host.command.mock.calls[0][0]).toMatchObject({ action: "restore", expectedRevision: 8, modelId: "trash" }));
});

it("Excel 选档先解析并预览，确认前没有保存命令", async () => {
  const host = { ...hostFor(v3View()), readWorkbook: vi.fn().mockResolvedValue({ text: "PN\t部位\t适用配置\t来源\n12345\t槽位 A\t满配\t手册" }) };
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "添加备件" }));
  const d = within(screen.getByRole("dialog")); const file = new File(["sample"], "备件.xlsx");
  fireEvent.change(d.getByLabelText("从 Excel 读取清单"), { target: { files: [file] } });
  await waitFor(() => expect((d.getByLabelText("PN 清单") as HTMLTextAreaElement).value).toContain("12345"));
  expect(host.readWorkbook.mock.calls[0][0]).toEqual(file);
  fireEvent.click(d.getByRole("button", { name: "预览清单" }));
  await d.findByText("导入预览"); expect(host.command).not.toHaveBeenCalled();
});

it("导出选中 PN 仅传所选稳定编号及当前版本，等待文件就绪后触发下载", async () => {
  const view = v3View(false);
  const host = { ...hostFor(view), exportWorkbook: vi.fn().mockResolvedValue(new Blob(["example"])) };
  Object.defineProperty(URL, "createObjectURL", { configurable: true, value: vi.fn(() => "blob:test") });
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn() });
  const download = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByLabelText("选择 P-1600"));
  fireEvent.click(screen.getByRole("button", { name: "导出已选 1 项" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.click(d.getByLabelText("嵌入 PN 缩略图"));
  fireEvent.click(d.getByRole("button", { name: "下载 Excel" }));
  await waitFor(() => expect(download).toHaveBeenCalledTimes(1));
  expect(host.exportWorkbook.mock.calls[0][0]).toEqual({ modelIds: ["m"], partIds: ["15"], pendingIds: [], expectedRevision: 8, includeImages: true });
});

it("目录变化后阻止确认过期的跨池操作", async () => {
  const view = v3View(); const host = hostFor(view); render(<LivePage host={host} />);
  fireEvent.click(await screen.findByLabelText("选择 P-1600"));
  fireEvent.click(screen.getByRole("button", { name: "批量移出" }));
  const d = within(screen.getByRole("dialog")); fireEvent.click(d.getByRole("button", { name: "核对变更" }));
  host.read.mockResolvedValue({ ...view, catalog: { ...view.catalog, revision: 9 } });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await d.findByText("目录已更新，请关闭后重新选择。");
  expect((d.getByRole("button", { name: "确认批量移出" }) as HTMLButtonElement).disabled).toBe(true);
  expect(host.command).not.toHaveBeenCalled();
});

it("改池名先核对，核对阶段不写入", async () => {
  const host = hostFor(v3View()); render(<LivePage host={host} />);
  fireEvent.click(await screen.findByText("管理池"));
  fireEvent.click(screen.getByRole("button", { name: "改池名" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.change(d.getByLabelText("新池名称"), { target: { value: " 新池名 " } });
  fireEvent.click(d.getByRole("button", { name: "核对变更" }));
  expect(host.command).not.toHaveBeenCalled();
  fireEvent.click(d.getByRole("button", { name: "确认改池名" }));
  await waitFor(() => expect(host.command.mock.calls[0][0]).toMatchObject({ action: "rename", modelId: "m", name: "新池名", expectedRevision: 8 }));
});

it("合并前显示两池重复的 PN 数，提交来源池和目标池", async () => {
  const view = v3View();
  view.catalog.members.push({ ...view.catalog.members[0], modelId: "n" });
  const host = hostFor(view); render(<LivePage host={host} />);
  fireEvent.click(await screen.findByText("管理池"));
  fireEvent.click(screen.getByRole("button", { name: "合并池" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.change(d.getByLabelText("目标池"), { target: { value: "n" } });
  expect(d.getByText(/1 个 PN 在两池重复/)).toBeTruthy();
  fireEvent.click(d.getByRole("button", { name: "核对变更" }));
  fireEvent.click(d.getByRole("button", { name: "确认合并池" }));
  await waitFor(() => expect(host.command.mock.calls[0][0]).toMatchObject({ action: "merge", modelId: "m", targetModelId: "n", expectedRevision: 8 }));
});

it.each([
  { label: "复制池", action: "copy", retain: false },
  { label: "拆分池", action: "split", retain: false },
  { label: "拆分池", action: "split", retain: true },
])("$label 时仅发送已选 PN，保留原池选项为 $retain", async ({ label, action, retain }) => {
  const host = hostFor(v3View()); render(<LivePage host={host} />);
  fireEvent.click(await screen.findByLabelText("选择 P-1600"));
  fireEvent.click(screen.getByRole("button", { name: label }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.change(d.getByLabelText("新池名称"), { target: { value: "新机型" } });
  if (retain) fireEvent.click(d.getByLabelText("在原池保留所选备件"));
  fireEvent.click(d.getByRole("button", { name: "核对变更" }));
  fireEvent.click(d.getByRole("button", { name: "确认" + label }));
  await waitFor(() => expect(host.command.mock.calls[0][0]).toMatchObject({ action, modelId: "m", name: "新机型", expectedRevision: 8,
    items: [{ partId: "15", expectedMembershipVersion: "a".repeat(64) }], ...(action === "split" ? { keepSource: retain } : {}) }));
});

it.each([
  { query: "前置", parts: ["15"], keys: [{ modelId: "n", partId: "15" }] },
  { query: "无此配件", parts: [], keys: [] },
])("跨池导出筛选 $query 精确限定命中的机型归属", async ({ query, parts, keys }) => {
  const view = v3View(false);
  view.catalog.members.push({ ...view.catalog.members[0], modelId: "n", evidence: [{ ...view.catalog.members[0].evidence[0], position: "前置" }] });
  const host = { ...hostFor(view), exportWorkbook: vi.fn().mockRejectedValue(new Error("模拟回执")) };
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "全部机型" }));
  fireEvent.change(screen.getByRole("textbox", { name: "融合查询" }), { target: { value: query } });
  fireEvent.click(screen.getByRole("button", { name: "导出 Excel" }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "下载 Excel" }));
  await waitFor(() => expect(host.exportWorkbook).toHaveBeenCalledTimes(1));
  expect(host.exportWorkbook.mock.calls[0][0]).toEqual({ modelIds: ["m", "n"], partIds: parts, pendingIds: [], memberKeys: keys, expectedRevision: 8, includeImages: false });
});

it("从条件筛选进入编辑后保留同一归属的其他证据", async () => {
  const view = v3View();
  view.catalog.members[0].evidence.push({ ...view.catalog.members[0].evidence[0], position: "前置", condition: "额外配置" });
  const host = hostFor(view); render(<LivePage host={host} />);
  fireEvent.change(await screen.findByRole("textbox", { name: "融合查询" }), { target: { value: "后置" } });
  fireEvent.click(screen.getByLabelText("编辑 P-1600 归属"));
  const d = within(screen.getByRole("dialog"));
  const positions = d.getAllByLabelText("安装位置") as HTMLInputElement[];
  expect(positions.map(input => input.value)).toEqual(["后置", "前置"]);
  fireEvent.change(positions[0], { target: { value: "机箱后部" } });
  fireEvent.click(d.getByRole("button", { name: "核对变更" }));
  fireEvent.click(d.getByRole("button", { name: "确认编辑归属" }));
  await waitFor(() => expect(host.command.mock.calls[0][0]).toMatchObject({ action: "annotate", evidence: [{ position: "机箱后部" }, { position: "前置", condition: "额外配置" }] }));
});

function viewWithTwoPns() {
  const view = v3View();
  view.catalog.parts.push({ ...psu, id: "16", pn: "P-OTHER" });
  view.catalog.members.push({ ...view.catalog.members[0], partId: "16", membershipVersion: "e".repeat(64) });
  return view;
}

it.each(["version", "removed", "invalid"])("目录 revision 未变但 %s 时只取消受影响的勾选，再次出现也不自动恢复", async change => {
  const view = viewWithTwoPns(); const host = hostFor(view); render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "选全部筛选结果" }));
  expect(screen.getByText("已选 2 个 PN")).toBeTruthy();
  const members = change === "removed" ? view.catalog.members.slice(1) : view.catalog.members.map(member => member.partId === "15"
    ? { ...member, membershipVersion: change === "version" ? "b".repeat(64) : undefined } : member);
  host.read.mockResolvedValue({ ...view, catalog: { ...view.catalog, members } });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(screen.getByText(/请重新选择/)).toBeTruthy();
  expect(screen.getByText("已选 1 个 PN")).toBeTruthy();
  expect((screen.getByLabelText("选择 P-OTHER") as HTMLInputElement).checked).toBe(true);
  host.read.mockResolvedValue(view);
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect((screen.getByLabelText("选择 P-1600") as HTMLInputElement).checked).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "批量移出" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.click(d.getByRole("button", { name: "核对变更" }));
  fireEvent.click(d.getByRole("button", { name: "确认批量移出" }));
  await waitFor(() => expect(host.command.mock.calls[0][0]).toMatchObject({ items: [{ partId: "16", expectedMembershipVersion: "e".repeat(64) }] }));
});

it.each(["source", "target", "no-longer-different", "added-to-target"])("对比勾选绑定两侧归属，%s 变化后只有原归属未变化的 PN 可转移", async change => {
  const view = viewWithTwoPns();
  const source = view.catalog.members[0];
  const target = { ...source, modelId: "n", membershipVersion: "b".repeat(64), evidence: [{ ...source.evidence[0], position: "前置" }] };
  if (change !== "added-to-target") view.catalog.members.push(target);
  const host = hostFor(view); render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "对比池" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.click(d.getByLabelText("选择差异 P-1600"));
  fireEvent.click(d.getByLabelText("选择差异 P-OTHER"));
  const members = change === "added-to-target" ? [...view.catalog.members, target] : view.catalog.members.map(member => {
    if (member.partId !== "15") return member;
    if (change === "no-longer-different" && member.modelId === "n") return { ...member, evidence: source.evidence };
    return (change === "source" && member.modelId === "m") || (change === "target" && member.modelId === "n")
      ? { ...member, membershipVersion: "c".repeat(64) } : member;
  });
  host.read.mockResolvedValue({ ...view, catalog: { ...view.catalog, members } });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(d.getByText(/请重新选择/)).toBeTruthy();
  expect((d.queryByLabelText("选择差异 P-1600") as HTMLInputElement | null)?.checked ?? false).toBe(false);
  expect((d.getByLabelText("选择差异 P-OTHER") as HTMLInputElement).checked).toBe(true);
  fireEvent.click(d.getByRole("button", { name: "将所选左池差异加入右池" }));
  const transfer = within(screen.getByRole("dialog"));
  fireEvent.click(transfer.getByRole("button", { name: "核对变更" }));
  fireEvent.click(transfer.getByRole("button", { name: "确认批量加入其他池" }));
  await waitFor(() => expect(host.command.mock.calls[0][0]).toMatchObject({ mode: "add", items: [{ partId: "16", expectedMembershipVersion: "e".repeat(64) }] }));
});

it("差异加入进入最后确认后目标归属有变化，同 revision 也不提交", async () => {
  const view = v3View(), host = hostFor(view); render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "对比池" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.click(d.getByLabelText("选择差异 P-1600"));
  fireEvent.click(d.getByRole("button", { name: "将所选左池差异加入右池" }));
  const transfer = within(screen.getByRole("dialog")); fireEvent.click(transfer.getByRole("button", { name: "核对变更" }));
  host.read.mockResolvedValue({ ...view, catalog: { ...view.catalog, members: [...view.catalog.members, { ...view.catalog.members[0], modelId: "n" }] } });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(transfer.getByRole("alert").textContent).toMatch(/归属已变化/);
  expect((transfer.getByRole("button", { name: "确认批量加入其他池" }) as HTMLButtonElement).disabled).toBe(true);
  expect(host.command).not.toHaveBeenCalled();
});

it.each([
  { original: undefined, edit: undefined, expected: undefined },
  { original: "  历史原文  ", edit: undefined, expected: undefined },
  { original: "历史原文", edit: "补充说明", expected: "补充说明" },
  { original: "历史原文", edit: "", expected: "" },
])("编辑用量时仅主动修改备注才发送，原值 $original 输入 $edit", async ({ original, edit, expected }) => {
  const view = v3View(); view.catalog.members[0].note = original;
  const host = hostFor(view); render(<LivePage host={host} />);
  fireEvent.click(await screen.findByLabelText("编辑 P-1600 归属"));
  const d = within(screen.getByRole("dialog"));
  fireEvent.change(d.getByLabelText("整机标准用量"), { target: { value: "2" } });
  if (edit !== undefined) fireEvent.change(d.getByLabelText("归属备注"), { target: { value: edit } });
  fireEvent.click(d.getByRole("button", { name: "核对变更" }));
  fireEvent.click(d.getByRole("button", { name: "确认编辑归属" }));
  await waitFor(() => expect(host.command).toHaveBeenCalledTimes(1));
  const command = host.command.mock.calls[0][0];
  if (expected === undefined) expect(command).not.toHaveProperty("note"); else expect(command).toHaveProperty("note", expected);
});

it("按已选导出时刷新发现最后一条归属失效，弹窗内提示重选并禁用下载", async () => {
  const view = v3View();
  const host = { ...hostFor(view), exportWorkbook: vi.fn() }; render(<LivePage host={host} />);
  fireEvent.click(await screen.findByLabelText("选择 P-1600"));
  fireEvent.click(screen.getByRole("button", { name: "导出已选 1 项" }));
  const d = within(screen.getByRole("dialog"));
  host.read.mockResolvedValue({ ...view, catalog: { ...view.catalog, members: [{ ...view.catalog.members[0], membershipVersion: "d".repeat(64) }] } });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(d.getByRole("alert").textContent).toMatch(/请重新选择/);
  expect((d.getByRole("button", { name: "下载 Excel" }) as HTMLButtonElement).disabled).toBe(true);
  expect(host.exportWorkbook).not.toHaveBeenCalled();
});

it("组合只允许选择同机型已确认部位，替换 PN 清掉旧价，缺价显式导出为空值", async () => {
  const view = v3View(false);
  const evidence = view.catalog.members[0].evidence[0];
  view.catalog.parts.push({ ...psu, id: "16", pn: "P-1200" }, { ...psu, id: "17", pn: "P-UNKNOWN" });
  view.catalog.members.push({ modelId: "m", partId: "16", quantity: null, evidence: [{ ...evidence, condition: "仅双路" }, { ...evidence, position: "前置", status: "needs_review" }] },
    { modelId: "n", partId: "17", evidence: [evidence] });
  const host = { ...hostFor(view), exportWorkbook: vi.fn().mockResolvedValue(new Blob()) };
  Object.defineProperty(URL,"createObjectURL",{configurable:true,value:vi.fn(()=>"blob:composition")});
  Object.defineProperty(URL,"revokeObjectURL",{configurable:true,value:vi.fn()});
  vi.spyOn(HTMLAnchorElement.prototype,"click").mockImplementation(()=>{});
  render(<LivePage host={host}/>);
  fireEvent.click(await screen.findByRole("button",{name:"组合与估价"}));
  const d = within(screen.getByRole("dialog"));
  expect(d.queryByLabelText("前置 可选 PN")).toBeNull();
  expect(d.queryByRole("option",{name:/P-UNKNOWN/})).toBeNull();
  const select = d.getByLabelText("后置 可选 PN") as HTMLSelectElement;
  fireEvent.change(select,{target:{value:select.options[1].value}});
  fireEvent.change(d.getByLabelText("后置 参考单价（元）"),{target:{value:"13.45"}});
  expect(d.getByText("所选配置参考价 ¥53.80")).toBeTruthy();
  fireEvent.change(select,{target:{value:select.options[2].value}});
  expect((d.getByLabelText("后置 参考单价（元）") as HTMLInputElement).value).toBe("");
  expect(d.getByText("所选配置参考价：待核实")).toBeTruthy();
  const download = d.getByRole("button",{name:"导出组合 Excel"}) as HTMLButtonElement;
  expect(download.disabled).toBe(true);
  fireEvent.change(d.getByLabelText("后置 用量"),{target:{value:"2"}});
  fireEvent.click(download);
  await waitFor(()=>expect(host.exportWorkbook).toHaveBeenCalledTimes(1));
  expect(host.exportWorkbook.mock.calls[0][0]).toEqual({modelIds:["m"],includeImages:false,expectedRevision:8,
    composition:[{partId:"16",position:"后置",condition:"仅双路",quantity:2,unitPriceCents:null}]});
  fireEvent.change(d.getByLabelText("后置 参考单价（元）"),{target:{value:"0"}});
  expect(d.getByText("所选配置参考价 ¥0.00")).toBeTruthy();
  host.read.mockResolvedValue({...view,catalog:{...view.catalog,revision:9}});
  await act(async()=>window.dispatchEvent(new Event("focus")));
  expect(await d.findByText(/目录已更新/)).toBeTruthy();
  expect(download.disabled).toBe(true);
});

it("多部位风扇逐位填写用量，组合和导出各计一件", async () => {
  const view = v3View();
  const [member] = view.catalog.members;
  const base = member.evidence[0];
  view.catalog.parts[0] = { ...psu, pn: "FAN-2", name: "热插拔风扇" };
  member.quantity = 2;
  member.evidence = ["前风扇位", "后风扇位"].map(position => ({ ...base, position }));
  const host = { ...hostFor(view), exportWorkbook: vi.fn().mockResolvedValue(new Blob()) };
  Object.defineProperty(URL, "createObjectURL", { configurable: true, value: () => "blob:fan" });
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn() });
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "组合与估价" }));
  const dialog = within(screen.getByRole("dialog"));
  const exportButton = dialog.getByRole("button", { name: "导出组合 Excel" }) as HTMLButtonElement;
  for (const position of ["前风扇位", "后风扇位"]) {
    const select = dialog.getByLabelText(position + " 可选 PN") as HTMLSelectElement;
    fireEvent.change(select, { target: { value: select.options[1].value } });
    const quantity = dialog.getByLabelText(position + " 用量") as HTMLInputElement;
    expect(quantity.value).toBe("");
    expect(exportButton.disabled).toBe(true);
    fireEvent.change(quantity, { target: { value: "1" } });
    fireEvent.change(dialog.getByLabelText(position + " 参考单价（元）"), { target: { value: "12.50" } });
  }
  expect(dialog.getByText("所选配置参考价 ¥25.00")).toBeTruthy();
  fireEvent.click(exportButton);
  await waitFor(() => expect(host.exportWorkbook).toHaveBeenCalledTimes(1));
  expect(host.exportWorkbook.mock.calls[0][0].composition).toEqual(["前风扇位", "后风扇位"].map(position => ({
    partId: member.partId, position, condition: "", quantity: 1, unitPriceCents: 1250,
  })));
});

it("同一部位的多条依据、配置及其他待核部位均不会阻止带入整机标准用量", async () => {
  const view = v3View();
  const [member] = view.catalog.members;
  const base = member.evidence[0];
  member.evidence = [base, { ...base, source: "复核手册" }, { ...base, condition: "双路" },
    { ...base, position: "侧面", status: "needs_review" }];
  render(<LivePage host={hostFor(view)} />);
  fireEvent.click(await screen.findByRole("button", { name: "组合与估价" }));
  const dialog = within(screen.getByRole("dialog"));
  const select = dialog.getByLabelText("后置 可选 PN") as HTMLSelectElement;
  expect(select.options.length).toBe(3);
  for (const option of Array.from(select.options).slice(1)) {
    fireEvent.change(select, { target: { value: option.value } });
    expect((dialog.getByLabelText("后置 用量") as HTMLInputElement).value).toBe("4");
  }
});

it.each([true, false])("使用指南按当前维护权限显示场景，切换和关闭均不执行操作（%s）", async canMaintain => {
  const view = snapshot(canMaintain);
  view.catalog.version = 3;
  const host = { ...hostFor(view), exportWorkbook: vi.fn(), guideImages: {
    find: "/find.webp", compose: "/compose.webp", export: "/export.webp", manage: "/manage.webp",
  } };
  render(<LivePage host={host} />);
  const trigger = await screen.findByRole("button", { name: "使用指南" });
  trigger.focus(); fireEvent.click(trigger);
  const dialog = screen.getByRole("dialog", { name: "整机池使用指南" });
  const guide = within(dialog);
  expect(guide.getByRole("button", { name: "查替换件" }).getAttribute("aria-pressed")).toBe("true");
  expect(guide.getByRole("img").getAttribute("src")).toBe("/find.webp");
  expect(Boolean(guide.queryByRole("button", { name: "维护机型池" }))).toBe(canMaintain);
  for (const [name, src] of [["组合估价", "/compose.webp"], ["导出备件清单", "/export.webp"], ...(canMaintain ? [["维护机型池", "/manage.webp"]] : [])]) {
    fireEvent.click(guide.getByRole("button", { name }));
    expect(guide.getByRole("link").getAttribute("href")).toBe(src);
    expect(guide.getByRole("img").getAttribute("src")).toBe(src);
  }
  fireEvent(dialog, new Event("cancel", { cancelable: true }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(trigger);
  expect(host.command).not.toHaveBeenCalled();
  expect(host.exportWorkbook).not.toHaveBeenCalled();
});

function groupedView(edit = false) {
  const view = v3View(edit);
  view.catalog.parts[0] = { ...view.catalog.parts[0], majorCategory: "电源" };
  const member = view.catalog.members[0];
  member.groupName = "扩展套件";
  view.catalog.members.push({ ...member, modelId: "n", groupName: "备用电源" });
  for (const [id, pn, category, majorCategory, groupName] of [
    ["16", "MEM-4", "DDR4/PC4", "内存", null],
    ["17", "NIC-1", "网卡NIC", "卡", "扩展套件"],
    ["18", "MEM-5", "DDR5/PC5", "内存", null],
    ["19", "RAW-1", "未分类", "未分类", null],
  ] as const) {
    view.catalog.parts.push({ id, pn, name: pn, aliases: [], category, majorCategory, specs: [] });
    view.catalog.members.push({ ...member, partId: id, groupName, membershipVersion: "b".repeat(64) });
  }
  return view;
}

it("只读清单按机型显示跨类别自定义组和自动大类，切换机型清除分组条件，全部机型按 PN 去重", async () => {
  const host = hostFor(groupedView());
  render(<LivePage host={host} />);
  const table = within(await screen.findByRole("table", { name: "备件查询结果" }));
  const kit = within(table.getByRole("rowgroup", { name: "自定义组 扩展套件" }));
  expect(kit.getByText("电源")).toBeTruthy();
  expect(kit.getByText("网卡NIC")).toBeTruthy();
  const memory = within(table.getByRole("rowgroup", { name: "自动分类 内存" }));
  expect(memory.getByText("DDR4/PC4")).toBeTruthy();
  expect(memory.getByText("DDR5/PC5")).toBeTruthy();
  expect(table.getByRole("rowgroup", { name: "自动分类 未分类" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "设置分组" })).toBeNull();
  const filter = within(screen.getByRole("group", { name: "清单分组" }));
  fireEvent.click(filter.getByRole("checkbox", { name: /扩展套件/ }));
  expect(table.queryByText("DDR4/PC4")).toBeNull();
  const link = new URL((screen.getByRole("link", { name: "在 itsp 维护" }) as HTMLAnchorElement).href);
  expect(new URLSearchParams(link.hash.slice(1)).getAll("group")).toEqual(["custom:扩展套件"]);
  fireEvent.click(screen.getByRole("button", { name: /目标机型/ }));
  expect(table.getByRole("rowgroup", { name: "自定义组 备用电源" })).toBeTruthy();
  expect(new URLSearchParams(location.hash.slice(1)).has("group")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "全部机型" }));
  expect(table.queryByRole("rowgroup", { name: /自定义组/ })).toBeNull();
  expect(table.getAllByText("P-1600")).toHaveLength(1);
  expect(host.command).not.toHaveBeenCalled();
});

it("同一标签页打开另一条分组链接时重建筛选，清除旧的 PN 勾选", async () => {
  const host = { ...hostFor(groupedView()), exportWorkbook: vi.fn() };
  render(<LivePage host={host} />);
  const filters = within(await screen.findByRole("group", { name: "清单分组" }));
  fireEvent.click(filters.getByRole("checkbox", { name: /扩展套件/ }));
  fireEvent.click(screen.getByLabelText("选择 P-1600"));
  expect(screen.getByRole("button", { name: "导出已选 1 项" })).toBeTruthy();
  act(() => {
    window.history.replaceState(null, "", "#model=m&group=custom:扩展套件&group=auto:内存");
    window.dispatchEvent(new Event("hashchange"));
  });
  expect(filters.getAllByRole("checkbox", { checked: true })).toHaveLength(2);
  expect(screen.getByRole("rowgroup", { name: "自动分类 内存" })).toBeTruthy();
  expect(screen.getByRole("checkbox", { name: "选择 P-1600", checked: false })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "导出已选 1 项" })).toBeNull();
});

it.each([true, false])("分组多选合并显示，取消勾选缩小范围，全选展示保留其他筛选（维护权限 %s）", async edit => {
  const host = hostFor(groupedView(edit));
  render(<LivePage host={host} />);
  const filters = within(await screen.findByRole("group", { name: "清单分组" }));
  const all = filters.getByRole("button", { name: "全选展示" });
  const kit = filters.getByRole("checkbox", { name: /扩展套件/ });
  const memory = filters.getByRole("checkbox", { name: /内存/ });
  const table = within(screen.getByRole("table"));
  expect(all.getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(kit);
  fireEvent.click(screen.getByLabelText("选择 P-1600"));
  fireEvent.click(memory);
  expect(screen.queryByText("已选 1 个 PN")).toBeNull();
  expect(table.getByText("P-1600")).toBeTruthy();
  expect(table.getByText("DDR4/PC4")).toBeTruthy();
  expect(table.queryByText("RAW-1", { selector: "code" })).toBeNull();
  expect(new URLSearchParams(location.hash.slice(1)).getAll("group")).toEqual(["custom:扩展套件", "auto:内存"]);
  fireEvent.click(kit);
  expect(table.queryByText("P-1600")).toBeNull();
  fireEvent.click(all);
  expect(table.getByText("RAW-1", { selector: "code" })).toBeTruthy();
  expect(new URLSearchParams(location.hash.slice(1)).has("group")).toBe(false);
  fireEvent.click(kit);
  fireEvent.change(screen.getByLabelText("部件类别"), { target: { value: "DDR4/PC4" } });
  expect(screen.getByText("没有符合条件的备件")).toBeTruthy();
  expect(filters.getByRole("checkbox", { name: /扩展套件/, checked: true })).toBeTruthy();
  fireEvent.click(all);
  expect(screen.getByRole("rowgroup", { name: "自动分类 内存" })).toBeTruthy();
  expect(screen.queryByText("DDR5/PC5", { selector: "span" })).toBeNull();
  expect(new URLSearchParams(location.hash.slice(1)).get("category")).toBe("DDR4/PC4");
  expect(host.command).not.toHaveBeenCalled();
});

it("多组筛选链接逐个保留特殊字符、去重，维护跳转和导出都涵盖所有选中组", async () => {
  const view = groupedView();
  const name = "内存,风扇 & A+B";
  view.catalog.members.forEach(m => { if (m.groupName === "扩展套件") m.groupName = name; });
  const keys = ["custom:" + name, "auto:内存"];
  const hash = new URLSearchParams({ model: "m" });
  for (const group of [...keys, keys[0]]) hash.append("group", group);
  window.history.replaceState(null, "", "/model-parts#" + hash);
  const host = { ...hostFor(view), exportWorkbook: vi.fn().mockResolvedValue(new Blob(["test"])) };
  Object.defineProperty(URL, "createObjectURL", { configurable: true, value: vi.fn(() => "blob:test") });
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn() });
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  render(<LivePage host={host} />);
  const filters = within(await screen.findByRole("group", { name: "清单分组" }));
  expect(filters.getAllByRole("checkbox", { checked: true })).toHaveLength(2);
  expect(screen.getByRole("rowgroup", { name: "自定义组 " + name })).toBeTruthy();
  const link = new URL((screen.getByRole("link", { name: "在 itsp 维护" }) as HTMLAnchorElement).href);
  expect(new URLSearchParams(link.hash.slice(1)).getAll("group")).toEqual(keys);
  fireEvent.click(screen.getByRole("button", { name: "导出 Excel" }));
  fireEvent.click(screen.getByRole("button", { name: "下载 Excel" }));
  await waitFor(() => expect(host.exportWorkbook).toHaveBeenCalledOnce());
  const input = host.exportWorkbook.mock.calls[0][0];
  expect(input.partIds).toEqual(["15", "17", "16", "18"]);
  expect(input.memberKeys).toEqual([
    { modelId: "m", partId: "15", membershipVersion: "a".repeat(64), groupName: name, majorCategory: "电源", category: "电源" },
    { modelId: "m", partId: "17", membershipVersion: "b".repeat(64), groupName: name, majorCategory: "卡", category: "网卡NIC" },
    { modelId: "m", partId: "16", membershipVersion: "b".repeat(64), groupName: null, majorCategory: "内存", category: "DDR4/PC4" },
    { modelId: "m", partId: "18", membershipVersion: "b".repeat(64), groupName: null, majorCategory: "内存", category: "DDR5/PC5" },
  ]);
});

it("按已勾选 PN 导出包含所选机型范围内所有归属及版本，即使搜索只命中一款机型", async () => {
  const view = groupedView();
  const host = { ...hostFor(view), exportWorkbook: vi.fn().mockRejectedValue(new Error("模拟回执")) };
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "全部机型" }));
  fireEvent.change(screen.getByRole("textbox", { name: "融合查询" }), { target: { value: "备用电源" } });
  fireEvent.click(screen.getByLabelText("选择 P-1600"));
  fireEvent.click(screen.getByRole("button", { name: "导出已选 1 项" }));
  fireEvent.click(screen.getByRole("button", { name: "下载 Excel" }));
  await screen.findByText("模拟回执");
  expect(host.exportWorkbook.mock.calls[0][0]).toEqual({
    modelIds: ["m", "n"], partIds: ["15"], pendingIds: [], expectedRevision: 8, includeImages: false,
    memberKeys: [
      { modelId: "m", partId: "15", membershipVersion: "a".repeat(64), groupName: "扩展套件", majorCategory: "电源", category: "电源" },
      { modelId: "n", partId: "15", membershipVersion: "a".repeat(64), groupName: "备用电源", majorCategory: "电源", category: "电源" },
    ],
  });
});

it.each([
  { range: "已选", majorCategory: "", category: "电源" },
  { range: "筛选", majorCategory: "", category: "" },
])("$range 导出保留空分类原值，不将展示回退值写入快照", async ({ range, majorCategory, category }) => {
  const view = groupedView();
  Object.assign(view.catalog.parts[0], { majorCategory, category });
  const host = { ...hostFor(view), exportWorkbook: vi.fn().mockRejectedValue(new Error("模拟回执")) };
  render(<LivePage host={host} />);
  const checkbox = await screen.findByLabelText("选择 P-1600");
  if (range === "已选") fireEvent.click(checkbox);
  fireEvent.click(screen.getByRole("button", { name: range === "已选" ? "导出已选 1 项" : "导出 Excel" }));
  fireEvent.click(screen.getByRole("button", { name: "下载 Excel" }));
  expect((await screen.findByRole("alert")).textContent).toContain("模拟回执");
  expect(host.exportWorkbook.mock.calls[0][0].memberKeys).toContainEqual({
    modelId: "m", partId: "15", membershipVersion: "a".repeat(64), groupName: "扩展套件", majorCategory, category,
  });
});

it.each(["pool", "multi"])("导出弹窗打开后机型归档或版本更新时阻止 %s 下载", async range => {
  const view = groupedView();
  const host = { ...hostFor(view), exportWorkbook: vi.fn() };
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "导出 Excel" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.change(d.getByLabelText("导出范围"), { target: { value: range } });
  const download = d.getByRole("button", { name: "下载 Excel" }) as HTMLButtonElement;
  expect(download.disabled).toBe(false);
  const { catalog } = view;
  const changes = range === "pool"
    ? { models: catalog.models.filter(m => m.id !== "m"), members: catalog.members.filter(m => m.modelId !== "m") }
    : { revision: catalog.revision + 1 };
  host.read.mockResolvedValue({ ...view, catalog: { ...catalog, ...changes } });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(download.disabled).toBe(true);
  expect(d.getByRole("alert").textContent).toMatch(/重新选择/);
  fireEvent.click(download);
  expect(host.exportWorkbook).not.toHaveBeenCalled();
});

it.each(["缺少组名字段", "组名非法", "缺少大类", "小类超长", "版本非法", "主档大类存在但所有组名字段缺失"])("新版目录%s时导出不会降级到旧版", async issue => {
  const view = groupedView();
  const { members, parts } = view.catalog;
  if (issue === "缺少组名字段") delete members[0].groupName;
  else if (issue === "组名非法") members[0].groupName = "套件\uffff";
  else if (issue === "缺少大类") delete parts[0].majorCategory;
  else if (issue === "小类超长") parts[0].category = "类".repeat(257);
  else if (issue === "版本非法") members[0].membershipVersion = "a".repeat(63);
  else for (const member of members) delete member.groupName;
  const host = { ...hostFor(view), exportWorkbook: vi.fn().mockRejectedValue(new Error("误发请求")) };
  render(<LivePage host={host} />);
  const checkbox = await screen.findByLabelText("选择 P-1600") as HTMLInputElement;
  if (issue === "版本非法") {
    expect(checkbox.disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "导出 Excel" }));
  } else {
    fireEvent.click(checkbox);
    fireEvent.click(screen.getByRole("button", { name: "导出已选 1 项" }));
  }
  fireEvent.click(screen.getByRole("button", { name: "下载 Excel" }));
  expect((await screen.findByRole("alert")).textContent).toMatch(/刷新后重新选择/);
  expect(host.exportWorkbook).not.toHaveBeenCalled();
});

it("筛选导出的归属上限为 50000 条，超限时不向服务端提交", async () => {
  const { catalog } = groupedView();
  const exportWorkbook = vi.fn().mockRejectedValue(new Error("模拟回执"));
  const visible = Array.from({ length: 50001 }, (_, i) => ({
    part: { ...psu, id: String(i + 1), majorCategory: "电源" }, reasons: [],
    members: [{ ...catalog.members[0], partId: String(i + 1) }],
  }));
  const props = { scope: "m", selected: [], pendingIds: [], exportWorkbook, onClose: vi.fn() };
  function dialog(rows: typeof visible) {
    const data = { ...catalog, parts: rows.map(r => r.part), members: rows.map(r => r.members[0]) };
    return <ExportPool {...props} catalog={data} visible={rows} />;
  }
  const { unmount } = render(dialog(visible));
  fireEvent.click(screen.getByRole("button", { name: "下载 Excel" }));
  expect(await screen.findByText(/超过 50000/)).toBeTruthy();
  expect(exportWorkbook).not.toHaveBeenCalled();
  unmount();
  const regular = render(dialog(visible.slice(0, 50000)));
  fireEvent.click(screen.getByRole("button", { name: "下载 Excel" }));
  await screen.findByText("模拟回执");
  expect(exportWorkbook.mock.calls[0][0].memberKeys).toHaveLength(50000);
  expect(new TextEncoder().encode(JSON.stringify(exportWorkbook.mock.calls[0][0])).byteLength).toBeLessThanOrEqual(10 * 1024 * 1024);
  regular.unmount();
  // 字符数小于 10 MiB，按 UTF-8 编码后超限。
  const longNames = visible.slice(0, 30000);
  for (const row of longNames) row.members[0].groupName = "组".repeat(64);
  render(dialog(longNames));
  fireEvent.click(screen.getByRole("button", { name: "下载 Excel" }));
  expect((await screen.findByRole("alert")).textContent).toMatch(/超过 10 MiB.*分池导出/);
  expect(exportWorkbook).toHaveBeenCalledOnce();
});

it("导出文件返回 409 时明确提示重新核对，不再重复发送过期范围", async () => {
  const error = Object.assign(new Error("无法读取文件"), { status: 409 });
  const host = { ...hostFor(groupedView()), exportWorkbook: vi.fn().mockRejectedValue(error) };
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "导出 Excel" }));
  const dialog = within(screen.getByRole("dialog"));
  const download = dialog.getByRole("button", { name: "下载 Excel" }) as HTMLButtonElement;
  fireEvent.click(download);
  expect((await dialog.findByRole("alert")).textContent).toMatch(/刷新清单.*重新选择/);
  expect(download.disabled).toBe(true);
  fireEvent.click(download);
  expect(host.exportWorkbook).toHaveBeenCalledOnce();
});

it("筛选导出弹窗打开后，即使目录版本相同也不静默替换已经核对的归属", async () => {
  const view = groupedView();
  const host = { ...hostFor(view), exportWorkbook: vi.fn() };
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "导出 Excel" }));
  const d = within(screen.getByRole("dialog"));
  const parts = view.catalog.parts.map(p => p.id === "16" ? { ...p, majorCategory: "其他" } : p);
  host.read.mockResolvedValue({ ...view, catalog: { ...view.catalog, parts } });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect((d.getByRole("button", { name: "下载 Excel" }) as HTMLButtonElement).disabled).toBe(true);
  expect(d.getByRole("alert").textContent).toMatch(/重新选择/);
  expect(host.exportWorkbook).not.toHaveBeenCalled();
});

it("维护员可以勾选不同类型新建自定义组，预览不写入，确认后从目录读回", async () => {
  const view = groupedView(true);
  const host = hostFor(view);
  host.command.mockImplementation(async () => {
    const members = view.catalog.members.map(m => m.modelId === "m" && ["15", "16"].includes(m.partId)
      ? { ...m, groupName: "机房套装" } : m);
    host.read.mockResolvedValue({ ...view, catalog: { ...view.catalog, members, revision: 9 } });
    return { revision: 9, modelId: "m" };
  });
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByLabelText("选择 P-1600"));
  fireEvent.click(screen.getByLabelText("选择 MEM-4"));
  fireEvent.click(screen.getByRole("button", { name: "设置分组" }));
  const d = within(screen.getByRole("dialog"));
  const input = d.getByLabelText("新组名称");
  fireEvent.change(input, { target: { value: "  " } });
  expect((d.getByRole("button", { name: "核对变更" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(input, { target: { value: " 机房套装 " } });
  fireEvent.click(d.getByRole("button", { name: "核对变更" }));
  expect(d.getByText("P-1600")).toBeTruthy();
  expect(d.getByText("MEM-4")).toBeTruthy();
  expect(host.command).not.toHaveBeenCalled();
  fireEvent.click(d.getByRole("button", { name: "确认设置分组" }));
  expect(await screen.findByRole("rowgroup", { name: "自定义组 机房套装" })).toBeTruthy();
  expect(host.command.mock.calls[0][0]).toMatchObject({
    action: "group", modelId: "m", groupName: "机房套装", expectedRevision: 8,
    items: [{ partId: "15", expectedMembershipVersion: "a".repeat(64) }, { partId: "16", expectedMembershipVersion: "b".repeat(64) }],
  });
});

it.each(["扩展套件", null])("调整分组为 %s 时只列出本机型的组且仅提交勾选项", async groupName => {
  const host = hostFor(groupedView(true));
  render(<LivePage host={host} />);
  const pn = groupName ? "MEM-4" : "P-1600";
  fireEvent.click(await screen.findByLabelText("选择 " + pn));
  fireEvent.click(screen.getByRole("button", { name: "设置分组" }));
  const d = within(screen.getByRole("dialog"));
  expect(d.queryByRole("option", { name: /备用电源/ })).toBeNull();
  const option = d.getByRole("option", { name: groupName ?? "恢复自动分类" }) as HTMLOptionElement;
  fireEvent.change(d.getByLabelText("目标分组"), { target: { value: option.value } });
  fireEvent.click(d.getByRole("button", { name: "核对变更" }));
  fireEvent.click(d.getByRole("button", { name: "确认设置分组" }));
  await waitFor(() => expect(host.command).toHaveBeenCalledOnce());
  expect(host.command.mock.calls[0][0]).toMatchObject({
    action: "group", modelId: "m", groupName, items: [{ partId: groupName ? "16" : "15" }],
  });
});

it("融合查询可以搜大类或自定义组，跨机型仅匹配对应归属", async () => {
  const host = hostFor(groupedView());
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByRole("button", { name: "全部机型" }));
  const search = screen.getByRole("textbox", { name: "融合查询" });
  fireEvent.change(search, { target: { value: "扩展套件" } });
  const table = within(screen.getByRole("table"));
  expect(table.getByText("P-1600")).toBeTruthy();
  expect(table.getByText("网卡NIC")).toBeTruthy();
  expect(table.queryByText(/目标机型/)).toBeNull();
  fireEvent.change(search, { target: { value: "内存" } });
  expect(table.getByText("DDR4/PC4")).toBeTruthy();
  expect(table.getByText("DDR5/PC5")).toBeTruthy();
  expect(table.queryByText("P-1600")).toBeNull();
});

it("自定义组同名不混入自动分类，先分组后分页，按筛选结果跨页勾选", async () => {
  const view = groupedView(true);
  for (let i = 0; i < 51; i++) {
    const id = String(101 + i);
    view.catalog.parts.push({ ...psu, id, pn: "A-" + id });
    view.catalog.members.push({ ...view.catalog.members[0], partId: id, groupName: "内存" });
  }
  const host = hostFor(view);
  window.history.replaceState(null, "", "/model-parts#model=m&group=" + encodeURIComponent("custom:内存"));
  render(<LivePage host={host} />);
  const group = await screen.findByRole("rowgroup", { name: "自定义组 内存" });
  expect(within(group).getAllByRole("checkbox")).toHaveLength(50);
  expect(within(group).getByText("51 个 PN")).toBeTruthy();
  fireEvent.click(screen.getByLabelText("选本页"));
  expect(screen.getByText("已选 50 个 PN")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  expect(screen.getByText("51 个 PN · 续")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "选全部筛选结果" }));
  expect(screen.getByText("已选 51 个 PN")).toBeTruthy();
  expect(within(screen.getByRole("table")).queryByText("DDR4/PC4")).toBeNull();
  const filters = within(screen.getByRole("group", { name: "清单分组" }));
  fireEvent.click(filters.getByRole("checkbox", { name: /内存/, checked: false }));
  expect(screen.getByText("第 1–50 条，共 53 条")).toBeTruthy();
  expect(screen.queryByText("已选 51 个 PN")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  expect(within(screen.getByRole("table")).getByText("DDR4/PC4")).toBeTruthy();
  fireEvent.click(filters.getByRole("button", { name: "全选展示" }));
  expect(screen.getByText("第 1–50 条，共 56 条")).toBeTruthy();
});

async function previewGroup(name = "散热套件") {
  fireEvent.click(await screen.findByLabelText("选择 P-1600"));
  fireEvent.click(screen.getByRole("button", { name: "设置分组" }));
  const d = within(screen.getByRole("dialog"));
  fireEvent.change(d.getByLabelText("新组名称"), { target: { value: name } });
  fireEvent.click(d.getByRole("button", { name: "核对变更" }));
  return d;
}

it("同名组经首尾去空格后必须从已有组中选择，组名须能显示且支持工作簿导出", async () => {
  const host = hostFor(groupedView(true));
  render(<LivePage host={host} />);
  fireEvent.click(await screen.findByLabelText("选择 MEM-4"));
  fireEvent.click(screen.getByRole("button", { name: "设置分组" }));
  const d = within(screen.getByRole("dialog"));
  const input = d.getByLabelText("新组名称");
  const preview = d.getByRole("button", { name: "核对变更" }) as HTMLButtonElement;
  for (const value of ["　扩展套件 ", "内\t存", "内\u2028存", "组".repeat(65), "A\ufffe", "\uffff组", " \u200b\u200d\u0301 "]) {
    fireEvent.change(input, { target: { value } });
    expect(preview.disabled, JSON.stringify(value)).toBe(true);
    expect(d.getByRole("alert")).toBeTruthy();
  }
  const valid = "👨‍🔧" + "A".repeat(61);
  fireEvent.change(input, { target: { value: "　" + valid + " " } });
  fireEvent.click(preview);
  fireEvent.click(d.getByRole("button", { name: "确认设置分组" }));
  await waitFor(() => expect(host.command).toHaveBeenCalledOnce());
  expect(host.command.mock.calls[0][0].groupName).toBe(valid);
});

it("分组预览期间归属版本改变后即使恢复，旧勾选也不能再次提交", async () => {
  const view = groupedView(true);
  const host = hostFor(view);
  render(<LivePage host={host} />);
  const d = await previewGroup();
  const confirm = d.getByRole("button", { name: "确认设置分组" }) as HTMLButtonElement;
  const members = view.catalog.members.map(m => m.partId === "15" ? { ...m, membershipVersion: "c".repeat(64) } : m);
  host.read.mockResolvedValueOnce({ ...view, catalog: { ...view.catalog, members } });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(confirm.disabled).toBe(true);
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(confirm.disabled).toBe(true);
  fireEvent.click(confirm);
  expect(host.command).not.toHaveBeenCalled();
});

it("维护权限撤销后即使恢复，也不能自动重新打开旧分组弹窗", async () => {
  const view = groupedView(true);
  const host = hostFor(view);
  render(<LivePage host={host} />);
  await previewGroup();
  host.read.mockResolvedValueOnce({ ...view, canMaintain: false });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(screen.queryByRole("dialog")).toBeNull();
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect((screen.getByRole("button", { name: "设置分组" }) as HTMLButtonElement).disabled).toBe(true);
});

it("分组重复提交只发一次，断网后重试遇锁仍可手动按原请求号取回回执", async () => {
  const host = hostFor(groupedView(true));
  let disconnect!: (reason: Error) => void;
  host.command.mockImplementationOnce(() => new Promise((_, reject) => { disconnect = reject; }))
    .mockRejectedValueOnce(Object.assign(new Error("备件池正在更新，请稍后重试。"), { status: 423 }))
    .mockResolvedValueOnce({ revision: 9, modelId: "m" });
  render(<LivePage host={host} />);
  const d = await previewGroup();
  const confirm = d.getByRole("button", { name: "确认设置分组" }) as HTMLButtonElement;
  fireEvent.click(confirm);
  fireEvent.submit(confirm.form!);
  expect(host.command).toHaveBeenCalledOnce();
  disconnect(new Error("连接中断"));
  await d.findByText("连接中断");
  fireEvent.click(confirm);
  await d.findByText("备件池正在更新，请稍后重试。");
  expect(host.command).toHaveBeenCalledTimes(2);
  fireEvent.click(confirm);
  await screen.findByText("已将 1 个 PN 加入「散热套件」");
  const [first, retry, receipt] = host.command.mock.calls;
  expect(retry[0]).toEqual(first[0]);
  expect(receipt[0]).toEqual(first[0]);
});

it("分组发生冲突时即使重读目录暂未变化，也不再提交旧预览", async () => {
  const host = hostFor(groupedView(true));
  host.command.mockRejectedValueOnce(Object.assign(new Error("归属冲突"), { status: 409 }));
  render(<LivePage host={host} />);
  const d = await previewGroup();
  const confirm = d.getByRole("button", { name: "确认设置分组" }) as HTMLButtonElement;
  fireEvent.click(confirm);
  await d.findByText(/归属冲突/);
  expect(d.getByRole("alert").textContent).toMatch(/归属冲突.*刷新.*重新选择/);
  expect(host.read).toHaveBeenCalledTimes(2);
  expect(confirm.disabled).toBe(true);
  fireEvent.click(confirm);
  expect(host.command).toHaveBeenCalledOnce();
});

it("分组冲突回读新版目录后只显示一次后端的刷新重选提示", async () => {
  const view = groupedView(true);
  const host = hostFor(view);
  const message = "归属或主档已变更，请刷新后重新选择。";
  host.command.mockRejectedValueOnce(Object.assign(new Error(message), { status: 409 }));
  render(<LivePage host={host} />);
  const d = await previewGroup();
  host.read.mockResolvedValue({ ...view, catalog: { ...view.catalog, revision: 9 } });
  fireEvent.click(d.getByRole("button", { name: "确认设置分组" }));
  await d.findByText(message);
  expect(d.getByRole("alert").textContent).toBe(message);
});

it("分组回执丢失后，刷新看到其他人的修改，重新核对相同组名也使用新请求", async () => {
  const view = groupedView(true);
  const host = hostFor(view);
  host.command.mockRejectedValueOnce(new Error("连接中断")).mockResolvedValue({ revision: 11, modelId: "m" });
  render(<LivePage host={host} />);
  async function confirm() {
    const d = await previewGroup();
    fireEvent.click(d.getByRole("button", { name: "确认设置分组" }));
  }
  await confirm();
  await screen.findByText("连接中断");
  fireEvent.click(screen.getByRole("button", { name: "取消" }));
  const members = view.catalog.members.map(m => m.modelId === "m" && m.partId === "15" ? { ...m, groupName: "二号机架" } : m);
  host.read.mockResolvedValue({ ...view, catalog: { ...view.catalog, members, revision: 10 } });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(screen.getByRole("rowgroup", { name: "自定义组 二号机架" })).toBeTruthy();
  await confirm();
  await waitFor(() => expect(host.command).toHaveBeenCalledTimes(2));
  const [original, next] = host.command.mock.calls;
  expect(next[0].expectedRevision).toBe(10);
  expect(next[0].requestId).not.toEqual(original[0].requestId);
});
