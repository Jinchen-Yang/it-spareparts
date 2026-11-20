// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, configure, render, screen } from "@testing-library/react";
import { ConfigProvider } from "antd";
import CycleSellPage from "../pages/CycleSellPage";
import { setCsrfToken } from "../api";
import { MemoryRouter } from "react-router-dom";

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
  setCsrfToken("synthetic");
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
  setCsrfToken(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function stubFetch(options: { delivery?: typeof delivery } = {}) {
  const theDelivery = options.delivery ?? delivery;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path === "/api/cycle-sell/settings") return Response.json({ operator_user_id: null });
    if (path.startsWith("/api/users?")) return Response.json({ items: [], total: 0, page: 1, page_size: 100 });
    if (path.startsWith("/api/cycle-sell/deliveries?")) {
      return Response.json({ items: [theDelivery], total: 1, page: 1, page_size: 50 });
    }
    throw new Error(`未登记请求：${path}`);
  }));
}

it("维修可买列出这一笔的件数", async () => {
  stubFetch();
  render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <MemoryRouter><CycleSellPage /></MemoryRouter>
    </ConfigProvider>,
  );
  expect(await screen.findByRole("columnheader", { name: "本笔" })).toBeTruthy();
  expect(screen.getByRole("cell", { name: "4" })).toBeTruthy();
  expect(screen.getByRole("cell", { name: "9" })).toBeTruthy();
}, 30_000);

it("排队中的上架状态不再被误写成还没交给上架模块", async () => {
  stubFetch({ delivery: { ...delivery, publish_status: "pending" } });
  render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <MemoryRouter><CycleSellPage /></MemoryRouter>
    </ConfigProvider>,
  );
  expect(await screen.findByText("历史发布任务已排队")).toBeTruthy();
  expect(screen.queryByText("还没交给上架模块")).toBeNull();
}, 30_000);
