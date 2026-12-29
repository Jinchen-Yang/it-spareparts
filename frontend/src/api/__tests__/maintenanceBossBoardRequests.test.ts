import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  BOARD_BUSINESS_TYPE_CODES,
  BOARD_BUSINESS_TYPE_LABELS,
  UNASSIGNED_BUCKET,
  boardBusinessTypeParam,
  downloadBoardProjectsExport,
  getBoardAttention,
  getBoardHealth,
  getBoardOrderLines,
  getBoardProject,
  getBoardProjectOrders,
  getBoardProjects,
  getBoardSummary,
  getQuantityReview,
  searchBoardProjects,
} from "../maintenanceBossBoard";

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../../api", () => ({ api: { get, post } }));

const base = "/maintenance/boss-board";
beforeEach(() => vi.resetAllMocks());

describe("维保看板客户端契约", () => {
  it("保留概览的时间范围、默认关注数量及未归属桶", () => {
    const params = { from: "2026-01-01", to: "2026-03-31" };
    getBoardHealth();
    getBoardSummary(params);
    getBoardAttention();
    getBoardAttention(20);
    getBoardProject(UNASSIGNED_BUCKET);
    expect(get.mock.calls).toEqual([
      [base + "/health"],
      [base + "/summary", { params }],
      [base + "/attention", { params: { limit: 10 } }],
      [base + "/attention", { params: { limit: 20 } }],
      [base + "/projects/unassigned"],
    ]);
  });

  it("全选和空选均不过滤，部分选择稳定排序，列表和搜索保留相同筛选", () => {
    expect(BOARD_BUSINESS_TYPE_CODES).toEqual(["overall", "spare", "computing", "refit", "other", "unlabeled"]);
    expect(BOARD_BUSINESS_TYPE_LABELS.unlabeled).toBe("未标注");
    expect(boardBusinessTypeParam(BOARD_BUSINESS_TYPE_CODES)).toBe("all");
    expect(boardBusinessTypeParam([])).toBe("all");
    const selection: typeof BOARD_BUSINESS_TYPE_CODES = ["unlabeled", "overall"];
    const business_type = boardBusinessTypeParam(selection);
    expect(business_type).toBe("overall,unlabeled");
    expect(selection).toEqual(["unlabeled", "overall"]);
    const params = { page: 2, page_size: 35, business_type, lifecycle: "ongoing", sort: "name" };
    getBoardProjects(params);
    searchBoardProjects({ ...params, q: "负责人" });
    expect(get).toHaveBeenCalledWith(base + "/projects", { params });
    expect(post).toHaveBeenCalledWith(base + "/projects/search", { ...params, q: "负责人" });
  });

  it("项目及单据 ID 只编码一次，按合同分页时仍提交当前选中单据", () => {
    const params = { page: 2, page_size: 10, contract_no: "XSDD-1", selected_source_order_id: "A#2" };
    const lines = { page: 3, page_size: 15 };
    getBoardProject("P/1");
    getBoardProjectOrders("P/1", params);
    getBoardOrderLines("A#2", lines);
    expect(get.mock.calls).toEqual([
      [base + "/projects/P%2F1"],
      [base + "/projects/P%2F1/orders", { params }],
      [base + "/orders/A%232/lines", { params: lines }],
    ]);
  });

  it("保留服务端受限状态并原样传递拒绝响应", async () => {
    const restricted = { data: { rows: [{ kind: "restricted", qty: null }], can_view_demands: false } };
    const denial = { response: { status: 403 } };
    get.mockResolvedValueOnce(restricted).mockRejectedValueOnce(denial);
    await expect(getQuantityReview("P/1")).resolves.toBe(restricted);
    expect(get).toHaveBeenCalledWith(base + "/projects/P%2F1/quantity-review");
    await expect(getBoardProject("P/1")).rejects.toBe(denial);
    expect(get).toHaveBeenCalledTimes(2);
  });

  it.each([
    ["attachment; filename=safe.xlsx; filename*=UTF-8''%G1", "safe.xlsx"],
    [undefined, "maintenance-projects.xlsx"],
  ])("导出文件名不可解析时回退，保留字段及筛选条件 (%s)", async (header, filename) => {
    const blob = new Blob(["xlsx"]);
    post.mockResolvedValueOnce({ data: blob, headers: { "content-disposition": header } });
    const body = { fields: ["project_name"], business_type: "unlabeled" };
    await expect(downloadBoardProjectsExport(body)).resolves.toEqual({ blob, filename });
    expect(post).toHaveBeenCalledWith(base + "/projects/export", body, { responseType: "blob" });
  });
});
