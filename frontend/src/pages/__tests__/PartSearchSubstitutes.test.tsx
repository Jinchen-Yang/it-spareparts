import {
  clickAndFlush, curLoc, deferred, fetchOverview, nav, ovFix, renderAt,
} from "./PartSearchPage.fixtures";
import { act, fireEvent, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import api from "../../api";

vi.mock("../../components/pricing/PriceRefBadge", () => ({ default: () => null }));

const first = {
  ...ovFix(42, "PART-A"),
  substitutes: [{
    pn_std: "SUB-A", description: "直连", source: "manual",
    relation: "互替", via: null, stock_qty: 2,
  }],
};
const second = ovFix(77, "PART-B");
const input = () => screen.getByPlaceholderText("输入可替代的型号 (PN)");
const type = (value: string) => fireEvent.change(input(), { target: { value } });
const add = () => clickAndFlush(screen.getByText("添加替代料"));
async function remove() {
  const panel = screen.getByRole("region", { name: "替代料" });
  await clickAndFlush(within(panel).getByRole("button", { name: /解\s*除$/ }));
  const popup = await screen.findByRole("tooltip");
  await clickAndFlush(within(popup).getByRole("button", { name: /解\s*除$/ }));
}

beforeEach(() => {
  vi.mocked(api.post).mockReset().mockResolvedValue({ data: { created: true } });
  vi.mocked(api.delete).mockReset().mockResolvedValue({ data: { deleted: true } });
  fetchOverview.mockImplementation(async ({ part_id }) => part_id === 77 ? second : first);
});

describe("替代料写入归属", () => {
  const link = { pn_a: "PART-A", pn_b: "PART-B" };
  const aWithB = { ...first, substitutes: [{ ...first.substitutes[0], pn_std: "PART-B" }] };
  const bWithA = { ...second, substitutes: [{ ...first.substitutes[0], pn_std: "PART-A" }] };

  it.each(["添加", "解除"])("%s A ↔ B 后停留在 B，按回执刷新 B 并保留 B 的草稿和深链", async action => {
    const pending = deferred<{ data: typeof link & { created: boolean; deleted: boolean } }>();
    const adding = action === "添加";
    fetchOverview.mockResolvedValueOnce(adding ? first : aWithB)
      .mockResolvedValueOnce(adding ? second : bWithA)
      .mockResolvedValueOnce(adding ? bWithA : second);
    renderAt("/parts?part_id=42");
    await screen.findByText("PART-A");
    if (adding) {
      vi.mocked(api.post).mockReturnValueOnce(pending.promise);
      type("PART-B");
      await add();
    } else {
      vi.mocked(api.delete).mockReturnValueOnce(pending.promise);
      await remove();
    }
    act(() => nav("/parts?part_id=77&group_id=9"));
    await screen.findByText("PART-B");
    type("DRAFT-B");
    await act(async () => pending.resolve({ data: { ...link, created: true, deleted: true } }));
    expect(fetchOverview).toHaveBeenCalledTimes(3);
    expect(fetchOverview).toHaveBeenLastCalledWith({ part_id: 77 }, "admin-token");
    expect(curLoc.search).toBe("?part_id=77&group_id=9");
    expect(input()).toHaveValue("DRAFT-B");
    const related = screen.queryByRole("button", { name: "查看型号 PART-A" });
    if (adding) expect(related).toBeVisible();
    else expect(related).toBeNull();
    expect(screen.queryByText(/已添加替代料|已解除替代关系/)).toBeNull();
  });

  it.each(["先收到回执", "同一轮先收到查询"])("B 首次查询与 A 的写入并发，%s也要重读 B 的关系", async order => {
    const pending = deferred<{ data: typeof link & { created: boolean } }>();
    const slowB = deferred<typeof second>();
    fetchOverview.mockResolvedValueOnce(first).mockReturnValueOnce(slowB.promise).mockResolvedValueOnce(bWithA);
    vi.mocked(api.post).mockReturnValueOnce(pending.promise);
    renderAt("/parts?part_id=42");
    await screen.findByText("PART-A");
    type("PART-B");
    await add();
    act(() => nav("/parts?part_id=77"));
    if (order === "先收到回执") {
      await act(async () => pending.resolve({ data: { ...link, created: true } }));
      await act(async () => slowB.resolve(second));
    } else {
      await act(async () => {
        slowB.resolve(second);
        await slowB.promise;
        pending.resolve({ data: { ...link, created: true } });
      });
    }
    expect(fetchOverview).toHaveBeenCalledTimes(3);
    expect(fetchOverview.mock.calls[2][0]).toEqual({ part_id: 77 });
    expect(screen.getByRole("button", { name: "查看型号 PART-A" })).toBeVisible();
    expect(curLoc.search).toBe("?part_id=77");
  });

  it("解除已保存但查询失败时，持续提示并阻止重复提交，只读重试不清空草稿", async () => {
    const unavailable = { response: { status: 503 } };
    fetchOverview.mockResolvedValueOnce(aWithB).mockRejectedValueOnce(unavailable)
      .mockRejectedValueOnce(unavailable).mockResolvedValueOnce({ ...first, substitutes: [] });
    vi.mocked(api.delete).mockResolvedValueOnce({ data: { ...link, deleted: true } });
    renderAt("/parts?part_id=42");
    await screen.findByText("PART-A");
    type("DRAFT");
    await remove();
    const panel = within(screen.getByRole("region", { name: "替代料" }));
    const retry = () => clickAndFlush(panel.getByRole("button", { name: "重新读取替代料" }));
    expect(panel.getByText(/替代关系已保存，列表尚未刷新/)).toBeVisible();
    expect(panel.queryByRole("button", { name: /解\s*除$/ })).toBeNull();
    expect(panel.getByRole("button", { name: "添加替代料" })).toBeDisabled();
    fireEvent.keyDown(input(), { key: "Enter", code: "Enter", keyCode: 13 });
    await retry();
    expect(panel.getByText(/替代关系已保存，列表尚未刷新/)).toBeVisible();
    await retry();
    expect(api.delete).toHaveBeenCalledOnce();
    expect(api.post).not.toHaveBeenCalled();
    expect(fetchOverview).toHaveBeenCalledTimes(4);
    expect(fetchOverview).toHaveBeenLastCalledWith({ part_id: 42 }, "admin-token");
    expect(panel.queryByText(/替代关系已保存/)).toBeNull();
    expect(panel.queryByText("PART-B")).toBeNull();
    expect(panel.getByRole("button", { name: "添加替代料" })).toBeEnabled();
    expect(input()).toHaveValue("DRAFT");
  });

  it.each([
    ["添加", "成功"], ["解除", "成功"], ["添加", "失败"], ["解除", "失败"],
  ])("%s后切换型号，迟到%s不会改变新型号的全景、草稿和下一次提交", async (action, result) => {
    const pending = deferred<{ data: { created: boolean; deleted: boolean } }>();
    renderAt("/parts?part_id=42");
    await screen.findByText("PART-A");
    type("DRAFT-A");
    if (action === "添加") {
      vi.mocked(api.post).mockReturnValueOnce(pending.promise);
      await add();
      expect(api.post).toHaveBeenCalledOnce();
    } else {
      vi.mocked(api.delete).mockReturnValueOnce(pending.promise);
      await remove();
      expect(api.delete).toHaveBeenCalledOnce();
    }

    act(() => nav("/parts?part_id=77"));
    await screen.findByText("PART-B");
    expect(input()).toHaveValue("");
    type("DRAFT-B");
    await act(async () => {
      if (result === "成功") pending.resolve({ data: { created: true, deleted: true } });
      else pending.reject({ response: { data: { detail: "旧型号错误" } } });
    });
    expect(screen.queryByText(/已添加替代料|已解除替代关系|旧型号错误/)).toBeNull();
    expect(fetchOverview).toHaveBeenCalledTimes(2);
    expect(curLoc.search).toBe("?part_id=77");
    expect(screen.getByText("PART-B")).toBeVisible();
    expect(screen.queryByText("PART-A")).toBeNull();
    expect(input()).toHaveValue("DRAFT-B");
    await add();
    expect(api.post).toHaveBeenLastCalledWith("/substitutes", { pn_a: "PART-B", pn_b: "DRAFT-B" },
      { headers: { Authorization: "Bearer admin-token" } });
    expect(fetchOverview).toHaveBeenLastCalledWith({ part_id: 77 }, "admin-token");
    expect(fetchOverview).toHaveBeenCalledTimes(3);
    expect(input()).toHaveValue("");
  });

  it("切换到慢加载的 B 时立即移除 A 的编辑入口，A 的响应不能抢走 B 的查询序号", async () => {
    const delayedB = deferred<typeof second>();
    const delayedPost = deferred<{ data: { created: boolean } }>();
    fetchOverview.mockResolvedValueOnce(first).mockReturnValueOnce(delayedB.promise);
    vi.mocked(api.post).mockReturnValueOnce(delayedPost.promise);
    renderAt("/parts?part_id=42");
    await screen.findByText("PART-A");
    type("SUB-2");
    await add();
    act(() => nav("/parts?part_id=77&pn=PART-A"));
    expect(screen.queryByText("PART-A")).toBeNull();
    expect(screen.queryByText("添加替代料")).toBeNull();
    await act(async () => delayedPost.resolve({ data: { created: true } }));
    await act(async () => delayedB.resolve(second));
    expect(fetchOverview).toHaveBeenCalledTimes(2);
    expect(screen.getByText("PART-B")).toBeVisible();
    expect(input()).toHaveValue("");
  });

  it("采购可以正常解除当前型号的替代料，刷新原型号且保留未提交的新草稿", async () => {
    localStorage.setItem("role", "purchaser");
    fetchOverview.mockResolvedValueOnce(first).mockResolvedValueOnce({ ...first, substitutes: [] });
    renderAt("/parts?part_id=42");
    await screen.findByText("PART-A");
    type("DRAFT");
    await remove();
    expect(vi.mocked(api.delete).mock.calls[0][1]?.params).toEqual({ pn_a: "PART-A", pn_b: "SUB-A" });
    expect(fetchOverview).toHaveBeenCalledTimes(2);
    expect(fetchOverview).toHaveBeenLastCalledWith({ part_id: 42 }, "admin-token");
    expect(screen.queryByText("SUB-A")).toBeNull();
    expect(input()).toHaveValue("DRAFT");
  });

  it("按 PN 加载 B 期间 A 的关系已改变，后退到 A 时不会复用旧关系", async () => {
    const delayedB = deferred<typeof second>();
    const delayedDelete = deferred<{ data: { deleted: boolean } }>();
    fetchOverview.mockResolvedValueOnce(first).mockReturnValueOnce(delayedB.promise)
      .mockResolvedValueOnce({ ...first, substitutes: [] });
    vi.mocked(api.delete).mockReturnValueOnce(delayedDelete.promise);
    renderAt("/parts?part_id=42");
    await screen.findByText("PART-A");
    await remove();
    act(() => nav("/parts?pn=PART-B"));
    await act(async () => delayedDelete.resolve({ data: { deleted: true } }));
    expect(fetchOverview).toHaveBeenCalledTimes(2);
    act(() => nav(-1));
    await screen.findByText("PART-A");
    await act(async () => delayedB.resolve(second));
    expect(fetchOverview).toHaveBeenCalledTimes(3);
    expect(screen.queryByText("SUB-A")).toBeNull();
    expect(curLoc.search).toBe("?part_id=42");
  });

  it("写入后重读未完成即切慢 B 再回 A，重新获取关系且迟到数据不改变新草稿", async () => {
    const refresh = deferred<typeof first>();
    const delayedB = deferred<typeof second>();
    fetchOverview.mockResolvedValueOnce(first).mockReturnValueOnce(refresh.promise)
      .mockReturnValueOnce(delayedB.promise).mockResolvedValueOnce({ ...first, substitutes: [] });
    renderAt("/parts?part_id=42");
    await screen.findByText("PART-A");
    type("DRAFT");
    await remove();
    expect(fetchOverview).toHaveBeenCalledTimes(2);
    expect(input()).toHaveValue("DRAFT");
    act(() => nav("/parts?part_id=77"));
    expect(fetchOverview).toHaveBeenLastCalledWith({ part_id: 77 });
    act(() => nav(-1));
    await screen.findByText("PART-A");
    expect(fetchOverview).toHaveBeenCalledTimes(4);
    expect(fetchOverview).toHaveBeenLastCalledWith({ part_id: 42 });
    expect(screen.queryByText("SUB-A")).toBeNull();
    type("DRAFT-NEW");
    await act(async () => refresh.resolve(first));
    await act(async () => delayedB.resolve(second));
    expect(curLoc.search).toBe("?part_id=42");
    expect(screen.queryByText("SUB-A")).toBeNull();
    expect(input()).toHaveValue("DRAFT-NEW");
  });

  async function returnToFirst(action: "添加" | "解除") {
    const pending = deferred<{ data: { created: boolean; deleted: boolean } }>();
    renderAt("/parts?part_id=42");
    await screen.findByText("PART-A");
    type("SUB-2");
    if (action === "添加") {
      vi.mocked(api.post).mockReturnValueOnce(pending.promise);
      await add();
    } else {
      vi.mocked(api.delete).mockReturnValueOnce(pending.promise);
      await remove();
    }
    act(() => nav("/parts?part_id=77"));
    await screen.findByText("PART-B");
    act(() => nav(-1));
    await screen.findByText("PART-A");
    type("DRAFT-NEW");
    expect(fetchOverview).toHaveBeenCalledTimes(3);
    return pending;
  }

  it.each(["添加", "解除"] as const)("返回 A 后收到先前%s的成功回执，重读关系并保留新草稿", async action => {
    const pending = await returnToFirst(action);
    const substitutes = action === "添加" ? [{ ...first.substitutes[0], pn_std: "SUB-2" }] : [];
    fetchOverview.mockResolvedValueOnce({ ...first, substitutes });
    await act(async () => pending.resolve({ data: { created: true, deleted: true } }));
    expect(fetchOverview).toHaveBeenCalledTimes(4);
    expect(fetchOverview).toHaveBeenLastCalledWith({ part_id: 42 }, "admin-token");
    if (action === "添加") expect(screen.getByText("SUB-2")).toBeVisible();
    expect(screen.queryByText("SUB-A")).toBeNull();
    expect(curLoc.search).toBe("?part_id=42");
    expect(input()).toHaveValue("DRAFT-NEW");
    expect(screen.queryByText(/已添加替代料|已解除替代关系/)).toBeNull();
  });

  it("回到 A 后旧写失败不刷新也不提示", async () => {
    const pending = await returnToFirst("解除");
    await act(async () => pending.reject({ response: { data: { detail: "旧型号错误" } } }));
    expect(fetchOverview).toHaveBeenCalledTimes(3);
    expect(screen.queryByText("旧型号错误")).toBeNull();
    expect(input()).toHaveValue("DRAFT-NEW");
  });

  it("回到 A 后重读仍在路上时再次切 B，旧重读不能覆盖 B", async () => {
    const pending = await returnToFirst("添加");
    const refresh = deferred<typeof first>();
    fetchOverview.mockReturnValueOnce(refresh.promise);
    await act(async () => pending.resolve({ data: { created: true, deleted: true } }));
    expect(fetchOverview).toHaveBeenCalledTimes(4);
    expect(input()).toHaveValue("DRAFT-NEW");
    act(() => nav("/parts?part_id=77"));
    await screen.findByText("PART-B");
    type("DRAFT-B");
    await act(async () => refresh.resolve(first));
    expect(curLoc.search).toBe("?part_id=77");
    expect(screen.queryByText("PART-A")).toBeNull();
    expect(input()).toHaveValue("DRAFT-B");
  });

  it("回到 A 后重读暂时失败，不清除新草稿", async () => {
    const pending = await returnToFirst("添加");
    fetchOverview.mockRejectedValueOnce({ response: { status: 503 } });
    await act(async () => pending.resolve({ data: { created: true, deleted: true } }));
    expect(fetchOverview).toHaveBeenCalledTimes(4);
    expect(input()).toHaveValue("DRAFT-NEW");
  });

  it("回到 A 后重读发现失权，撤下全景", async () => {
    const pending = await returnToFirst("添加");
    fetchOverview.mockRejectedValueOnce({ response: { status: 403 } });
    await act(async () => pending.resolve({ data: { created: true, deleted: true } }));
    expect(screen.getByText(/型号访问权限已变化/)).toBeVisible();
    expect(screen.queryByText("PART-A")).toBeNull();
  });

  it("更换账号后不使用新会话提交旧草稿，也不刷新旧会话的写入结果", async () => {
    const delayedPost = deferred<{ data: { created: boolean } }>();
    vi.mocked(api.post).mockReturnValueOnce(delayedPost.promise);
    renderAt("/parts?part_id=42");
    await screen.findByText("PART-A");
    type("SUB-2");
    await add();
    localStorage.setItem("token", "other-token");
    await add();
    await act(async () => delayedPost.resolve({ data: { created: true } }));
    expect(api.post).toHaveBeenCalledOnce();
    expect(fetchOverview).toHaveBeenCalledOnce();
    expect(screen.queryByText("已添加替代料")).toBeNull();
  });
});
