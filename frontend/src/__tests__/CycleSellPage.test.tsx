// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, configure, render, screen } from "@testing-library/react";
import { ConfigProvider } from "antd";
import CycleSellPage from "../pages/CycleSellPage";

const delivery = {
  delivery_id: "550e8400-e29b-41d4-a716-446655440000",
  part_id: 101,
  condition_bucket: "good" as const,
  pn_display: "MZ7LH960",
  qty: 4,
  qty_on_hand: 9,
  buyable: true,
  list_price_cents: null,
  publish_status: "held",
  status: "applied",
  block_code: null,
};

beforeEach(() => {
  configure({ asyncUtilTimeout: 10_000 });
  const computedStyle = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computedStyle(element));
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("维修可买列出这一笔的件数", async () => {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path === "/api/cycle-sell/settings") return Response.json({ operator_user_id: null });
    if (path.startsWith("/api/users?")) return Response.json({ items: [], total: 0, page: 1, page_size: 100 });
    if (path.startsWith("/api/cycle-sell/deliveries?")) {
      return Response.json({ items: [delivery], total: 1, page: 1, page_size: 50 });
    }
    throw new Error(`未登记请求：${path}`);
  }));
  render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <CycleSellPage />
    </ConfigProvider>,
  );
  expect(await screen.findByRole("columnheader", { name: "本笔" })).toBeTruthy();
  expect(screen.getByRole("cell", { name: "4" })).toBeTruthy();
  expect(screen.getByRole("cell", { name: "9" })).toBeTruthy();
}, 30_000);
