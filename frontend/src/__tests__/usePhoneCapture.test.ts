// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { usePhoneCapture } from "../capture/usePhoneCapture";
import { setCsrfToken } from "../api/client";
import type { Pn } from "../api";

vi.mock("../capture/compressPhonePhoto", () => ({ compressPhonePhoto: vi.fn(async (file: File) => new File([file], "label.jpg", { type: "image/jpeg" })) }));
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
const product: Pn = { id: "pn-known", pn_display: "PN-KNOWN", pn_norm: "PN-KNOWN", source: "self", fill_status: "confirmed", confidence: null, brand: "真实品牌", category_major: "内存", category_minor: "", summary: "已有描述", specs: {}, has_image: false, main_image: null, gallery_revision: 0, images: [], candidates: [], created_at: "2026-10-11T00:00:00Z", updated_at: "2026-10-11T00:00:00Z", skus: [] };
const candidate = { raw_pn: "PN-KNOWN", pn_norm: "PN-KNOWN", confidence: 0.9, pn: { id: product.id, pn_display: product.pn_display, pn_norm: product.pn_norm, brand: product.brand, category_major: product.category_major } };
const photo = () => new File(["real file stub"], "label.png", { type: "image/png" });

function stubServer(handler?: (path: string, init?: RequestInit) => Response | Promise<Response> | undefined) {
  let nextTicket = 0;
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    const override = handler?.(path, init);
    if (override) return override;
    if (path === "/api/uploads/sign") return json({ upload_id: `ticket-${++nextTicket}`, method: "POST", url: "https://offline.example/oss", fields: {}, headers: {}, max_bytes: 20971520 });
    if (path === "https://offline.example/oss") return new Response(null, { status: 204 });
    if (path === "/api/recognize") return json({ candidates: [candidate] });
    if (path === `/api/pn/${product.id}`) return json(product);
    if (path.startsWith("/api/pn/lookup?")) return json(product);
    if (path === "/api/images") return json({ duplicate: false, restored: false }, 201);
    throw new Error(`未登记的请求 ${path}`);
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

beforeEach(() => {
  setCsrfToken("offline-csrf");
  vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:label"); static revokeObjectURL = vi.fn(); });
});
afterEach(() => { cleanup(); setCsrfToken(null); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe("手机建档状态", () => {
  it("识别和读取真实 PN 资料都不自动登记，员工确认后才把原贴码票据登记为 phone", async () => {
    const mock = stubServer();
    const { result } = renderHook(usePhoneCapture);
    await act(async () => { await result.current.choosePhoto(photo()); });
    expect(result.current.phase).toBe("review");
    expect(result.current.candidates).toHaveLength(1);
    await act(async () => { await result.current.chooseCandidate(result.current.candidates[0]); });
    expect(result.current.selected?.brand).toBe("真实品牌");
    expect(mock.mock.calls.some(([path]) => path === "/api/images")).toBe(false);
    await act(async () => { await result.current.confirm(); });
    expect(result.current.phase).toBe("complete");
    expect(result.current.hasPhoto).toBe(false);
    const registration = mock.mock.calls.find(([path]) => path === "/api/images");
    expect(JSON.parse(String(registration?.[1]?.body))).toEqual({ upload_id: "ticket-1", pn_id: product.id, source: "phone" });
    expect(URL.revokeObjectURL).toHaveBeenCalledOnce();
  });

  it("识别失败可手输；并发新建 409 会精确查回已有 PN，重新确认前不登记", async () => {
    let lookups = 0;
    const mock = stubServer((path) => {
      if (path === "/api/recognize") return json({ detail: "识别暂不可用" }, 503);
      if (path.startsWith("/api/pn/lookup?")) return ++lookups === 1 ? json({ detail: "未找到" }, 404) : json(product);
      if (path === "/api/pn") return json({ detail: "该 PN 已存在" }, 409);
    });
    const { result } = renderHook(usePhoneCapture);
    await act(async () => { await result.current.choosePhoto(photo()); });
    expect(result.current.error).toBe("识别暂不可用");
    await act(async () => { await result.current.lookup(" pn-known "); });
    expect(result.current.newPn).toBe("pn-known");
    expect(mock.mock.calls.some(([path]) => path === "/api/pn")).toBe(false);
    await act(async () => { await result.current.confirm(); });
    expect(result.current.selected?.id).toBe(product.id);
    expect(result.current.notice).toContain("请核对资料后确认");
    expect(mock.mock.calls.some(([path]) => path === "/api/images")).toBe(false);
    await act(async () => { await result.current.confirm(); });
    expect(result.current.phase).toBe("complete");
    expect(mock.mock.calls.filter(([path]) => String(path).startsWith("/api/pn/lookup?")).map(([path]) => path)).toEqual(["/api/pn/lookup?raw=pn-known", "/api/pn/lookup?raw=pn-known"]);
  });

  it("503 后重新识别复用原上传票据，成功仍需人工选择与确认", async () => {
    let recognizes = 0;
    const mock = stubServer((path) => path === "/api/recognize" && ++recognizes === 1 ? json({ detail: "视觉识别暂不可用，请重试或手动输入 PN" }, 503) : undefined);
    const { result } = renderHook(usePhoneCapture);
    await act(async () => { await result.current.choosePhoto(photo()); });
    expect(result.current.error).toBe("视觉识别暂不可用，请重试或手动输入 PN");
    expect(result.current.ticketReady).toBe(true);
    await act(async () => { await result.current.retryRecognition(); });
    expect(result.current.error).toBeNull();
    expect(result.current.phase).toBe("review");
    expect(result.current.candidates).toEqual([candidate]);
    expect(result.current.selected).toBeNull();
    expect(mock.mock.calls.filter(([path]) => path === "/api/uploads/sign")).toHaveLength(1);
    expect(mock.mock.calls.filter(([path]) => path === "https://offline.example/oss")).toHaveLength(1);
    expect(mock.mock.calls.filter(([path]) => path === "/api/recognize").map(([, init]) => JSON.parse(String(init?.body)))).toEqual([{ upload_id: "ticket-1" }, { upload_id: "ticket-1" }]);
    expect(mock.mock.calls.some(([path]) => path === "/api/images" || path === "/api/pn")).toBe(false);
  });

  it("识别物品品类随识别结果更新，重试识别先清空旧品类不残留", async () => {
    let recognizes = 0;
    stubServer((path) => {
      if (path !== "/api/recognize") return undefined;
      recognizes += 1;
      return recognizes === 1
        ? json({ candidates: [candidate], item_category: "硬盘", category_confidence: 0.86 })
        : json({ detail: "视觉识别暂不可用，请重试或手动输入 PN" }, 503);
    });
    const { result } = renderHook(usePhoneCapture);
    await act(async () => { await result.current.choosePhoto(photo()); });
    expect(result.current.itemCategory).toBe("硬盘");
    expect(result.current.categoryConfidence).toBe(0.86);
    await act(async () => { await result.current.retryRecognition(); });
    expect(result.current.itemCategory).toBeNull();
    expect(result.current.categoryConfidence).toBeNull();
    expect(result.current.error).toBe("视觉识别暂不可用，请重试或手动输入 PN");
  });

  it.each([
    [429, "识别请求较多，请稍后重试"],
    [504, "视觉识别超时，请重试或手动输入 PN"],
  ])("识别 %i 保留安全中文提示和原照片票据", async (status, message) => {
    const mock = stubServer((path) => path === "/api/recognize" ? json({ detail: message }, status) : undefined);
    const { result } = renderHook(usePhoneCapture);
    await act(async () => { await result.current.choosePhoto(photo()); });
    expect(result.current.error).toBe(message);
    expect(result.current.phase).toBe("review");
    expect(result.current.ticketReady).toBe(true);
    expect(result.current.hasPhoto).toBe(true);
    expect(mock.mock.calls.some(([path]) => path === "/api/images" || path === "/api/pn")).toBe(false);
  });

  it.each([200, 404])("手动编辑取消在途查询，迟到的 %i 响应不能恢复旧归属或新建入口", async (status) => {
    let finish!: (response: Response) => void;
    let signal: AbortSignal | undefined;
    const mock = stubServer((path, init) => {
      if (path === "/api/pn/lookup?raw=OLD") {
        signal = init?.signal as AbortSignal;
        return new Promise<Response>((resolve) => { finish = resolve; });
      }
    });
    const { result } = renderHook(usePhoneCapture);
    await act(async () => { await result.current.choosePhoto(photo()); });
    act(() => { void result.current.lookup("OLD"); });
    await waitFor(() => expect(finish).toBeDefined());
    act(() => { result.current.clearSelection(); });
    expect(signal?.aborted).toBe(true);
    expect(result.current.lookingUp).toBe(false);
    await act(async () => { finish(status === 200 ? json(product) : json({ detail: "未找到" }, 404)); });
    expect(result.current.selected).toBeNull();
    expect(result.current.newPn).toBeNull();
    await act(async () => { await result.current.confirm(); });
    expect(mock.mock.calls.some(([path]) => path === "/api/images" || path === "/api/pn")).toBe(false);
    expect(result.current.candidates).toEqual([candidate]);
    await act(async () => { await result.current.chooseCandidate(candidate); });
    expect(result.current.selected?.id).toBe(product.id);
  });

  it("登记连接失败后固定原 PN 和票据，禁止改选另一个 PN，重试不重新上传", async () => {
    let attempts = 0;
    const mock = stubServer((path) => {
      if (path === "/api/images" && ++attempts === 1) throw new TypeError("登记断线");
      return undefined;
    });
    const { result } = renderHook(usePhoneCapture);
    await act(async () => { await result.current.choosePhoto(photo()); await result.current.lookup("PN-KNOWN"); });
    await act(async () => { await result.current.confirm(); });
    expect(result.current.fixed).toBe(true);
    expect(result.current.phase).toBe("review");
    await act(async () => { await result.current.lookup("WRONG-PN"); await result.current.confirm(); });
    expect(result.current.phase).toBe("complete");
    expect(mock.mock.calls.filter(([path]) => path === "/api/uploads/sign")).toHaveLength(1);
    const bodies = mock.mock.calls.filter(([path]) => path === "/api/images").map(([, init]) => JSON.parse(String(init?.body)));
    expect(bodies).toEqual([{ upload_id: "ticket-1", pn_id: product.id, source: "phone" }, { upload_id: "ticket-1", pn_id: product.id, source: "phone" }]);
    expect(mock.mock.calls.some(([path]) => String(path).includes("WRONG-PN"))).toBe(false);
  });

  it("固定 PN 后票据过期可以显式重传保留的照片，仍登记到原 PN", async () => {
    let attempts = 0;
    const mock = stubServer((path) => path === "/api/images" && ++attempts === 1 ? json({ detail: "上传已过期" }, 410) : undefined);
    const { result } = renderHook(usePhoneCapture);
    await act(async () => { await result.current.choosePhoto(photo()); await result.current.lookup("PN-KNOWN"); });
    await act(async () => { await result.current.confirm(); });
    expect(result.current.ticketReady).toBe(false);
    expect(result.current.hasPhoto).toBe(true);
    expect(result.current.fixed).toBe(true);
    await act(async () => { await result.current.retryUpload(); });
    expect(result.current.phase).toBe("complete");
    expect(mock.mock.calls.filter(([path]) => path === "/api/recognize")).toHaveLength(1);
    const bodies = mock.mock.calls.filter(([path]) => path === "/api/images").map(([, init]) => JSON.parse(String(init?.body)));
    expect(bodies.map((value) => value.pn_id)).toEqual([product.id, product.id]);
    expect(bodies.map((value) => value.upload_id)).toEqual(["ticket-1", "ticket-2"]);
  });

  it("跳过识别后模型迟到的响应不能覆盖人工确认，卸载释放照片预览", async () => {
    let finish!: (response: Response) => void;
    let signal: AbortSignal | undefined;
    stubServer((path, init) => {
      if (path === "/api/recognize") {
        signal = init?.signal as AbortSignal;
        return new Promise<Response>((resolve) => { finish = resolve; });
      }
    });
    const { result, unmount } = renderHook(usePhoneCapture);
    act(() => { void result.current.choosePhoto(photo()); });
    await waitFor(() => expect(result.current.phase).toBe("recognizing"));
    act(() => { result.current.skipRecognition(); });
    expect(signal?.aborted).toBe(true);
    await act(async () => { await result.current.lookup("PN-KNOWN"); });
    await act(async () => { finish(json({ candidates: [{ ...candidate, raw_pn: "WRONG" }] })); });
    expect(result.current.selected?.pn_display).toBe("PN-KNOWN");
    expect(result.current.candidates).toEqual([]);
    unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledOnce();
  });

  it("登记拒绝无效图片时释放票据与照片，要求重新拍摄而非重复登记坏文件", async () => {
    const mock = stubServer((path) => path === "/api/images" ? json({ detail: "图片无效" }, 422) : undefined);
    const { result } = renderHook(usePhoneCapture);
    await act(async () => { await result.current.choosePhoto(photo()); await result.current.lookup("PN-KNOWN"); });
    await act(async () => { await result.current.confirm(); });
    expect(result.current.error).toContain("重新拍摄或选择照片");
    expect(result.current.ticketReady).toBe(false);
    expect(result.current.hasPhoto).toBe(false);
    expect(result.current.fixed).toBe(true);
    await act(async () => { await result.current.confirm(); await result.current.retryUpload(); });
    expect(mock.mock.calls.filter(([path]) => path === "/api/images")).toHaveLength(1);
    expect(URL.revokeObjectURL).toHaveBeenCalledOnce();
  });

  it("连续查询时忽略旧 PN 的迟到详情，查询失败不会显示新建入口", async () => {
    let finish!: (response: Response) => void;
    stubServer((path) => {
      if (path === "/api/pn/lookup?raw=OLD") return new Promise<Response>((resolve) => { finish = resolve; });
      if (path === "/api/pn/lookup?raw=ERROR") return json({ detail: "数据库暂不可用" }, 503);
    });
    const { result } = renderHook(usePhoneCapture);
    await act(async () => { await result.current.choosePhoto(photo()); });
    act(() => { void result.current.lookup("OLD"); });
    await waitFor(() => expect(finish).toBeDefined());
    await act(async () => { await result.current.lookup("PN-KNOWN"); });
    await act(async () => { finish(json({ ...product, id: "wrong-id", pn_display: "OLD" })); });
    expect(result.current.selected?.pn_display).toBe("PN-KNOWN");
    await act(async () => { await result.current.lookup("ERROR"); });
    expect(result.current.error).toBe("数据库暂不可用");
    expect(result.current.newPn).toBeNull();
    expect(result.current.selected).toBeNull();
  });
});
