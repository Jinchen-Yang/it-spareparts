// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ConfigProvider } from "antd";
import StockPanel from "../components/StockPanel";
import type { Sku } from "../api";

beforeEach(() => {
  vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: false, addListener: vi.fn(), removeListener: vi.fn() })));
  const original = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => original(element));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it.each([false, true])("普通员工流水显示姓名，未匹配或姓名请求失败(%s)时保留编号", async (failed) => {
  const paths: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input); paths.push(path);
    if (path === "/api/catalog-tasks/assignees") return new Response(JSON.stringify(failed ? { detail: "姓名暂不可用" } : { items: [{ id: "active-id", display_name: "合成员工甲" }] }), { status: failed ? 503 : 200 });
    if (path.startsWith("/api/sku/sku/ledger?")) return new Response(JSON.stringify({ items: ["active-id", "inactive-id"].map((operator_id) => ({ id: operator_id, operator_id, kind: "adjust", qty: 1, balance_after: 2, reason: "合成盘点", created_at: "2026-10-20T00:00:00Z" })), total: 2 }));
    throw new Error(`禁止请求：${path}`);
  }));
  render(<ConfigProvider theme={{ token: { motion: false } }}><StockPanel sku={{ id: "sku", grade: "good" } as Sku} onChanged={vi.fn()} onReload={vi.fn()} /></ConfigProvider>);
  expect(paths).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "数量流水" }));
  expect(await screen.findByText(failed ? "姓名未知（编号：active-id）" : "合成员工甲")).toBeTruthy();
  expect(screen.getByText("姓名未知（编号：inactive-id）")).toBeTruthy();
  expect(screen.getByRole("columnheader", { name: "操作人" })).toBeTruthy();
  expect(paths.some((path) => path.startsWith("/api/users"))).toBe(false);
});
