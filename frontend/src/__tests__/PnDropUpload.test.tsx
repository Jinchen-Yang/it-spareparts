// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter } from "react-router-dom";
import ProductListPage from "../pages/ProductListPage";
import { setCsrfToken } from "../api/client";
import { uploadToOss } from "../api/images";
import type { PnImage } from "../api/images";
import { PnUploadStrip } from "../components/PnDropUpload";
import type { PnUploadItem } from "../uploads/PnUploadQueue";

vi.mock("../api/images", async (original) => ({ ...await original<typeof import("../api/images")>(), uploadToOss: vi.fn() }));
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
const pn = (id: string) => ({ id, pn_display: `PN-${id}`, pn_norm: `PN-${id}`, brand: "测试品牌", category_major: null, category_minor: null, fill_status: "pending", has_image: false, main_image: null, skus: [{ grade: "good", qty_on_hand: 5 }, { grade: "bad", qty_on_hand: 2 }] });
const registration = (id: string) => ({ image: { id: `image-${id}`, pn_id: id, filename: `PN-${id}_1.jpg`, thumb_url: `https://offline.example/${id}-thumb.jpg`, url: `https://offline.example/${id}.jpg`, thumbnail_status: "ready" }, duplicate: false, restored: false, gallery_revision: 1 });
const transfer = (name: string) => ({ types: ["Files"], items: [], files: [new File(["photo"], name, { type: "image/jpeg" })] });
function page(mobile = false) { return render(<ConfigProvider theme={{ token: { motion: false } }}><MemoryRouter><ProductListPage mobile={mobile} /></MemoryRouter></ConfigProvider>); }
beforeEach(() => {
  setCsrfToken("offline-csrf");
  vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:offline"); static revokeObjectURL = vi.fn(); });
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })));
  vi.mocked(uploadToOss).mockResolvedValue();
});
afterEach(() => { cleanup(); setCsrfToken(null); vi.unstubAllGlobals(); vi.resetAllMocks(); });

it("拖到PN行立即预览、自动上传，连续向另一个PN投放不需要匹配或进入详情", async () => {
  let finishA!: () => void;
  vi.mocked(uploadToOss).mockImplementationOnce((_file, _ticket, _signal, progress) => new Promise((resolve) => { progress?.(37); finishA = resolve; }));
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).startsWith("/api/pn?")) return json({ items: [pn("A"), pn("B")], total: 2 });
    if (input === "/api/uploads/sign") return json({ upload_id: JSON.parse(String(init?.body)).pn_id, method: "POST", url: "https://offline.example", fields: {}, headers: {}, max_bytes: 20971520 });
    if (input === "/api/images") return json(registration(JSON.parse(String(init?.body)).pn_id), 201);
    throw new Error(`意外请求 ${input}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  page();
  const rowA = await screen.findByLabelText("向 PN-A 拖入图片");
  fireEvent.dragEnter(rowA, { dataTransfer: transfer("PN-B_99.jpg") });
  expect(rowA.className).toContain("is-drop-active");
  fireEvent.drop(within(rowA).getByRole("link", { name: "查看 PN-A" }), { dataTransfer: transfer("PN-B_99.jpg") });
  await within(rowA).findByAltText("PN-A：PN-B_99.jpg");
  await within(rowA).findByText("上传中 37%");
  const rowB = screen.getByLabelText("向 PN-B 拖入图片");
  fireEvent.drop(rowB, { dataTransfer: transfer("普通背面.jpg") });
  await within(rowB).findByText("已加入图集");
  expect(within(rowB).getAllByText("5")).toHaveLength(1);
  expect(within(rowA).getByRole("progressbar", { name: "PN-B_99.jpg 上传进度" }).getAttribute("value")).toBe("37");
  await act(async () => finishA());
  await within(rowA).findByText("PN-A_1.jpg");
  expect(screen.getByRole("heading", { name: "商品列表" })).toBeTruthy();
  expect(fetchMock.mock.calls.some(([path]) => path === "/api/uploads/match")).toBe(false);
  expect(fetchMock.mock.calls.filter(([path]) => path === "/api/images").map(([, init]) => JSON.parse(String(init?.body)).pn_id)).toEqual(["B", "A"]);
}, 15_000);

it.each([false, true])("电脑/手机卡片（手机=%s）单次超过10张不部分上传，减少后直接归属当前PN", async (mobile) => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).startsWith("/api/pn?")) return json({ items: [pn("A")], total: 1 });
    if (input === "/api/uploads/sign") return json({ upload_id: "ticket-a", method: "POST", url: "https://offline.example", fields: {}, headers: {}, max_bytes: 20971520 });
    if (input === "/api/images") return json(registration(JSON.parse(String(init?.body)).pn_id), 201);
    throw new Error(`意外请求 ${input}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  page(mobile);
  const row = await screen.findByLabelText("向 PN-A 拖入图片");
  const files = Array.from({ length: 11 }, (_, index) => new File(["photo"], `PN-B_${index}.jpg`, { type: "image/jpeg" }));
  fireEvent.change(within(row).getByLabelText("PN-A 图片文件"), { target: { files } });
  expect(within(row).getByRole("alert").textContent).toContain("每次最多上传 10 张图片，本次未上传");
  expect(fetchMock.mock.calls.some(([path]) => path === "/api/uploads/sign")).toBe(false);
  expect(within(row).queryByLabelText("本次上传图片")).toBeNull();
  fireEvent.change(within(row).getByLabelText("PN-A 图片文件"), { target: { files: files.slice(0, 1) } });
  await within(row).findByText("已加入图集");
  expect(within(row).queryByRole("alert")).toBeNull();
  expect(fetchMock.mock.calls.find(([path]) => path === "/api/uploads/sign")?.[1]?.body).toContain('"pn_id":"A"');
  expect(fetchMock.mock.calls.some(([path]) => path === "/api/uploads/match")).toBe(false);
}, 15_000);

it("拖入11张时整批拒绝，尚未生成任何预览或上传请求", async () => {
  const fetchMock = vi.fn(async () => json({ items: [pn("A")], total: 1 }));
  vi.stubGlobal("fetch", fetchMock);
  page();
  const row = await screen.findByLabelText("向 PN-A 拖入图片");
  fireEvent.drop(row, { dataTransfer: { types: ["Files"], items: [], files: Array.from({ length: 11 }, (_, index) => new File(["photo"], `${index}.jpg`, { type: "image/jpeg" })) } });
  expect((await within(row).findByRole("alert")).textContent).toContain("每次最多上传 10 张图片，本次未上传");
  expect(fetchMock).toHaveBeenCalledOnce();
  expect(URL.createObjectURL).not.toHaveBeenCalled();
  expect(uploadToOss).not.toHaveBeenCalled();
});

it("缩略图未就绪时保留本地预览，不在上传完成后自动下载原图", () => {
  const actions = { retry: vi.fn(), cancel: vi.fn(), remove: vi.fn(), previewLoaded: vi.fn() };
  const item: PnUploadItem = { id: 1, pn: pn("A"), name: "背面.jpg", previewUrl: "blob:local-preview", uploaded: true, retryable: false, progress: 100, stage: "done", image: { ...registration("A").image, thumb_url: null, thumbnail_status: "pending" } as PnImage };
  const { rerender } = render(<PnUploadStrip items={[item]} actions={actions} />);
  expect(screen.getByRole("img").getAttribute("src")).toBe("blob:local-preview");
  expect(actions.previewLoaded).not.toHaveBeenCalled();
  rerender(<PnUploadStrip items={[{ ...item, image: { ...item.image!, thumb_url: "https://offline.example/thumb", thumbnail_status: "ready" } }]} actions={actions} />);
  expect(screen.getByRole("img").getAttribute("src")).toBe("https://offline.example/thumb");
  fireEvent.load(screen.getByRole("img"));
  expect(actions.previewLoaded).toHaveBeenCalledWith(1);
});

it("辅助文件选择器支持多图；筛选后未完成任务仍可重试且不会再次传图", async () => {
  let attempts = 0;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).startsWith("/api/pn?")) return json({ items: String(input).includes("q=NONE") ? [] : [pn("A")], total: 1 });
    if (String(input).startsWith("/api/pn/suggest")) return json({ query: "NONE", items: [] });
    if (input === "/api/uploads/sign") return json({ upload_id: "same-ticket", method: "POST", url: "https://offline.example", fields: {}, headers: {}, max_bytes: 20971520 });
    if (input === "/api/images") return ++attempts === 1 ? json({ detail: "云端处理暂时超时" }, 502) : json(registration("A"), 201);
    throw new Error(`意外请求 ${input} ${init?.method}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  page();
  await screen.findByLabelText("向 PN-A 拖入图片");
  fireEvent.change(screen.getByLabelText("PN-A 图片文件"), { target: { files: transfer("背面.jpg").files } });
  await screen.findByText("已上传，归档待重试");
  fireEvent.change(screen.getByRole("combobox", { name: "搜索商品" }), { target: { value: "NONE" } });
  const elsewhere = await screen.findByLabelText("PN-A 上传进度");
  fireEvent.click(within(elsewhere).getByRole("button", { name: "重试 PN-A 背面.jpg" }));
  await waitFor(() => expect(within(elsewhere).getByText("已加入图集")).toBeTruthy());
  expect(uploadToOss).toHaveBeenCalledOnce();
  expect(fetchMock.mock.calls.filter(([path]) => path === "/api/images").map(([, init]) => JSON.parse(String(init?.body)).upload_id)).toEqual(["same-ticket", "same-ticket"]);
}, 15_000);
