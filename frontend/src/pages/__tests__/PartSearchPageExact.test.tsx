import {
  library, unifiedSearch, fetchOverview, fetchPoolReference, deferred, item, ovFix, emptyResp, curLoc, nav, clickAndFlush, renderAt,
} from "./PartSearchPage.fixtures";
import { describe, expect, it } from "vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

describe("精确即唯一", () => {
  it("精确型号全景保留近90天同源池价格参考卡", async () => {
    fetchPoolReference.mockResolvedValue({
      part_id: 42, pn_std: "02311DYQ",
      pool: { group_id: 7, name: "华为互通池", member_count: 8 },
      window: { range: "90d", date_from: "2026-04-01", date_to: "2026-06-29" },
      basis: "ex_tax",
      purchase_reference: { restricted: false,
        pool_stats: { weighted_avg: 500, median: 490, min: 400, max: 600, latest: 520,
          total_amount: 5000, total_qty: 10, order_count: 3, line_count: 4 },
        part_stats: { weighted_avg: 540, median: 530, min: 500, max: 600, latest: 520,
          total_amount: 1080, total_qty: 2, order_count: 2, line_count: 2 },
        constraint: { status: "set", value: 550 }, delta_to_pool_avg: 40,
        delta_to_constraint: -10, relation_to_constraint: "below" },
      sales_reference: { restricted: false,
        pool_stats: { weighted_avg: 800, median: 790, min: 700, max: 900, latest: 820,
          total_amount: 8000, total_qty: 10, order_count: 4, line_count: 4 },
        part_stats: { weighted_avg: 820, median: 810, min: 780, max: 850, latest: 820,
          total_amount: 1640, total_qty: 2, order_count: 2, line_count: 2 },
        constraint: { status: "unset", value: null }, delta_to_pool_avg: 20,
        delta_to_constraint: null, relation_to_constraint: "unset" },
    });
    renderAt("/parts?part_id=42");

    await waitFor(() => expect(fetchPoolReference).toHaveBeenCalledWith(42, { range: "90d" }));
    expect(await screen.findByRole("region", { name: "02311DYQ 的池价格参考" })).toBeInTheDocument();
    fireEvent.click(screen.getByText("池价格参考"));
    expect(screen.getByLabelText("采购参考"))
      .toHaveTextContent("池均价 含 ¥565 · 不含 ¥500");
    expect(screen.getByLabelText("销售参考")).toHaveTextContent("池均价 ¥800");
  });

  it("摘要、基本信息、库存先于订单历史，采购和销售通过页签切换", async () => {
    renderAt("/parts?part_id=42");

    const summary = await screen.findByRole("region", { name: "型号摘要" });
    const orderHistory = screen.getByRole("group", { name: "型号订单历史" });
    const basicInfo = screen.getByRole("region", { name: "型号基本信息" });
    const inventory = screen.getByRole("region", { name: "型号库存" });
    expect(summary.compareDocumentPosition(basicInfo) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(basicInfo.compareDocumentPosition(inventory) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(inventory.compareDocumentPosition(orderHistory) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(summary).getByText("动态可用库存")).toBeVisible();
    expect(screen.getByRole("tab", { name: "采购历史(近20)" })).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByRole("region", { name: "销售订单历史" })).toBeNull();
    await clickAndFlush(screen.getByRole("tab", { name: "销售历史(近20)" }));
    expect(screen.getByRole("region", { name: "销售订单历史" })).toBeVisible();
    expect(screen.queryByRole("region", { name: "采购订单历史" })).toBeNull();
  });

  it("精确主结果无需等待相似型号，补查失败可重试且不得替换主项", async () => {
    const primary = { ...emptyResp, exact: true, items: [item()], total: 1, low_confidence: false };
    unifiedSearch.mockResolvedValueOnce({ ...primary, similar_deferred: true })
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ ...primary, similar_items: [item({ part_id: 43, pn_std: "02311DYA" })] });
    renderAt("/parts?q=02311DYQ");
    await screen.findByText("精确匹配");
    await waitFor(() => expect(curLoc.search).toContain("part_id=42"));
    expect(unifiedSearch.mock.calls[0][1].deferSimilar).toBe(true);
    await clickAndFlush(await screen.findByRole("button", { name: "重试加载相似型号" }));
    await screen.findByLabelText("相似型号候选");
    expect(screen.getByText("精确匹配")).toBeVisible();
    expect(unifiedSearch.mock.calls[2][1].deferSimilar).not.toBe(true);
  });

  it.each([401, 403])("补查返回 %i 时撤下主项和报价，迟到的全景不得修改深链", async (status) => {
    const overview = deferred<unknown>();
    const similar = deferred<unknown>();
    library.mockResolvedValue({ 42: [{
      status: "published", unit_price: "1180", is_tax_inclusive: true, valid_from: "2020-10-29T02:00:00Z",
    }] });
    fetchOverview.mockReturnValueOnce(overview.promise);
    unifiedSearch.mockResolvedValueOnce({ ...emptyResp, exact: true, items: [item()], similar_deferred: true })
      .mockReturnValueOnce(similar.promise);
    renderAt("/parts?q=02311DYQ");
    await screen.findByText("精确匹配");
    await waitFor(() => expect(fetchOverview).toHaveBeenCalled());
    expect(await screen.findByText(/最新 ¥1,180 含税/)).toBeVisible();
    expect(unifiedSearch).toHaveBeenCalledTimes(2);
    await act(async () => { similar.reject({ response: { status } }); });
    await act(async () => { overview.resolve(ovFix(99)); });
    expect(curLoc.search).not.toContain("part_id=99");
    expect(screen.queryByText(/最新 ¥1,180 含税/)).toBeNull();
    expect(screen.queryByText("精确匹配")).toBeNull();
    expect(screen.queryByText("型号全景：")).toBeNull();
    expect(screen.queryByText("重试加载相似型号")).toBeNull();
    expect(screen.getByText(/权限/)).toBeInTheDocument();
  });

  it("切换查询时立即移除旧结果，迟到的相似项不能覆盖新结果", async () => {
    const primary = { ...emptyResp, exact: true, items: [item()], total: 1, low_confidence: false };
    const similar = deferred<unknown>();
    const next = deferred<unknown>();
    unifiedSearch.mockResolvedValueOnce({ ...primary, similar_deferred: true })
      .mockReturnValueOnce(similar.promise).mockReturnValueOnce(next.promise);
    renderAt("/parts?q=02311DYQ");
    await screen.findByText("正在加载相似型号…");
    await act(async () => { nav("/parts?q=NEW"); });
    expect(screen.queryByText("精确匹配")).toBeNull();
    expect(unifiedSearch.mock.calls[1][1].signal.aborted).toBe(true);
    await act(async () => { next.resolve({ ...primary, items: [item({ part_id: 47, pn_std: "NEW" })] }); });
    await act(async () => { similar.resolve({ ...primary, similar_items: [item({ pn_std: "OLD" })] }); });
    expect(screen.queryByText("OLD")).toBeNull();
    expect(screen.getByRole("button", { name: "NEW" })).toBeVisible();
  });

  it.each(["主项改派", "不再唯一"])("确认补查冲突（%s）立即撤下精确项和自动打开的全景", async (change) => {
    const similar = deferred<unknown>();
    unifiedSearch.mockResolvedValueOnce({ ...emptyResp, exact: true, items: [item()], similar_deferred: true })
      .mockReturnValueOnce(similar.promise);
    renderAt("/parts?q=02311DYQ&group_id=7");
    await screen.findByText("型号全景：");
    expect(curLoc.search).toContain("part_id=42");
    await act(async () => { similar.resolve(change === "主项改派"
      ? { ...emptyResp, exact: true, items: [item({ part_id: 47 })] }
      : { ...emptyResp, ambiguous: true, items: [item(), item({ part_id: 47 })] }); });
    expect(screen.queryByText("精确匹配")).toBeNull();
    expect(screen.queryByRole("button", { name: "02311DYQ" })).toBeNull();
    expect(screen.queryByText("型号全景：")).toBeNull();
    expect(curLoc.search).not.toContain("part_id=");
    expect(curLoc.search).toContain("group_id=7");
    expect(screen.getByText("型号匹配已变化，重新搜索")).toBeVisible();
  });

  function mergedOverviewCase() {
    const similar = deferred<unknown>();
    const primary = { ...emptyResp, exact: true, items: [item()], total: 1 };
    const redirected = ovFix(56, "PN-B");
    const reassigned = { ...primary, items: [item({ part_id: 73, pn_std: "PN-C" })] };
    fetchOverview.mockImplementation(async ({ part_id }) => part_id === 42
      ? { ...redirected, part: { ...redirected.part, redirected_from: "02311DYQ" } }
      : ovFix(part_id, part_id === 56 ? "PN-B" : "PN-C"));
    unifiedSearch.mockResolvedValueOnce({ ...primary, similar_deferred: true })
      .mockReturnValueOnce(similar.promise).mockResolvedValueOnce(reassigned);
    return { similar, reassigned };
  }

  it.each(["不再唯一", "改指其他型号"])("自动全景合并重定向后补查%s，撤下合并目标并按新主项重搜", async (reason) => {
    const { similar, reassigned } = mergedOverviewCase();
    renderAt("/parts?q=02311DYQ&group_id=7");
    await waitFor(() => expect(curLoc.search).toContain("part_id=56"));
    expect(screen.getByText("PN-B")).toBeVisible();
    await act(async () => { similar.resolve(reason === "不再唯一" ? { ...emptyResp, ambiguous: true } : reassigned); });
    expect(screen.queryByText("PN-B")).toBeNull();
    expect(screen.queryByText("型号全景：")).toBeNull();
    expect(curLoc.search).not.toContain("part_id=");
    expect(curLoc.search).toContain("group_id=7");
    await clickAndFlush(screen.getByRole("button", { name: "型号匹配已变化，重新搜索" }));
    await waitFor(() => expect(curLoc.search).toContain("part_id=73"));
    expect(fetchOverview).toHaveBeenLastCalledWith({ part_id: 73 });
  });

  it.each(["初始深链", "主动重选", "手动打开合并目标"])("全景合并重定向后保留%s，补查冲突及重搜不覆盖用户选择", async (source) => {
    const { similar, reassigned } = mergedOverviewCase();
    renderAt("/parts?q=02311DYQ" + (source === "初始深链" ? "&part_id=42" : ""));
    await waitFor(() => expect(curLoc.search).toContain("part_id=56"));
    if (source === "主动重选") {
      await clickAndFlush(screen.getByRole("button", { name: "02311DYQ" }));
      await waitFor(() => expect(fetchOverview).toHaveBeenCalledTimes(2));
    } else if (source === "手动打开合并目标") {
      await act(async () => { nav("/parts?q=02311DYQ&part_id=56"); });
    }
    await waitFor(() => expect(curLoc.search).toContain("part_id=56"));
    await act(async () => { similar.resolve(reassigned); });
    expect(screen.getByText("PN-B")).toBeVisible();
    await clickAndFlush(screen.getByRole("button", { name: "型号匹配已变化，重新搜索" }));
    expect(curLoc.search).toContain("part_id=56");
    expect(screen.getByText("PN-B")).toBeVisible();
  });

  it("确认补查冲突和重搜时保留等待期间主动切换的其他型号深链", async () => {
    const similar = deferred<unknown>();
    const primary = { ...emptyResp, exact: true, items: [item()] };
    unifiedSearch.mockResolvedValueOnce({ ...primary, similar_deferred: true })
      .mockReturnValueOnce(similar.promise).mockResolvedValueOnce({ ...primary, items: [item({ part_id: 47 })] });
    fetchOverview.mockImplementation(async ({ part_id }) => ovFix(part_id, "PN-" + part_id));
    renderAt("/parts?q=02311DYQ");
    await screen.findByText("PN-42");
    await act(async () => { nav("/parts?q=02311DYQ&part_id=99"); });
    await screen.findByText("PN-99");
    await act(async () => { similar.resolve(emptyResp); });
    expect(screen.queryByText("精确匹配")).toBeNull();
    expect(screen.getByText("PN-99")).toBeVisible();
    await clickAndFlush(screen.getByRole("button", { name: "型号匹配已变化，重新搜索" }));
    expect(curLoc.search).toContain("part_id=99");
    expect(screen.getByText("PN-99")).toBeVisible();
  });

  it("确认补查冲突后迟到的自动全景不恢复已撤下的深链", async () => {
    const similar = deferred<unknown>();
    const overview = deferred<unknown>();
    fetchOverview.mockReturnValueOnce(overview.promise);
    unifiedSearch.mockResolvedValueOnce({ ...emptyResp, exact: true, items: [item()], similar_deferred: true })
      .mockReturnValueOnce(similar.promise);
    renderAt("/parts?q=02311DYQ");
    await waitFor(() => expect(fetchOverview).toHaveBeenCalled());
    await act(async () => { similar.resolve(emptyResp); });
    await act(async () => { overview.resolve(ovFix(99)); });
    expect(curLoc.search).not.toContain("part_id=");
    expect(screen.queryByText("型号全景：")).toBeNull();
  });

  it("补查发现型号归属变化时允许重新查主项", async () => {
    fetchOverview.mockImplementation(async ({ part_id }) => ovFix(part_id));
    const primary = { ...emptyResp, exact: true, items: [item()], total: 1, low_confidence: false };
    unifiedSearch.mockResolvedValueOnce({ ...primary, similar_deferred: true })
      .mockResolvedValueOnce({ ...primary, items: [item({ part_id: 47 })] })
      .mockResolvedValueOnce({ ...primary, items: [item({ part_id: 47 })] });
    renderAt("/parts?q=02311DYQ");
    await clickAndFlush(await screen.findByRole("button", { name: "型号匹配已变化，重新搜索" }));
    await waitFor(() => expect(curLoc.search).toContain("part_id=47"));
    expect(unifiedSearch.mock.calls[2][1].deferSimilar).toBe(true);
  });

  it("补查后主项不再唯一，重搜不保留旧全景", async () => {
    const primary = { ...emptyResp, exact: true, items: [item()], total: 1, low_confidence: false };
    unifiedSearch.mockResolvedValueOnce({ ...primary, similar_deferred: true })
      .mockResolvedValueOnce(emptyResp).mockResolvedValueOnce(emptyResp);
    renderAt("/parts?q=02311DYQ");
    await clickAndFlush(await screen.findByRole("button", { name: "型号匹配已变化，重新搜索" }));
    expect(curLoc.search).not.toContain("part_id=");
    expect(screen.queryByText("型号全景：")).toBeNull();
  });

  it("精确命中：唯一主结果自动开全景；相似候选只在'相似型号'区，不混排", async () => {
    unifiedSearch.mockResolvedValue({
      total: 1, page: 1, page_size: 20, exact: true, ambiguous: false, low_confidence: false,
      items: [item()],
      similar_items: [
        item({ part_id: 43, pn_std: "02311DYA", match_type: "fuzzy_pn",
               score: 0.8, match_reason: "PN相似0.80" }),
        item({ part_id: 44, pn_std: "02311DYB", match_type: "fuzzy_pn",
               score: 0.78, match_reason: "PN相似0.78" }),
      ],
    });
    renderAt("/parts?q=02311DYQ");
    await waitFor(() => expect(unifiedSearch).toHaveBeenCalled());
    // 主结果区 = 精确匹配卡；不渲染普通"搜索结果"表（相似 PN 不抢占精确结果）
    await screen.findByText("精确匹配");
    expect(screen.queryByText("搜索结果")).toBeNull();
    // 相似型号独立区域
    await screen.findByText("相似型号");
    expect(screen.getAllByText("02311DYA").length).toBeGreaterThan(0);
    // 自动打开唯一主结果（URL 带 part_id，replace 语义）
    await waitFor(() => expect(curLoc.search).toContain("part_id=42"));
    await screen.findByText("型号全景：");
    // 池身份展示
    expect(screen.getAllByText(/华为互通池/).length).toBeGreaterThan(0);
    const similarRegion = screen.getByLabelText("相似型号候选");
    const summary = screen.getByRole("region", { name: "型号摘要" });
    expect(similarRegion.compareDocumentPosition(summary) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await clickAndFlush(within(similarRegion).getByRole("button", { name: "02311DYA" }));
    expect(fetchOverview).toHaveBeenLastCalledWith({ part_id: 43 });
  });

  it("歧义（同写法多个型号）：明确警示，不自动打开", async () => {
    unifiedSearch.mockResolvedValue({
      total: 2, page: 1, page_size: 20, exact: false, ambiguous: true, low_confidence: false,
      items: [item({ pn_std: "AB-100", part_id: 51 }),
              item({ pn_std: "AB100", part_id: 52 })],
      similar_items: [],
    });
    renderAt("/parts?q=AB100");
    await screen.findByText("该写法命中多个型号（歧义）");
    expect(curLoc.search).not.toContain("part_id");
    expect(fetchOverview).not.toHaveBeenCalled();
  });
});
