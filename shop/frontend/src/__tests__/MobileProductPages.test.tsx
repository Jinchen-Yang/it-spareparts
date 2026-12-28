// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, configure, fireEvent, render, screen, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import ProductListPage from "../pages/ProductListPage";
import ProductDetailPage from "../pages/ProductDetailPage";
import OriginalPhotosPage from "../pages/OriginalPhotosPage";
import { setCsrfToken } from "../api/client";
import { json, product } from "./export-fixtures";

vi.mock("../auth/AuthContext", () => ({ useWarehouseRole: () => null, useAuth: () => ({ user: { id: "detail-employee" } }) }));

const originalClipboard = Object.getOwnPropertyDescriptor(navigator, "clipboard");
beforeEach(() => {
  configure({ asyncUtilTimeout: 8_000 }); setCsrfToken("offline-csrf");
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })));
  const computed = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computed(element));
});
afterEach(() => {
  cleanup(); setCsrfToken(null);
  if (originalClipboard) Object.defineProperty(navigator, "clipboard", originalClipboard); else Reflect.deleteProperty(navigator, "clipboard");
  vi.unstubAllGlobals(); vi.restoreAllMocks();
});
function pages(path: string) { return render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter initialEntries={[path]}><Routes><Route path="/m/pn" element={<ProductListPage mobile />} /><Route path="/m/pn/:id" element={<ProductDetailPage mobile />} /><Route path="/m/pn/:id/photos" element={<OriginalPhotosPage />} /></Routes></MemoryRouter></ConfigProvider>); }

it("手机列表坏件视图保留到详情、复制和原图页，切好件后瑕疵图不再展示", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  const mock = vi.fn(async (input: RequestInfo | URL) => {
    if (String(input).startsWith("/api/pn?")) return json({ items: [product], total: 1 });
    if (input === "/api/pn/pn-export") return json({ ...product, images: product.images?.filter((image) => image.status === "gallery") });
    throw new Error(`意外请求 ${input}`);
  });
  vi.stubGlobal("fetch", mock); pages("/m/pn?grade=bad");
  const detail = await screen.findByRole("link", { name: "查看 PN-EXPORT" });
  expect(detail.getAttribute("href")).toBe("/m/pn/pn-export?grade=bad");
  expect(screen.getByText("坏件库存")).toBeTruthy();
  expect(screen.queryByText("好件库存")).toBeNull();
  expect(screen.queryByText(/把照片拖到这一行/)).toBeNull();
  fireEvent.click(detail);
  await screen.findByRole("heading", { name: "PN-EXPORT" });
  expect(screen.getByText("坏件拆件测试商品")).toBeTruthy();
  expect(screen.queryByText("功能正常测试商品")).toBeNull();
  expect(within(screen.getByRole("list", { name: "PN 图集图片" })).getAllByRole("button", { name: /查看图片.*原图/ })).toHaveLength(3);
  fireEvent.click(screen.getByRole("button", { name: "复制描述" }));
  await screen.findByText("描述已复制");
  expect(writeText).toHaveBeenCalledWith("坏件描述\n仅供拆件，瑕疵见图");
  const originals = screen.getByRole("link", { name: "逐张查看原图并长按保存" });
  expect(originals.getAttribute("href")).toBe("/m/pn/pn-export/photos?grade=bad");
  fireEvent.click(originals);
  const badImages = await screen.findAllByRole("img", { name: /坏件原图/ });
  expect(badImages).toHaveLength(3);
  expect(badImages[0].getAttribute("crossorigin")).toBe("anonymous");
  expect(badImages[0].getAttribute("referrerpolicy")).toBe("no-referrer");
  expect(screen.getByRole("link", { name: "单独打开图片 1" }).getAttribute("href")).toContain("https://offline.example/front.jpg");
  fireEvent.click(screen.getByRole("radio", { name: "好件原图" }));
  expect(screen.getAllByRole("img", { name: /好件原图/ })).toHaveLength(2);
  expect(screen.getByRole("link", { name: "返回 PN 详情" }).getAttribute("href")).toBe("/m/pn/pn-export?grade=good");
  expect(mock.mock.calls.every(([path]) => String(path).startsWith("/api/pn"))).toBe(true);
}, 45_000);

it("原图链接失败可刷新签名，候选图和已删除图片不进入保存页面", async () => {
  let requestCount = 0;
  vi.stubGlobal("fetch", vi.fn(async () => { requestCount += 1; return json({ ...product, images: product.images?.map((image) => ({ ...image, url: `${image.url}&attempt=${requestCount}` })) }); }));
  pages("/m/pn/pn-export/photos?grade=good");
  const images = await screen.findAllByRole("img", { name: /好件原图/ });
  expect(images).toHaveLength(2);
  fireEvent.error(images[0]);
  await screen.findByText("图片链接可能已过期，请刷新图片链接后重试。");
  fireEvent.click(screen.getByRole("button", { name: "刷新图片链接" }));
  const refreshed = await screen.findAllByRole("img", { name: /好件原图/ });
  expect(refreshed[0].getAttribute("src")).toContain("attempt=2");
}, 20_000);

it("有标准商品资料时，坏件视图复制的内容不携带历史件况描述", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  const listing_copy = { title: "PN-EXPORT 硬盘", description: "PN-EXPORT 硬盘 600GB\n细节详聊。" };
  vi.stubGlobal("fetch", vi.fn(async () => json({ ...product, listing_copy })));
  pages("/m/pn/pn-export?grade=bad");
  fireEvent.click(await screen.findByRole("button", { name: "复制描述" }));
  await screen.findByText("描述已复制");
  expect(writeText).toHaveBeenCalledWith(listing_copy.description);
}, 30_000);
