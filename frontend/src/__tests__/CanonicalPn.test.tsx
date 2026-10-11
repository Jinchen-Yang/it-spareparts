// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import ProductDetailPage from "../pages/ProductDetailPage";
import OriginalPhotosPage from "../pages/OriginalPhotosPage";
import { json, product } from "./export-fixtures";

function Location() { const current = useLocation(); return <output data-testid="location">{current.pathname}{current.search}</output>; }
beforeEach(() => { vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() }))); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });
it.each(["", "/photos"])("旧PN书签%s读取到主PN后替换地址并保留好坏件，不在旧PN上继续操作", async (suffix) => {
  const mock = vi.fn(async (path: RequestInfo | URL) => String(path).includes("/runs?") ? json({ latest_job: null, runs: [], threshold: 0.7 }) : json({ ...product, images: product.images?.filter((image) => image.status === "gallery") }));
  vi.stubGlobal("fetch", mock);
  render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={[`/m/pn/old-alias${suffix}?grade=bad`]}><Location /><Routes><Route path="/m/pn/:id" element={<ProductDetailPage mobile />} /><Route path="/m/pn/:id/photos" element={<OriginalPhotosPage />} /></Routes></MemoryRouter></ConfigProvider>);
  await screen.findByRole("heading", { name: "PN-EXPORT" });
  expect(screen.getByTestId("location").textContent).toBe(`/m/pn/pn-export${suffix}?grade=bad`);
  expect(mock.mock.calls.some(([path]) => path === "/api/pn/old-alias")).toBe(true);
  expect(mock.mock.calls.some(([path]) => path === "/api/pn/pn-export")).toBe(true);
}, 30_000);
