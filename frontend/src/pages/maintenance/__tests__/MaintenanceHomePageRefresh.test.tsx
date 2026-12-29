import {
  getBoardProjects, searchBoardProjects, lastArg, row, page, renderPage, observeScroll,
} from "./MaintenanceHomePage.fixtures";
import { act, fireEvent, render, screen, waitFor } from "../../../test/antdRender";
import { MemoryRouter, Routes, Route, useNavigate } from "react-router-dom";
import { quantities } from "../../../test/maintenanceQuantities";
import { MAINTENANCE_CHANGED_STORAGE_KEY } from "../../../utils/maintenanceRefresh";
import { describe, expect, it, vi } from "vitest";
import MaintenanceHomePage from "../MaintenanceHomePage";

describe("项目墙分页、位置恢复与权限变化", () => {
  it("已加载两页的卡墙只发一次整段刷新，接着从第 3 页加载", async () => {
    const intersect = observeScroll();
    getBoardProjects.mockImplementation(({ page: current, page_size }) => Promise.resolve({
      data: { ...page([]).data, page: current, page_size, total: 60,
        rows: page_size === 40 ? [row("p1", "更新一"), row("p2", "更新二")] : [row("p" + current)] },
    }));
    renderPage();
    await screen.findByText("p1");
    await act(async () => { intersect(); intersect(); });
    await screen.findByText("p2");
    // 等刷新提交并重新绑定滚动观察器后，再模拟用户滚动。
    await act(async () => {
      window.dispatchEvent(new StorageEvent("storage", { key: MAINTENANCE_CHANGED_STORAGE_KEY, newValue: "101" }));
    });
    await screen.findByText("更新二");
    expect(screen.getByText("更新一")).toBeInTheDocument();
    await act(async () => { intersect(); });
    await screen.findByText("p3");
    expect(getBoardProjects.mock.calls.map(([x]) => [x.page, x.page_size])).toEqual([
      [1, 20], [2, 20], [1, 40], [3, 20],
    ]);
  });

  it("从项目面板返回时重新读取已浏览范围并恢复滚动位置", async () => {
    const intersect = observeScroll();
    const scroll = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
    vi.stubGlobal("scrollY", 560);
    function Detail() {
      const navigate = useNavigate();
      return <button onClick={() => navigate(-1)}>返回卡墙</button>;
    }
    try {
      getBoardProjects.mockImplementation(({ page: current, page_size }) => Promise.resolve({
        data: { ...page([]).data, page: current, page_size, total: 40,
          rows: page_size === 40 ? [row("p2", "返回后新数据")] : [row("p" + current)] },
      }));
      render(<MemoryRouter initialEntries={["/maintenance"]}><Routes>
        <Route path="/maintenance" element={<MaintenanceHomePage />} />
        <Route path="/maintenance/projects/:projectId" element={<Detail />} />
      </Routes></MemoryRouter>);
      await screen.findByText("p1");
      await act(async () => { intersect(); });
      await screen.findByText("p2");
      fireEvent.click(screen.getAllByText("进入面板")[1]);
      fireEvent.click(await screen.findByText("返回卡墙"));
      expect(await screen.findByText("返回后新数据")).toBeInTheDocument();
      expect(screen.queryByText("p1")).toBeNull();
      expect(scroll).toHaveBeenCalledWith(0, 560);
    } finally {
      scroll.mockRestore();
      vi.unstubAllGlobals();
    }
  });

  it("其他页面登记成功后重读已加载的各页和数量，保留搜索条件与输入草稿", async () => {
    const intersect = observeScroll();
    let updated = false;
    searchBoardProjects.mockImplementation(({ page: current }) => Promise.resolve({
      data: { ...page([]).data, page: current, total: 40, rows: [{
        ...row(`p${current}`, `第${current}页项目`), quantity_summary: updated ? quantities : null,
      }] },
    }));
    render(<MemoryRouter initialEntries={["/maintenance?q=committed"]}><MaintenanceHomePage /></MemoryRouter>);
    expect(await screen.findByText("第1页项目")).toBeInTheDocument();
    await act(async () => { intersect(); });
    expect(await screen.findByText("第2页项目")).toBeInTheDocument();
    const input = screen.getByLabelText("项目关键词");
    fireEvent.change(input, { target: { value: "草稿" } });
    updated = true;
    window.dispatchEvent(new StorageEvent("storage", { key: MAINTENANCE_CHANGED_STORAGE_KEY, newValue: "123" }));
    await waitFor(() => expect(screen.getAllByText("待返旧件 3")).toHaveLength(2));
    expect(searchBoardProjects.mock.calls.map(([params]) => [params.q, params.page])).toEqual([
      ["committed", 1], ["committed", 2], ["committed", 1], ["committed", 2],
    ]);
    expect(input).toHaveValue("草稿");
    expect(getBoardProjects).not.toHaveBeenCalled();
  });

  it.each([
    [401, undefined],
    [403, undefined],
    [404, undefined],
    [422, "sort_requires_cost_permission"],
    [422, "cost_contract_permission_required"],
  ])("续页拒绝访问（%i %s）立即撤下旧金额、项目及上传操作", async (status, code) => {
    localStorage.setItem("permissions", JSON.stringify({
      data_purchase_cost: true, data_profit: true, action_maintenance_expense_collection_upload: true,
    }));
    const intersect = observeScroll();
    getBoardProjects.mockResolvedValueOnce({
      data: { ...page([row("old", "撤权前项目")]).data, total: 40, business_type_hidden: 8 },
    }).mockRejectedValueOnce({ response: { status, data: { detail: { code } } } });
    renderPage();
    await screen.findByText("撤权前项目");
    expect(screen.getByText(/备件成本 .*565/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /上传覆盖/ })).toBeInTheDocument();
    await act(async () => { intersect(); });
    expect(screen.queryByText("撤权前项目")).toBeNull();
    expect(screen.queryByText(/备件成本 .*565/)).toBeNull();
    expect(screen.queryByText(/已隐藏 8/)).toBeNull();
    expect(screen.queryByRole("button", { name: /上传覆盖/ })).toBeNull();
    expect(screen.queryByText("进入面板")).toBeNull();
    expect(screen.getByText(/权限/)).toBeInTheDocument();
  });

  it.each(["金额受限", "同数量换范围"])("续页正常返回但%s时，不与旧卡片拼接", async (reason) => {
    const intersect = observeScroll();
    const before = reason === "金额受限" ? {} : { access_revision: "old" };
    const after = reason === "金额受限" ? {} : { access_revision: "new" };
    const second = row("new", "新范围第二页");
    getBoardProjects.mockResolvedValueOnce({
      data: { ...page([row("old", "原范围第一页")]).data, ...before, total: 40 },
    }).mockResolvedValueOnce({
      data: { ...page([reason === "金额受限" ? {
        ...second, contract_amount_inc_tax: { state: "restricted", value: null, as_of: null },
      } : second]).data, ...after, page: 2, total: 40 },
    });
    renderPage();
    await screen.findByText("原范围第一页");
    await act(async () => { intersect(); });
    expect(screen.queryByText("原范围第一页")).toBeNull();
    expect(screen.queryByText("新范围第二页")).toBeNull();
    expect(screen.queryByText("进入面板")).toBeNull();
  });

  it.each(["切换账号", "收回上传权限"])("续页等待期间%s，旧响应和已加载项目一并失效", async (change) => {
    const intersect = observeScroll();
    localStorage.setItem("token", "first");
    localStorage.setItem("permissions", JSON.stringify({ action_maintenance_expense_collection_upload: true }));
    let resolve!: (value: unknown) => void;
    getBoardProjects.mockResolvedValueOnce({
      data: { ...page([row("old", "原账号项目")]).data, total: 40 },
    }).mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
    renderPage();
    await screen.findByText("原账号项目");
    await act(async () => { intersect(); });
    if (change === "切换账号") localStorage.setItem("token", "second");
    else localStorage.setItem("permissions", "{}");
    await act(async () => { resolve({ data: { ...page([row("late", "原账号迟到项目")]).data, total: 40 } }); });
    expect(screen.queryAllByText(/原账号/)).toHaveLength(0);
    expect(screen.queryByText("进入面板")).toBeNull();
  });

  it("同总数换序后重读到目标页，再接着翻页，不重复或漏掉跨页项目", async () => {
    const intersect = observeScroll();
    const result = (ids: string[], revision: string, current: number, size = 20) => ({
      data: { ...page(ids.map(id => row(id, revision + id))).data, page: current, page_size: size,
        total: 60, access_revision: "same", business_revision: revision },
    });
    getBoardProjects.mockResolvedValueOnce(result(["A"], "原", 1))
      .mockResolvedValueOnce(result(["A"], "新", 2))
      .mockResolvedValueOnce(result(["B", "A"], "新", 1, 40))
      .mockResolvedValueOnce(result(["C"], "新", 3));
    renderPage();
    await screen.findByText("原A");
    await act(async () => { intersect(); });
    expect(screen.queryByText("原A")).toBeNull();
    expect(screen.getAllByText(/^新[AB]$/).map(node => node.textContent)).toEqual(["新B", "新A"]);
    await act(async () => { intersect(); });
    expect(screen.getByText("新C")).toBeInTheDocument();
    expect(getBoardProjects.mock.calls.map(([arg]) => [arg.page, arg.page_size]))
      .toEqual([[1, 20], [2, 20], [1, 40], [3, 20]]);
  });

  it("搜索同总数换序连续发生时只自动重读一次，手动重试仍读取完整前缀", async () => {
    const intersect = observeScroll();
    const result = (current: number, revision: string) => ({
      data: { ...page([row(revision + current)]).data, page: current, total: 40, business_revision: revision },
    });
    searchBoardProjects.mockResolvedValueOnce(result(1, "A")).mockResolvedValueOnce(result(2, "B"))
      .mockResolvedValueOnce(result(1, "B")).mockResolvedValueOnce(result(2, "C"))
      .mockResolvedValueOnce(result(1, "C")).mockResolvedValueOnce(result(2, "C"));
    render(<MemoryRouter initialEntries={["/maintenance?q=test"]}><MaintenanceHomePage /></MemoryRouter>);
    await screen.findByText("A1");
    await act(async () => { intersect(); intersect(); });
    expect(searchBoardProjects.mock.calls.map(([arg]) => arg.page)).toEqual([1, 2, 1, 2]);
    expect(screen.queryAllByText(/^[BC][12]$/)).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: /重\s*试/ }));
    await screen.findByText("C2");
    expect(screen.getByText("C1")).toBeInTheDocument();
    expect(screen.queryByText("A1")).toBeNull();
    expect(searchBoardProjects.mock.calls.map(([arg]) => [arg.q, arg.page]))
      .toEqual([1, 2, 1, 2, 1, 2].map(n => ["test", n]));
  });

  it("翻页时项目数量变化，从第一页重新取当前范围", async () => {
    const intersect = observeScroll();
    getBoardProjects.mockResolvedValueOnce({
      data: { ...page([row("old", "原范围第一页")]).data, total: 40 },
    }).mockResolvedValueOnce({ data: { ...page([]).data, page: 2, total: 1 } })
      .mockResolvedValueOnce(page([row("new", "新范围第一页")]));
    renderPage();
    await screen.findByText("原范围第一页");
    await act(async () => { intersect(); });
    expect(screen.queryByText("原范围第一页")).toBeNull();
    expect(screen.getByText("新范围第一页")).toBeInTheDocument();
    expect(getBoardProjects.mock.calls.map(([x]) => x.page)).toEqual([1, 2, 1]);
  });

  it("搜索结果逐页刷新中途降权，丢弃已取到的旧权限页和整个旧列表", async () => {
    const intersect = observeScroll();
    const result = (current: number, revision: string) => ({
      data: { ...page([row("p" + current, revision + "项目" + current)]).data,
        page: current, total: 40, access_revision: revision },
    });
    searchBoardProjects.mockResolvedValueOnce(result(1, "原")).mockResolvedValueOnce(result(2, "原"))
      .mockResolvedValueOnce(result(1, "原")).mockResolvedValueOnce(result(2, "新"));
    render(<MemoryRouter initialEntries={["/maintenance?q=test"]}><MaintenanceHomePage /></MemoryRouter>);
    await screen.findByText("原项目1");
    await act(async () => { intersect(); });
    await screen.findByText("原项目2");
    window.dispatchEvent(new StorageEvent("storage", { key: MAINTENANCE_CHANGED_STORAGE_KEY, newValue: "123" }));
    await waitFor(() => expect(searchBoardProjects).toHaveBeenCalledTimes(4));
    expect(screen.queryByText(/原项目|新项目/)).toBeNull();
    expect(screen.queryByText("进入面板")).toBeNull();
  });

  it("刷新遇到临时网络故障，保留原项目并可整段重试", async () => {
    getBoardProjects.mockResolvedValueOnce(page([row("before", "刷新前项目")]))
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(page([row("after", "恢复后项目")]));
    renderPage();
    await screen.findByText("刷新前项目");
    window.dispatchEvent(new StorageEvent("storage", { key: MAINTENANCE_CHANGED_STORAGE_KEY, newValue: "456" }));
    await screen.findByText("项目列表加载失败");
    expect(screen.getByText("刷新前项目")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /重\s*试/ }));
    await screen.findByText("恢复后项目");
    expect(screen.queryByText("刷新前项目")).toBeNull();
  });

  it("续页失败保留已加载卡片，重试同页后继续加载且不重复卡片", async () => {
    const intersect = observeScroll();
    let failed = false;
    getBoardProjects.mockImplementation((params: { page: number }) => {
      if (params.page === 2 && !failed) {
        failed = true;
        return Promise.reject(new Error("network unavailable"));
      }
      return Promise.resolve({
        data: { ...page([]).data, rows: [row(`p${params.page}`, `第${params.page}页项目`)], total: 60 },
      });
    });
    renderPage();
    expect(await screen.findByText("第1页项目")).toBeInTheDocument();
    await act(async () => { intersect(); });
    expect(getBoardProjects.mock.calls.map(([params]) => params.page)).toEqual([1, 2]);

    expect(await screen.findByText("项目列表加载失败")).toBeInTheDocument();
    expect(screen.getByText("第1页项目")).toBeInTheDocument();
    expect(screen.queryByText("已到底")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /重\s*试/ }));

    expect(await screen.findByText("第2页项目")).toBeInTheDocument();
    expect(screen.getAllByText("第1页项目")).toHaveLength(1);
    expect(getBoardProjects.mock.calls.map(([params]) => params.page)).toEqual([1, 2, 2]);
    await act(async () => { intersect(); });
    expect(await screen.findByText("第3页项目")).toBeInTheDocument();
    expect(lastArg(getBoardProjects)).toMatchObject({ page: 3 });
  });
});
