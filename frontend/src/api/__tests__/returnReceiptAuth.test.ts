import { expect, it, vi } from "vitest";
import { api } from "../../api";
import { createReturnReceipt, updateReturnReceipt, voidReturnReceipt } from "../maintenanceOperations";
import { createHandoff, withdrawHandoff } from "../returnHandoffs";
import type { InternalAxiosRequestConfig } from "axios";

it.each([
  ["登记", () => createReturnReceipt("p1", { pn: "PN-A", qty: 1 })],
  ["修改", () => updateReturnReceipt("r1", { version: 2, reason: "修正", qty: 2 })],
  ["作废", () => voidReturnReceipt("r1", { version: 2, reason: "重复" })],
  ["发起交接", () => createHandoff("r1", { version: 2, idempotency_key: "create", qty: 1 })],
  ["撤回交接", () => withdrawHandoff("r1", "h1", { version: 3, idempotency_key: "withdraw" })],
] as const)("%s请求不会在异步拦截器中换用其他标签的新会话", async (_, submit) => {
  const original = api.defaults.adapter;
  const adapter = vi.fn(async (config: InternalAxiosRequestConfig) => ({
    config, data: {}, headers: {}, status: 200, statusText: "OK",
  }));
  try {
    api.defaults.adapter = adapter;
    localStorage.setItem("token", "original");
    const request = submit();
    localStorage.setItem("token", "new");
    await request;
    expect(adapter.mock.calls[0][0].headers.Authorization).toBe("Bearer original");
  } finally {
    api.defaults.adapter = original;
    localStorage.clear();
  }
});
