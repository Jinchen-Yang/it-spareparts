// @vitest-environment jsdom
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import zhCN from "antd/locale/zh_CN";
import PnGallery from "../components/PnGallery";
import { setCsrfToken, type Pn } from "../api";
import type { PnImage } from "../api/images";

function image(id: string, sortOrder: number, isDefect = false): PnImage {
  return {
    id, pn_id: "pn-1", url: `https://images.invalid/original/${id}.png`, thumb_url: `https://images.invalid/thumb/${id}.webp`,
    width: 800, height: 600, bytes: 100, content_type: "image/png", source: "upload", status: "gallery",
    sort_order: sortOrder, is_defect: isDefect, thumbnail_status: "ready", created_at: "2026-10-11T10:00:00Z",
  };
}

function fixture(): Pn {
  const images = [image("common-a", 0), image("defect-a", 1, true), image("common-b", 2), image("defect-b", 3, true), image("common-c", 4)];
  return {
    id: "pn-1", pn_norm: "TEST-PN", pn_display: "TEST-PN", source: "self", fill_status: "confirmed", confidence: null,
    brand: null, category_major: null, category_minor: null, summary: null, specs: {}, has_image: true,
    main_image: images[0], gallery_revision: 7, images, candidates: [], created_at: "2026-10-11T10:00:00Z",
    updated_at: "2026-10-11T10:00:00Z", skus: [],
  };
}

function json(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
}

function Harness({ initial }: { initial: Pn }) {
  const [pn, setPn] = useState(initial);
  return <ConfigProvider locale={zhCN} theme={{ token: { motion: false } }}><PnGallery pn={pn} onPnChange={setPn} /></ConfigProvider>;
}

function imageSources(container: HTMLElement): string[] {
  return Array.from(container.querySelectorAll("img"), (element) => element.getAttribute("src") || "");
}

beforeEach(() => {
  configure({ asyncUtilTimeout: 10_000 });
  setCsrfToken("offline-gallery-csrf");
  vi.stubGlobal("matchMedia", vi.fn().mockImplementation((query: string) => ({
    matches: false, media: query, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })));
  const getComputedStyle = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => getComputedStyle(element));
});

afterEach(() => {
  cleanup();
  setCsrfToken(null);
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("PN 图集", () => {
  it("默认好件只加载通用缩略图，坏件展示瑕疵但不允许设主图，点击后才加载原图", async () => {
    const fetchMock = vi.fn(async () => { throw new Error("切换图片视图不应发出 API 请求"); });
    vi.stubGlobal("fetch", fetchMock);
    const pn = fixture();
    const { container } = render(<Harness initial={pn} />);
    expect(imageSources(container)).toEqual(pn.images!.filter((item) => !item.is_defect).map((item) => item.thumb_url));
    expect(imageSources(container).some((src) => src.includes("/original/"))).toBe(false);

    fireEvent.click(screen.getByLabelText("坏件图片"));
    expect(imageSources(container)).toEqual(pn.images!.map((item) => item.thumb_url));
    const gallery = screen.getByRole("list", { name: "PN 图集图片" });
    const cards = within(gallery).getAllByRole("listitem");
    expect(within(cards[1]).getByText("瑕疵图")).toBeTruthy();
    expect(within(cards[1]).queryByRole("button", { name: "设为通用主图" })).toBeNull();
    expect(within(cards[3]).queryByRole("button", { name: "设为通用主图" })).toBeNull();
    expect(imageSources(container).some((src) => src.includes("/original/"))).toBe(false);

    fireEvent.click(within(cards[1]).getByRole("button", { name: "查看图片 2 原图" }));
    const dialog = await screen.findByRole("dialog", { name: "查看原图" });
    expect(within(dialog).getByAltText("坏件瑕疵原图").getAttribute("src")).toBe(pn.images![1].url);
    expect(Array.from(document.querySelectorAll('img[src*="/original/"]'))).toHaveLength(1);
    expect(fetchMock).not.toHaveBeenCalled();
  }, 60_000);

  it.each([
    { label: "下移图片 1", imageId: "common-a", target: 2 },
    { label: "上移图片 3", imageId: "common-c", target: 2 },
  ])("$label 使用含隐藏瑕疵图的完整位置和当前版本", async ({ label, imageId, target }) => {
    const pn = fixture();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === `/api/images/${imageId}` && init?.method === "PATCH") {
        return json({ image: pn.images!.find((item) => item.id === imageId), gallery_revision: 8 });
      }
      if (String(input) === "/api/pn/pn-1" && init?.method === "GET") return json({ ...pn, gallery_revision: 8 });
      throw new Error(`未登记的离线请求：${init?.method} ${String(input)}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<Harness initial={pn} />);
    fireEvent.click(screen.getByRole("button", { name: label }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([path, init]) => path === "/api/pn/pn-1" && init?.method === "GET")).toBe(true));
    const patch = fetchMock.mock.calls.find(([, init]) => init?.method === "PATCH");
    expect(patch?.[0]).toBe(`/api/images/${imageId}`);
    expect(JSON.parse(String(patch?.[1]?.body))).toEqual({ expected_revision: 7, sort_order: target });
    expect(new Headers(patch?.[1]?.headers).get("X-CSRF-Token")).toBe("offline-gallery-csrf");
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "PATCH")).toHaveLength(1);
  }, 60_000);

  it("修改遇到 409 后立即刷新并提示重新操作，不自动重放过期修改", async () => {
    const initial = fixture();
    const latestImage = { ...initial.images![4], sort_order: 0 };
    const latest: Pn = { ...initial, images: [latestImage], main_image: latestImage, gallery_revision: 12 };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === "/api/images/common-a" && init?.method === "PATCH") return json({ detail: "图集版本已变化" }, 409);
      if (String(input) === "/api/pn/pn-1" && init?.method === "GET") return json(latest);
      throw new Error(`未登记的离线请求：${init?.method} ${String(input)}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    const { container } = render(<Harness initial={initial} />);
    fireEvent.click(screen.getByRole("button", { name: "下移图片 1" }));
    await screen.findByText("图集已被其他人修改，已刷新，请重新操作。");
    expect(imageSources(container)).toEqual([latestImage.thumb_url]);
    expect(fetchMock.mock.calls.map(([path, init]) => `${init?.method} ${String(path)}`)).toEqual([
      "PATCH /api/images/common-a", "GET /api/pn/pn-1",
    ]);
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({ expected_revision: 7, sort_order: 2 });
  }, 60_000);

  it("候选图可以在独立候选区展示，移入后携带版本并刷新到正式图集", async () => {
    const pn = fixture();
    const candidate: PnImage = { ...image("candidate-a", 0), status: "candidate" };
    const promoted: PnImage = { ...candidate, status: "gallery", sort_order: 1 };
    const initial: Pn = { ...pn, images: [pn.images![0]], candidates: [candidate] };
    const latest: Pn = { ...initial, images: [pn.images![0], promoted], candidates: [], gallery_revision: 8 };
    const consoleErrors = vi.spyOn(console, "error");
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === "/api/images/candidate-a" && init?.method === "PATCH") return json({ image: promoted, gallery_revision: 8 });
      if (String(input) === "/api/pn/pn-1" && init?.method === "GET") return json(latest);
      throw new Error(`未登记的离线请求：${init?.method} ${String(input)}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<Harness initial={initial} />);
    const candidateList = screen.getByRole("list", { name: "候选图片" });
    expect(imageSources(candidateList)).toEqual([candidate.thumb_url]);
    expect(within(candidateList).queryByRole("button", { name: "拖动图片 1 排序" })).toBeNull();
    fireEvent.click(within(candidateList).getByRole("button", { name: "移入图集" }));

    await screen.findByText("暂无候选图");
    expect(screen.queryByRole("list", { name: "候选图片" })).toBeNull();
    expect(imageSources(screen.getByRole("list", { name: "PN 图集图片" }))).toEqual([pn.images![0].thumb_url, promoted.thumb_url]);
    expect(fetchMock.mock.calls.map(([path, init]) => `${init?.method} ${String(path)}`)).toEqual([
      "PATCH /api/images/candidate-a", "GET /api/pn/pn-1",
    ]);
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({ expected_revision: 7, status: "gallery" });
    expect(new Headers(fetchMock.mock.calls[0][1]?.headers).get("X-CSRF-Token")).toBe("offline-gallery-csrf");
    expect(consoleErrors).not.toHaveBeenCalled();
  }, 60_000);

  it("缩略图待处理时按间隔刷新，卸载后停止轮询", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    const pn = fixture();
    const pendingImage: PnImage = { ...pn.images![0], thumbnail_status: "pending", thumb_url: null };
    const pendingPn: Pn = { ...pn, images: [pendingImage], main_image: pendingImage };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === "/api/pn/pn-1" && init?.method === "GET") return json(pendingPn);
      throw new Error(`未登记的离线请求：${String(input)}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    const { unmount } = render(<Harness initial={pendingPn} />);
    expect(screen.getByText("缩略图处理中")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(4_999); });
    expect(fetchMock).not.toHaveBeenCalled();
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(fetchMock).toHaveBeenCalledOnce();
    unmount();
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(fetchMock).toHaveBeenCalledOnce();
  }, 60_000);
});
