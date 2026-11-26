// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import LivePage, { type PoolHost, type PoolView } from "./LivePage";
import type { Part } from "./types";

const psu: Part = { id: "15", pn: "P-1600", name: "1600W 电源", aliases: ["P-SOURCE"], category: "电源", specs: ["1600W"], good: 3, bad: 0 };
function snapshot(edit = false): PoolView {
  return { catalog: {
    version: 1, revision: 8, models: [{ id: "m", name: "验收机型", brand: "样机", aliases: [] }],
    parts: [psu], members: [{ modelId: "m", partId: "15", position: "后置", condition: "", source: "厂商手册" }], pending: [],
  }, canMaintain: edit, maintenanceUrl: "https://itsp.example/model-parts?ticket=private", stockStatus: "live", stockAsOf: null };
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

it("只读入口按同一目录查件、只传查询上下文，Shop 库存不可用时按未知处理", async () => {
  const view = snapshot();
  view.stockStatus = "unavailable";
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
  fireEvent.change(screen.getByRole("combobox", { name: "库存条件" }), { target: { value: "good" } });
  expect(screen.getByText("没有符合条件的备件")).toBeTruthy();
  fireEvent.change(screen.getByRole("combobox", { name: "库存条件" }), { target: { value: "unknown" } });
  fireEvent.click(screen.getByRole("button", { name: "查看 P-1600 详情" }));
  expect(within(screen.getByRole("dialog")).queryByRole("button", { name: "移出此机型" })).toBeNull();
  expect(screen.getAllByText("未知").length).toBeGreaterThan(1);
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
    { line: 3, rawPn: "SKIP-PN", reviewDecision: "排除", ignore: true },
    { line: 4, rawPn: "FIELD-X", source: "现场抄录", candidateIds: [] },
  ]);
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
        members: [...view.catalog.members, { modelId: "m", partId: "77", rawPns: ["FIELD-CARD"], position: "扩展槽", condition: "", source: "现场签认" }],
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
  expect(host.command.mock.calls[0][0]).toMatchObject({ action: "resolve", pendingId: "wait-8", partId: "77", expectedRevision: 8, source: "现场签认" });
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
