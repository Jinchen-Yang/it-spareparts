// @vitest-environment jsdom
import { afterAll, afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { setCsrfToken } from "../api/client";
import ImageBundleDownload from "../components/ImageBundleDownload";
import ImageThumbnail from "../components/ImageThumbnail";
import { UploadPreview } from "../components/PnDropUpload";
import OriginalPhotosPage from "../pages/OriginalPhotosPage";
import { archive, bundle, json, options, photo, product } from "./export-fixtures";

vi.hoisted(() => {
  vi.stubEnv("VITE_UNIFIED_MODE", "true");
  vi.stubEnv("BASE_URL", "/shop/");
});
const local = photo("local", 0, {
  url: "/api/media/file?key=a%2Fb&signature=a%2Bb",
  thumb_url: "/api/media/thumb?key=a%2Fb",
});
const external = photo("external", 1);

beforeEach(() => {
  vi.stubGlobal("matchMedia", () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }));
  const computed = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation(element => computed(element));
});
afterEach(() => {
  cleanup();
  setCsrfToken(null);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
afterAll(() => { vi.unstubAllEnvs(); });

it("手机原图与单独打开链接共用商城前缀，外部签名地址保持原样", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ ...product, images: [local, external] })));
  render(<MemoryRouter initialEntries={["/m/pn/pn-export/photos"]}>
    <Routes><Route path="/m/pn/:id/photos" element={<OriginalPhotosPage />} /></Routes>
  </MemoryRouter>);
  const images = await screen.findAllByRole("img", { name: /好件原图/ }, { timeout: 8_000 });
  const links = screen.getAllByRole("link", { name: /单独打开图片/ });
  const urls = ["/shop" + local.url, external.url];
  expect(images.map(image => image.getAttribute("src"))).toEqual(urls);
  expect(links.map(link => link.getAttribute("href"))).toEqual(urls);
}, 15_000);

it("商品缩略图和上传预览使用相同路径，远端加载失败时保留本机预览", () => {
  render(<><ImageThumbnail image={local} alt="商品图" /><UploadPreview loaded={vi.fn()} item={{
    id: 1, name: "local.jpg", pn: null, stage: "done", progress: 100, uploaded: true,
    retryable: false, previewUrl: "blob:local", image: local,
  }} /></>);
  const images = screen.getAllByRole("img");
  expect(images.map(image => image.getAttribute("src"))).toEqual(Array(2).fill("/shop" + local.thumb_url));
  fireEvent.error(images[1]);
  expect(images[1].getAttribute("src")).toBe("blob:local");
});

it("ZIP 分包下载链接指向商城，保留下载参数", async () => {
  setCsrfToken("offline-csrf");
  const url = "/api/media/download?file=part1.zip&signature=a%2Bb";
  vi.stubGlobal("fetch", vi.fn(async (path: string) => {
    if (path === "/shop/api/pn/pn-export") return json(product);
    if (path.endsWith("/bundle?grade=bad")) return json(options);
    return json({ ...bundle, status: "done", archives: [{ ...archive, url }] });
  }));
  render(<ConfigProvider theme={{ token: { motion: false } }}>
    <ImageBundleDownload pn={product} grade="bad" onPnChange={vi.fn()} />
  </ConfigProvider>);
  fireEvent.click(screen.getByRole("button", { name: "打包下载图片" }));
  fireEvent.click(await screen.findByRole("button", { name: "生成 ZIP 下载" }, { timeout: 8_000 }));
  const download = await screen.findByRole("link", { name: /下载第 1 包/ }, { timeout: 8_000 });
  expect(download.getAttribute("href")).toBe("/shop" + url);
}, 30_000);
