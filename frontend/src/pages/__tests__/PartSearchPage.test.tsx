import {
  partInquiries, unifiedSearch, fetchOverview, deferred, item, ovFix, curLoc, nav, clickAndFlush, renderAt,
} from "./PartSearchPage.fixtures";
import { describe, expect, it } from "vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

describe("稳定深链", () => {
  it("图库多选下载入口以 modal 打开当前型号，关闭后清理", async () => {
    renderAt("/parts?part_id=42");
    await screen.findByText("型号全景：");
    fireEvent.click(screen.getByRole("button", { name: "多选下载" }));
    expect(screen.getByRole("dialog", { name: "图库选择器桩" })).toHaveTextContent("modal:42:02311DYQ");
    fireEvent.click(screen.getByRole("button", { name: "关闭图库选择器桩" }));
    expect(screen.queryByRole("dialog", { name: "图库选择器桩" })).toBeNull();
  });

  it("切换全景型号会关闭图库选择器，新入口使用新型号", async () => {
    fetchOverview.mockImplementation(async (key: { part_id: number }) => ovFix(key.part_id, key.part_id === 43 ? "PN-43" : "02311DYQ"));
    renderAt("/parts?part_id=42");
    await screen.findByText("型号全景：");
    fireEvent.click(screen.getByRole("button", { name: "多选下载" }));
    act(() => nav("/parts?part_id=43"));
    await screen.findByRole("button", { name: "修改型号 PN-43 的描述和品类" });
    expect(screen.queryByRole("dialog", { name: "图库选择器桩" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "多选下载" }));
    expect(screen.getByRole("dialog", { name: "图库选择器桩" })).toHaveTextContent("modal:43:PN-43");
  });

  it("替代料折叠可用 Tab 到达并用空格和 Enter 切换，保留记忆与编辑权限遮蔽", async () => {
    localStorage.setItem("role", "readonly");
    localStorage.setItem("ps_subs_open", "0");
    const user = userEvent.setup();
    renderAt("/parts?part_id=42");
    await screen.findByText("型号全景：");
    const toggle = screen.getByRole("button", { name: /替代料 · 通用号/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    for (let i = 0; i < 36 && document.activeElement !== toggle; i++) await user.tab();
    expect(toggle).toHaveFocus();
    await user.keyboard(" ");
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("暂无替代料")).toBeVisible();
    expect(screen.queryByRole("button", { name: "添加替代料" })).not.toBeInTheDocument();
    expect(localStorage.getItem("ps_subs_open")).toBe("1");
    await user.keyboard("{Enter}");
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("暂无替代料")).not.toBeInTheDocument();
    expect(localStorage.getItem("ps_subs_open")).toBe("0");
  });

  it("/parts?part_id=42 打开即自动加载并展示该型号全景（无需再点搜索）", async () => {
    renderAt("/parts?part_id=42");
    await waitFor(() => expect(fetchOverview).toHaveBeenCalledWith({ part_id: 42 }));
    await screen.findByText("型号全景：");
    expect(screen.getAllByText("02311DYQ").length).toBeGreaterThan(0);
    expect(unifiedSearch).not.toHaveBeenCalled();   // 纯 part_id 深链不触发搜索
  });

  it("采购销售优先展示后端双税价，采购未标注口径仍按未税原值", async () => {
    fetchOverview.mockResolvedValue({
      ...ovFix(),
      purchases_recent: [
        {
          order_no: "PO-EXPLICIT", order_date: "2026-07-01", supplier: "供应商甲",
          qty: 1, unit_price: 113, source_type: "销售订单", is_tax_inclusive: true,
          price_inc: 120, price_ex: 99,
        },
        {
          order_no: "PO-UNKNOWN", order_date: "2026-07-02", supplier: "供应商乙",
          qty: 1, unit_price: 100, source_type: "销售订单", is_tax_inclusive: null,
          price_inc: 100, price_ex: 88.5,
        },
      ],
      sales_recent: [{
        order_no: "SO-EXPLICIT", order_date: "2026-07-03", customer: "客户甲",
        qty: 1, unit_price: 226, price_inc: 250, price_ex: 200,
      }],
    });

    renderAt("/parts?part_id=42");
    await screen.findByText("型号全景：");

    expect(screen.getByText("¥120")).toBeInTheDocument();
    expect(screen.getByText("¥99")).toBeInTheDocument();
    expect(screen.getByText("¥113")).toBeInTheDocument();
    expect(screen.getByText("¥100")).toBeInTheDocument();
    await clickAndFlush(screen.getByRole("tab", { name: "销售历史(近20)" }));
    expect(screen.getByText("¥200")).toBeInTheDocument();
    expect(screen.queryByText("¥88.5")).toBeNull();
    expect(screen.queryByText("¥226")).toBeNull();
  });

  it("/parts?pn=<PN> 兼容入口：解析后 URL 自动改写成稳定 part_id 深链", async () => {
    renderAt("/parts?pn=02311DYQ");
    await waitFor(() => expect(fetchOverview).toHaveBeenCalledWith({ pn_std: "02311DYQ" }));
    await waitFor(() => expect(curLoc.search).toContain("part_id=42"));
    expect(curLoc.search).not.toContain("pn=");
    await screen.findByText("型号全景：");
  });

  it("非法 part_id 不请求、不崩", async () => {
    renderAt("/parts?part_id=abc");
    await Promise.resolve();
    expect(fetchOverview).not.toHaveBeenCalled();
  });

  it("池分析上下文保留在型号深链，显式返回可完整重放", async () => {
    renderAt("/parts?part_id=42&group_id=12&range=custom&date_from=2026-06-01&date_to=2026-06-30&side=sales&purchase_type=补库&employee=李四&price_sort=weighted_avg&price_order=desc");
    await screen.findByText("型号全景：");
    fireEvent.click(screen.getByRole("link", { name: "返回互通池分析" }));
    await screen.findByText("池分析页桩");
    const query = new URLSearchParams(curLoc.search);
    expect(curLoc.pathname).toBe("/pool-analysis/12");
    expect(Object.fromEntries(query)).toEqual({
      range: "custom", from: "2026-06-01", to: "2026-06-30", side: "sales",
      purchase_type: "补库", employee: "李四",
      price_sort: "weighted_avg", price_order: "desc",
    });
  });
});

describe("摘要权限与空态", () => {
  it.each([
    { cost: false, profit: false },
    { cost: false, profit: true },
    { cost: true, profit: false },
    { cost: true, profit: true },
  ])("成本 $cost / 利润 $profit：保持原权限组合，销售明细继续遮蔽", async ({ cost, profit }) => {
    localStorage.setItem("role", "sales");
    localStorage.setItem("permissions", JSON.stringify({ data_purchase_cost: cost, data_profit: profit }));
    fetchOverview.mockResolvedValue({
      ...ovFix(),
      profit_summary: { ...ovFix().profit_summary, avg_cost_moving: 123, avg_margin_moving: 0.45 },
      sale_price_ref: { ref_sale_price: 226, ref_sale_samples: 5, ref_window_days: 30 },
      stock_dynamic: { dynamic_qty: 7 },
      sales_recent_restricted: true,
      sales_recent: [{ order_no: "SHOULD-NOT-SHOW", customer: "不可见客户", qty: 1, unit_price: 999 }],
    });
    renderAt("/parts?part_id=42");
    const summary = await screen.findByRole("region", { name: "型号摘要" });
    expect(within(summary).getByLabelText("近期成交参考价")).toHaveTextContent("¥200");
    expect(within(summary).getByLabelText("动态可用库存")).toHaveTextContent("7");
    expect(!!within(summary).queryByLabelText("移动加权单位成本")).toBe(cost);
    expect(!!within(summary).queryByLabelText("移动加权毛利率")).toBe(cost && profit);
    if (!cost) expect(summary).not.toHaveTextContent("¥123");
    if (!cost || !profit) expect(summary).not.toHaveTextContent("45%");
    await clickAndFlush(screen.getByRole("tab", { name: "销售历史(近20)" }));
    expect(screen.getByText(/按权限，销售逐单成交明细不可见/)).toBeVisible();
    expect(screen.queryByText("SHOULD-NOT-SHOW")).toBeNull();
    expect(screen.queryByText("不可见客户")).toBeNull();
    expect(within(summary).queryByText("销售单号")).toBeNull();
  });

  it("更多价格统计里的双口径金额分两行堆叠，长金额可换行不横溢", async () => {
    fetchOverview.mockResolvedValue({ ...ovFix(), profit_summary: {
      ...ovFix().profit_summary, avg_cost_fifo: 1234567.89 } });
    renderAt("/parts?part_id=42");
    const stats = await screen.findByRole("region", { name: "更多价格统计" });
    const label = within(stats).getByText((_, el) => el?.textContent === "不含 ");
    const pair = label.parentElement!.parentElement!;
    expect(pair).toHaveStyle({ flexDirection: "column" });
    expect(stats.querySelector("[style*='nowrap']")).toBeNull();
  });

  it("负动态库存用深色危险色类名，不用 accent-soft 底上不足 4.5 的 danger", async () => {
    fetchOverview.mockResolvedValue({ ...ovFix(), stock_dynamic: {
      dynamic_qty: -3, anchor_qty: 0, anchor_date: null, in_qty: 0, out_sales: 3, out_maint: 0 } });
    renderAt("/parts?part_id=42");
    const summary = await screen.findByRole("region", { name: "型号摘要" });
    const value = within(within(summary).getByLabelText("动态可用库存")).getByText("-3");
    expect(value).toHaveClass("is-negative");
    expect(value.getAttribute("style") ?? "").not.toContain("--mb-danger");
  });

  it("缺参考价和动态库存时不把未知显示成零", async () => {
    renderAt("/parts?part_id=42");
    const summary = await screen.findByRole("region", { name: "型号摘要" });
    expect(within(summary).getByText("暂无成交参考价")).toBeVisible();
    expect(within(summary).getByLabelText("动态可用库存")).toHaveTextContent("—");
  });
});

describe("浏览器历史", () => {
  it("点击结果行 → part_id 入 URL；后退关闭全景、前进恢复选中型号", async () => {
    unifiedSearch.mockResolvedValue({
      total: 2, page: 1, page_size: 20, exact: false, ambiguous: false, low_confidence: false,
      items: [item({ match_type: "fuzzy_pn", score: 0.7, match_reason: "PN相似0.70" }),
              item({ part_id: 43, pn_std: "02311DYA", match_type: "fuzzy_pn",
                     score: 0.65, match_reason: "PN相似0.65" })],
      similar_items: [],
    });
    fetchOverview.mockImplementation(async (key: any) =>
      key.part_id === 43 ? ovFix(43, "02311DYA") : ovFix(42, "02311DYQ"));
    renderAt("/parts?q=02311DY");
    const link = await screen.findByText("02311DYQ");
    fireEvent.click(link);
    await waitFor(() => expect(curLoc.search).toContain("part_id=42"));
    await screen.findByText("型号全景：");

    act(() => nav(-1));   // 后退：回到未选中状态
    await waitFor(() => expect(curLoc.search).not.toContain("part_id"));
    await waitFor(() => expect(screen.queryByText("型号全景：")).toBeNull());

    act(() => nav(1));    // 前进：恢复选中型号
    await waitFor(() => expect(curLoc.search).toContain("part_id=42"));
    await screen.findByText("型号全景：");
  });

  it("搜索提交把 q 推进 URL 并清掉旧选中", async () => {
    renderAt("/parts?part_id=42");
    await screen.findByText("型号全景：");
    const input = screen.getByPlaceholderText(/输入型号/);
    fireEvent.change(input, { target: { value: "ST8000" } });
    fireEvent.click(screen.getByRole("button", { name: /搜 索|搜索/ }));
    await waitFor(() => {
      expect(curLoc.search).toContain("q=ST8000");
      expect(curLoc.search).not.toContain("part_id");
    });
    await waitFor(() => expect(unifiedSearch).toHaveBeenCalledWith(
      "ST8000", expect.objectContaining({ pageSize: 20 })));
  });

  it("A → 慢 B → A 时，B 的迟到响应不会覆盖已恢复的 A", async () => {
    const delayedB = deferred<ReturnType<typeof ovFix>>();
    const partA = {
      ...ovFix(42, "PART-A"),
      part: { ...ovFix(42, "PART-A").part, description: "父型号 A" },
    };
    const partB = {
      ...ovFix(77, "PART-B"),
      part: { ...ovFix(77, "PART-B").part, description: "父型号 B" },
    };
    fetchOverview.mockImplementation(async (key: any) =>
      key.part_id === 77 ? delayedB.promise : partA);

    renderAt("/parts?part_id=42");
    expect(await screen.findByText("父型号 A")).toBeInTheDocument();
    act(() => nav("/parts?part_id=77"));
    await waitFor(() => expect(fetchOverview).toHaveBeenCalledWith({ part_id: 77 }));
    act(() => nav("/parts?part_id=42"));
    expect(screen.getByText("父型号 A")).toBeInTheDocument();

    delayedB.resolve(partB);
    await act(async () => { await delayedB.promise; });

    expect(curLoc.search).toContain("part_id=42");
    expect(screen.getByText("父型号 A")).toBeInTheDocument();
    expect(screen.queryByText("父型号 B")).toBeNull();
  });
});

describe("型号全景询价记录", () => {
  it("有售前权限时按 part_id 加载，显示可见人名和分税最低价，并链接原单", async () => {
    partInquiries.mockResolvedValue({ items: [{ line_id: 11, inquiry_id: 9, created_at: "2026-10-25T00:00:00Z",
      created_by_name: "销售甲", qty: "2", status: "submitted", has_quote: true,
      lowest_valid_quotes: [{ unit_price: "120", is_tax_inclusive: true }, { unit_price: "100", is_tax_inclusive: false }] }], total: 1 });
    renderAt("/parts?part_id=42");
    fireEvent.click(await screen.findByRole("tab", { name: "询价记录" }));
    expect(await screen.findByText("销售甲")).toBeInTheDocument();
    expect(partInquiries).toHaveBeenCalledWith(42, 1, expect.any(AbortSignal));
    expect(screen.getByText(/120.00.*含税/)).toBeInTheDocument();
    expect(screen.getByText(/100.00.*不含税/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "打开询价单" })).toHaveAttribute("href", "/presales/inquiries/9");
  });
  it("无售前权限时不显示页签也不请求询价", async () => {
    localStorage.setItem("role", "purchaser");
    localStorage.setItem("permissions", JSON.stringify({ page_presales: false }));
    renderAt("/parts?part_id=42");
    await screen.findByRole("tab", { name: /采购/ });
    expect(screen.queryByRole("tab", { name: "询价记录" })).not.toBeInTheDocument();
    expect(partInquiries).not.toHaveBeenCalled();
  });
});
