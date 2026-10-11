// @vitest-environment jsdom
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import CloudServiceProvider, { useCloudService } from "../components/CloudServiceProvider";
import { announceCloudServicePause, getCloudServiceStatus, type CloudServiceStatus } from "../api/cloud-service";
vi.mock("../api/cloud-service", async (original) => ({ ...await original<typeof import("../api/cloud-service")>(), getCloudServiceStatus: vi.fn() }));
const ready: CloudServiceStatus = { state: "ready", reason_code: null, message: "正常", paused_at: null, next_probe_at: null, last_probe_at: null, recovered_at: null };
const paused: CloudServiceStatus = { ...ready, state: "paused", reason_code: "debt", message: "云账号欠费，等待恢复" };
function State() { return <output data-testid="state">{useCloudService()?.state || "unknown"}</output>; }
beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { cleanup(); vi.useRealTimers(); vi.resetAllMocks(); });

it("读取失败保留暂停，只有后台确认ready才解除提示", async () => {
  vi.mocked(getCloudServiceStatus).mockResolvedValueOnce(paused).mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce(ready);
  render(<CloudServiceProvider><State /></CloudServiceProvider>);
  await act(async () => {});
  expect(screen.getByText("云账号欠费，等待恢复")).toBeTruthy();
  await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
  expect(screen.getByTestId("state").textContent).toBe("paused");
  await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
  expect(screen.getByTestId("state").textContent).toBe("ready");
  expect(screen.queryByText("云账号欠费，等待恢复")).toBeNull();
});

it("请求报告欠费立即提示并取消过时的正常响应，卸载不再轮询", async () => {
  let complete!: (value: CloudServiceStatus) => void;
  vi.mocked(getCloudServiceStatus).mockReturnValueOnce(new Promise((resolve) => { complete = resolve; })).mockResolvedValueOnce(paused);
  const view = render(<CloudServiceProvider><State /></CloudServiceProvider>);
  const firstSignal = vi.mocked(getCloudServiceStatus).mock.calls[0][0];
  await act(async () => { announceCloudServicePause(paused.message); });
  expect(firstSignal?.aborted).toBe(true);
  await act(async () => { complete(ready); });
  expect(screen.getByTestId("state").textContent).toBe("paused");
  view.unmount();
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  expect(getCloudServiceStatus).toHaveBeenCalledTimes(2);
});
