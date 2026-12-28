import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "../../../../test/antdRender";
import { api } from "../../../../api";
import { ReturnHandoffs } from "../ReturnHandoffs";

vi.mock("../../../../api", () => ({ api: { get: vi.fn(), post: vi.fn() } }));
const receipt = {
  receipt_id: "line/1", version: 3, line_status: "active", return_type: "replaced" as const,
  pn: "PN-A", head_no: "RK-1", condition: "成品",
};
const handoff = {
  handoff_id: "handoff-1", pn: "PN-A", condition: "成品", qty: 2, received_qty: 0, remaining_qty: 2,
  version: 7, status: "pending", updated_at: "2026-12-24T01:00:00Z",
};
const snapshot = { receipt_version: 3, available_qty: 2, handoffs: [] };
const url = "/maintenance/return-receipts/line%2F1/handoffs";
const click = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }));
beforeEach(() => {
  vi.stubEnv("VITE_UNIFIED_MODE", "true");
  vi.stubEnv("VITE_RETURN_HANDOFFS_ENABLED", "true");
  vi.mocked(api.get).mockResolvedValue({ data: snapshot });
});
afterEach(() => { cleanup(); vi.unstubAllEnvs(); vi.resetAllMocks(); });

it("独立模式、未分类、未使用和作废行没有交接入口", () => {
  vi.stubEnv("VITE_UNIFIED_MODE", "false");
  const view = render(<ReturnHandoffs receipt={receipt} canManage />);
  expect(screen.queryByText("返件交接")).toBeNull();
  vi.stubEnv("VITE_UNIFIED_MODE", "true");
  vi.stubEnv("VITE_RETURN_HANDOFFS_ENABLED", undefined);
  view.rerender(<ReturnHandoffs receipt={receipt} canManage />);
  expect(screen.queryByText("返件交接")).toBeNull();
  vi.stubEnv("VITE_RETURN_HANDOFFS_ENABLED", "true");
  for (const change of [{ return_type: null }, { return_type: "unused" as const }, { line_status: "voided" }]) {
    view.rerender(<ReturnHandoffs receipt={{ ...receipt, ...change }} canManage />);
    expect(screen.queryByText("返件交接")).toBeNull();
  }
  expect(api.get).not.toHaveBeenCalled();
});

it("按实收行限量，未知结果回查，复核后原键原量重试", async () => {
  vi.mocked(api.post).mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ data: handoff });
  render(<ReturnHandoffs receipt={receipt} canManage />);
  await click("返件交接");
  const qty = await screen.findByLabelText("交接数量");
  fireEvent.change(qty, { target: { value: "3" } });
  expect(screen.getByRole("button", { name: "发起交接" }).hasAttribute("disabled")).toBe(true);
  fireEvent.change(qty, { target: { value: "2" } });
  await click("发起交接");
  await click("确认交接");
  const retry = await screen.findByRole("button", { name: "按原请求重试" });
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(url, { version: 3, qty: 2, idempotency_key: expect.any(String) }, expect.any(Object));
  vi.mocked(api.get).mockResolvedValue({ data: { ...snapshot, available_qty: 0, handoffs: [handoff] } });
  fireEvent.click(retry);
  await screen.findByText("待收");
  expect(vi.mocked(api.post).mock.calls[1]).toEqual(vi.mocked(api.post).mock.calls[0]);
});

it("仅待收单可撤回，使用交接版本，保留部分核收和拒收数量", async () => {
  vi.mocked(api.get).mockResolvedValue({ data: { ...snapshot, handoffs: [
    handoff, { ...handoff, handoff_id: "other", status: "rejected", received_qty: 1, remaining_qty: 0 },
  ] } });
  vi.mocked(api.post).mockResolvedValue({ data: { ...handoff, status: "withdrawn" } });
  render(<ReturnHandoffs receipt={receipt} canManage />);
  await click("返件交接");
  await screen.findByText(/已收 1 件.*拒收 1 件/);
  await click("撤回交接");
  await click("确认撤回");
  expect(api.post).toHaveBeenCalledWith(url + "/handoff-1/withdraw", { version: 7, idempotency_key: expect.any(String) }, expect.any(Object));
});

it("回查失败不再开放写操作，刷新后仅显示服务端已核实的状态", async () => {
  vi.mocked(api.get).mockRejectedValueOnce(new Error("unavailable")).mockResolvedValue({
    data: { ...snapshot, available_qty: 0, unavailable_reason: "已全部交接", handoffs: [
      { ...handoff, status: "partial", received_qty: 1, remaining_qty: 1 },
    ] },
  });
  render(<ReturnHandoffs receipt={receipt} canManage />);
  await click("返件交接");
  await screen.findByText(/交接状态读取失败/);
  expect(screen.queryByLabelText("交接数量")).toBeNull();
  await click("刷新状态");
  await screen.findByText("部分核收");
  expect(screen.queryByLabelText("交接数量")).toBeNull();
  expect(screen.queryByText("撤回交接")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

it.each([[false, 3], [true, 4]] as const)("只读或来源版本过期时仅查询（管理权限 %s，版本 %i）", async (canManage, version) => {
  vi.mocked(api.get).mockResolvedValue({ data: { ...snapshot, receipt_version: version, handoffs: [handoff] } });
  render(<ReturnHandoffs receipt={receipt} canManage={canManage} />);
  await click("返件交接");
  await screen.findByText("待收");
  expect(screen.queryByLabelText("交接数量")).toBeNull();
  expect(screen.queryByText("撤回交接")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});
