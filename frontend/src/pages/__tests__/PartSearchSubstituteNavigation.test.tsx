import {
  clickAndFlush, curLoc, deferred, fetchOverview, nav, ovFix, renderAt,
} from "./PartSearchPage.fixtures";
import { act, fireEvent, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import api from "../../api";

vi.mock("../../components/pricing/PriceRefBadge", () => ({ default: () => null }));

const original = ovFix(42, "PART-A");
const updated = {
  ...original,
  substitutes: [{
    pn_std: "PART-B", description: "直连", source: "manual",
    relation: "互替", via: null, stock_qty: 2,
  }],
};
const receipt = { data: { pn_a: "PART-A", pn_b: "PART-B", created: true } };
const input = () => screen.getByPlaceholderText("输入可替代的型号 (PN)");

async function leaveAfterSubmit() {
  const write = deferred<typeof receipt>();
  vi.mocked(api.post).mockReturnValueOnce(write.promise);
  fetchOverview.mockResolvedValueOnce(original);
  renderAt("/parts?part_id=42&group_id=9");
  await screen.findByText("PART-A");
  fireEvent.change(input(), { target: { value: "PART-B" } });
  await clickAndFlush(screen.getByText("添加替代料"));
  expect(api.post).toHaveBeenCalledOnce();
  act(() => nav("/pool-analysis/9"));
  await screen.findByText("池分析页桩");
  return write;
}

describe("替代料跨菜单回执", () => {
  it("后退并重新加载 A 后才收到旧回执，刷新一次并保留新草稿", async () => {
    const write = await leaveAfterSubmit();
    fetchOverview.mockResolvedValueOnce(original).mockResolvedValueOnce(updated);
    act(() => nav(-1));
    await screen.findByText("PART-A");
    fireEvent.change(input(), { target: { value: "NEW-DRAFT" } });
    await act(async () => write.resolve(receipt));
    expect(fetchOverview).toHaveBeenCalledTimes(3);
    expect(fetchOverview).toHaveBeenLastCalledWith({ part_id: 42 }, "admin-token");
    expect(screen.getByRole("button", { name: "查看型号 PART-B" })).toBeVisible();
    expect(input()).toHaveValue("NEW-DRAFT");
    expect(curLoc.search).toBe("?part_id=42&group_id=9");
    expect(screen.queryByText("已添加替代料")).toBeNull();
  });

  it("离开时已收到回执，后退仅执行首次查询", async () => {
    const write = await leaveAfterSubmit();
    await act(async () => write.resolve(receipt));
    expect(fetchOverview).toHaveBeenCalledOnce();
    fetchOverview.mockResolvedValueOnce(updated);
    act(() => nav(-1));
    await screen.findByRole("button", { name: "查看型号 PART-B" });
    expect(fetchOverview).toHaveBeenCalledTimes(2);
  });

  it("后退时新查询尚未完成，收到旧回执只补查一次", async () => {
    const write = await leaveAfterSubmit();
    const slow = deferred<typeof original>();
    fetchOverview.mockReturnValueOnce(slow.promise).mockResolvedValueOnce(updated);
    act(() => nav(-1));
    await act(async () => write.resolve(receipt));
    expect(fetchOverview).toHaveBeenCalledTimes(2);
    await act(async () => slow.resolve(original));
    expect(fetchOverview).toHaveBeenCalledTimes(3);
    expect(screen.getByRole("button", { name: "查看型号 PART-B" })).toBeVisible();
  });

  it("跨菜单切换账号，旧会话回执不触发新账号查询或恢复编辑入口", async () => {
    const write = await leaveAfterSubmit();
    localStorage.setItem("token", "readonly-token");
    localStorage.setItem("role", "readonly");
    fetchOverview.mockResolvedValueOnce(original);
    act(() => nav(-1));
    await screen.findByText("PART-A");
    await act(async () => write.resolve(receipt));
    expect(fetchOverview).toHaveBeenCalledTimes(2);
    expect(screen.queryByText("添加替代料")).toBeNull();
    expect(screen.queryByText("已添加替代料")).toBeNull();
  });
});
