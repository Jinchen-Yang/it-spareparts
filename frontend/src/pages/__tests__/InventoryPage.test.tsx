import { MemoryRouter } from "react-router-dom";
import { Grid } from "antd";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanupAntd, renderWithoutMotion } from "../../test/antdRender";

const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock("../../api", () => ({ default: { get, put } }));

import InventoryPage from "../InventoryPage";

const row = (partId: number, pn: string) => ({
  part_id: partId, pn_std: pn, description: "测试备件", brand: null,
  dynamic_qty: 3, anchor_qty: 3, anchor_date: "2026-10-19", in_qty: 0,
  out_sales: 0, out_maint: 0, warehouses: [],
});

beforeEach(() => {
  get.mockReset();
  put.mockReset();
  localStorage.clear();
});
afterEach(cleanupAntd);

it("按对动态库存的实际影响显示净出入库，退货反向、零无符号、数量保留千分位精度", async () => {
  get.mockResolvedValue({ data: {
    items: [
      { ...row(1, "PN-RETURN"), in_qty: -2, out_sales: -4, out_maint: 1 },
      { ...row(2, "PN-FLOW"), in_qty: 5, out_sales: 0.1, out_maint: 0.201 },
      row(3, "PN-ZERO"),
    ], total: 3,
  } });
  renderWithoutMotion(<MemoryRouter><InventoryPage /></MemoryRouter>);
  await screen.findByText("PN-ZERO");
  for (const amount of ["-2", "+3", "+5", "-0.301"]) expect(screen.getByText(amount)).toBeVisible();
  expect(screen.queryByText(/^[+-]0$/)).toBeNull();
});

it.each([false, true])("多词查询时按屏宽固定列，两端都能展开同一分仓 (md=%s)", async md => {
  const screens = vi.spyOn(Grid, "useBreakpoint").mockReturnValue({ md });
  try {
    localStorage.setItem("role", "admin");
    get.mockResolvedValue({ data: {
      items: [{ ...row(1, "PN-TEST"), match_hits: 2, match_terms: 2,
        warehouses: [{ id: 1, warehouse: "测试仓", qty: 2 }] }],
      total: 1, match_terms: 2,
    } });
    renderWithoutMotion(<MemoryRouter><InventoryPage /></MemoryRouter>);
    const pn = await screen.findByText("PN-TEST");
    const isFixed = (cell: Element | null) => cell?.classList.contains("ant-table-cell-fix-left");
    expect(isFixed(pn.closest("td"))).toBe(md);
    expect(isFixed(screen.getByText("命中 2/2 词").closest("td"))).toBe(md);
    const icon = document.querySelector(".ant-table-row-expand-icon")!;
    expect(isFixed(icon.closest("td"))).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: /展开.*PN-TEST.*分仓/ }));
    expect(await screen.findByText("测试仓")).toBeVisible();
    expect(screen.getByText("修正").closest("td")).toHaveClass("ant-table-cell-fix-right");
    fireEvent.click(icon);
    expect(screen.getByRole("button", { name: /展开.*PN-TEST.*分仓/ })).toHaveAttribute("aria-expanded", "false");
  } finally {
    screens.mockRestore();
  }
});

it("库存加载失败可直接重试并恢复列表", async () => {
  get.mockRejectedValueOnce({ response: { status: 503, data: { detail: "库存查询暂不可用" } } });
  get.mockResolvedValueOnce({
    data: {
      items: [row(1, "PN-RETRY")],
      total: 1,
    },
  });
  renderWithoutMotion(<MemoryRouter><InventoryPage /></MemoryRouter>);

  const retry = await screen.findByRole("button", { name: /重\s*试/ });
  expect(screen.getByText("加载失败，请点上方重试")).toBeInTheDocument();
  fireEvent.click(retry);

  expect(await screen.findByText("PN-RETRY")).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByRole("button", { name: /重\s*试/ })).toBeNull());
  expect(get).toHaveBeenCalledTimes(2);
  expect(get).toHaveBeenLastCalledWith("/inventory/dynamic", {
    params: { q: undefined, page: 1, page_size: 20 },
  });
});

it("翻页失败重试原页与原搜索条件，不使用未提交的搜索草稿", async () => {
  get.mockResolvedValueOnce({ data: { items: [row(1, "PN-FIRST")], total: 40 } });
  get.mockRejectedValueOnce({ response: { status: 503, data: { detail: "库存查询暂不可用" } } });
  get.mockResolvedValueOnce({ data: { items: [row(2, "PN-SECOND")], total: 40 } });
  renderWithoutMotion(<MemoryRouter><InventoryPage /></MemoryRouter>);
  expect(await screen.findByText("PN-FIRST")).toBeInTheDocument();
  fireEvent.click(screen.getByTitle("2"));

  const retry = await screen.findByRole("button", { name: /重\s*试/ });
  fireEvent.change(screen.getByPlaceholderText("型号 / 描述 / 品牌"), {
    target: { value: "尚未提交的关键词" },
  });
  fireEvent.click(retry);

  expect(await screen.findByText("PN-SECOND")).toBeInTheDocument();
  expect(get.mock.calls.map(([, config]) => config.params.page)).toEqual([1, 2, 2]);
  expect(get).toHaveBeenLastCalledWith("/inventory/dynamic", {
    params: { q: undefined, page: 2, page_size: 20 },
  });
});

async function editInventory() {
  localStorage.setItem("role", "admin");
  const warehouse = {
    id: 17, warehouse: "合成仓", source_qty: 7, manual_qty: 2, qty: 2,
    is_qty_overridden: true, safety_stock: null, edit_revision: "original",
  };
  get.mockResolvedValue({ data: {
    items: [{ ...row(1, "PN-EDIT"), warehouses: [warehouse] }], total: 1,
  } });
  renderWithoutMotion(<MemoryRouter><InventoryPage /></MemoryRouter>);
  await screen.findByText("PN-EDIT");
  fireEvent.click(document.querySelector(".ant-table-row-expand-icon")!);
  fireEvent.click(await screen.findByText("修正"));
  return screen.findByRole("button", { name: "保存修正" });
}

it("仅改安全库存时不覆盖人工数量，零是有效值，发现旧快照后保留输入并禁止重复保存", async () => {
  const save = await editInventory();
  put.mockRejectedValueOnce({ response: { status: 409 } });
  const safety = screen.getByLabelText(/安全库存/);
  const reason = screen.getByLabelText(/修改原因/);
  fireEvent.change(safety, { target: { value: "0" } });
  fireEvent.change(reason, { target: { value: "调整预警" } });
  fireEvent.click(save);
  await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
  expect(put).toHaveBeenCalledWith("/inventory/17", {
    safety_stock: 0, reason: "调整预警", expected_revision: "original",
  });
  expect(await screen.findByText(/分仓库存已变化/)).toBeInTheDocument();
  expect(reason).toHaveValue("调整预警");
  expect(save).toBeDisabled();
  expect(screen.getByRole("button", { name: "撤销人工修正" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "关闭并刷新" }));
  await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
  expect(put).toHaveBeenCalledTimes(1);
});

it("撤销等待时不能再保存或取消，超时后只允许回读", async () => {
  const save = await editInventory();
  let fail!: () => void;
  put.mockReturnValueOnce(new Promise((_, reject) => { fail = () => reject({ code: "ETIMEDOUT" }); }));
  const undo = screen.getByRole("button", { name: "撤销人工修正" });
  fireEvent.click(undo);
  fireEvent.click(undo);
  expect(put).toHaveBeenCalledWith("/inventory/17", {
    clear_override: true, reason: "撤销人工修正", expected_revision: "original",
  });
  expect(save).toBeDisabled();
  expect(screen.getByRole("button", { name: /取\s*消/ })).toBeDisabled();
  fail();
  expect(await screen.findByText(/未确认操作结果/)).toBeInTheDocument();
  fireEvent.click(undo);
  expect(put).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "关闭并刷新" }));
  await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
});

it("只改人工数量时不能连点写两次，保存后刷新失败只重试读取", async () => {
  const save = await editInventory();
  get.mockRejectedValueOnce(new Error("read failed"));
  put.mockResolvedValueOnce({});
  fireEvent.change(screen.getByLabelText(/人工修正数量/), { target: { value: "3" } });
  fireEvent.change(screen.getByLabelText(/修改原因/), { target: { value: "实盘" } });
  fireEvent.click(save);
  fireEvent.click(save);
  const retry = await screen.findByRole("button", { name: /重\s*试/ });
  expect(put).toHaveBeenCalledWith("/inventory/17", {
    manual_qty: 3, reason: "实盘", expected_revision: "original",
  });
  fireEvent.click(retry);
  await screen.findByText("PN-EDIT");
  expect(put).toHaveBeenCalledTimes(1);
  expect(get).toHaveBeenCalledTimes(3);
});
