// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { webcrypto } from "node:crypto";
import type { ResumableSession } from "../api/resumable";
import { act, cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import zhCN from "antd/locale/zh_CN";
import { MemoryRouter } from "react-router-dom";
import PhoneCapturePage from "../pages/PhoneCapturePage";
import { compressPhonePhoto } from "../capture/compressPhonePhoto";
import { onUnauthorized, setCsrfToken, type Pn } from "../api";
import type { ImageRegistration, PnImage, UploadTicket } from "../api/images";
import type { PnCandidate } from "../api/recognize";

vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: "phone-test-user" } }) }));

vi.mock("../capture/compressPhonePhoto", () => ({
  compressPhonePhoto: vi.fn(async (file: File) => new File(["compressed-jpeg"], file.name.replace(/\.[^.]*$/, ".jpg"), { type: "image/jpeg" })),
}));

const mainImage: PnImage = {
  id: "image-existing", pn_id: "pn-existing", url: "https://images.invalid/original/existing.jpg",
  thumb_url: "https://images.invalid/thumb/existing.webp", width: 800, height: 600, bytes: 100,
  content_type: "image/jpeg", source: "upload", status: "gallery", sort_order: 0, is_defect: false,
  thumbnail_status: "ready", created_at: "2026-10-11T00:00:00Z",
};

const existingPn: Pn = {
  id: "pn-existing", pn_norm: "H3C-PN-001", pn_display: "H3C-PN-001", source: "self", fill_status: "confirmed",
  confidence: null, brand: "新华三", category_major: "存储", category_minor: "硬盘", summary: "用于核对贴码照片的已有商品资料",
  specs: {}, has_image: true, main_image: mainImage, gallery_revision: 1, images: [mainImage], candidates: [],
  created_at: "2026-10-11T00:00:00Z", updated_at: "2026-10-11T00:00:00Z", skus: [],
};

interface RegistrationInput { upload_id: string; pn_id: string; source: "phone"; is_defect?: boolean }

function json(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
}

function uploadTicket(number: number): UploadTicket {
  return {
    upload_id: `phone-upload-${number}`, method: "POST", url: `https://uploads.invalid/phone-${number}`,
    fields: { key: `temporary/phone-${number}`, policy: "offline-policy", signature: "offline-signature" }, headers: {},
    expires_at: "2099-01-01T00:00:00Z", max_bytes: 20 * 1024 * 1024,
  };
}

function registered(body: RegistrationInput): ImageRegistration {
  return {
    image: { ...mainImage, id: `image-${body.upload_id}`, pn_id: body.pn_id, source: "phone", thumbnail_status: "pending", thumb_url: null },
    duplicate: false, restored: false, gallery_revision: 2,
  };
}

function renderCapture() {
  return render(<ConfigProvider locale={zhCN} theme={{ token: { motion: false } }}><MemoryRouter initialEntries={["/m/capture"]}><PhoneCapturePage /></MemoryRouter></ConfigProvider>);
}

function choosePhoto(label: string, name: string) {
  const input = screen.getByLabelText(label) as HTMLInputElement;
  fireEvent.change(input, { target: { files: [new File([`original-${name}`], name, { type: "image/jpeg" })] } });
  return input;
}

beforeEach(() => {
  configure({ asyncUtilTimeout: 10_000 });
  setCsrfToken("offline-phone-csrf");
  vi.stubGlobal("crypto", webcrypto);
  Object.defineProperty(File.prototype, "arrayBuffer", { configurable: true, value: function () {
    return new Promise<ArrayBuffer>((resolve, reject) => {
      const reader = new FileReader(); reader.onload = () => resolve(reader.result as ArrayBuffer); reader.onerror = reject; reader.readAsArrayBuffer(this);
    });
  } });
  vi.mocked(compressPhonePhoto).mockClear();
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({
    matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })));
  const computedStyle = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computedStyle(element));
  const NativeURL = URL;
  vi.stubGlobal("URL", class extends NativeURL {
    static createObjectURL = vi.fn(() => "blob:offline-phone-preview");
    static revokeObjectURL = vi.fn();
  });
});

afterEach(() => {
  cleanup();
  setCsrfToken(null);
  onUnauthorized(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("手机拍照建档页面", () => {
  it("已有候选按目标 PN 去重最多五个，绿组在前，新蓝组十个原值完整保留，近似项仍需点选确认", async () => {
    const known: PnCandidate[] = Array.from({ length: 6 }, (_, index) => ({ raw_pn: "OCR-TOKEN", pn_norm: "OCR-TOKEN", confidence: 0.91, match_type: index === 0 ? "exact" : "similar", pn: { ...existingPn, id: `known-${index}`, pn_display: `KNOWN-${index}`, pn_norm: `KNOWN-${index}` } }));
    const possibleNew: PnCandidate[] = Array.from({ length: 10 }, (_, index) => ({ raw_pn: index === 0 ? "OCR-TOKEN" : `NEW-${index}`, pn_norm: index === 0 ? "OCR-TOKEN" : `NEW-${index}`, confidence: 0.8, match_type: "new", pn: null }));
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path === "/api/uploads/sign") return json(uploadTicket(1));
      if (path.startsWith("https://uploads.invalid/")) return new Response(null, { status: 204 });
      if (path === "/api/recognize") return json({ candidates: [...possibleNew, known[0], known[0], ...known.slice(1)] });
      if (path === "/api/pn/known-1") return json({ ...existingPn, ...known[1].pn });
      if (path === "/api/images") return json(registered(JSON.parse(String(init?.body))), 201);
      throw new Error(`未登记的离线请求：${path}`);
    });
    const errors = vi.spyOn(console, "error");
    vi.stubGlobal("fetch", fetchMock); renderCapture();
    choosePhoto("选择贴码照片", "多候选.jpg");
    const existing = await screen.findByRole("list", { name: "可能对应的已有 PN" });
    const newList = screen.getByRole("list", { name: "可能的新 PN" });
    expect(existing.compareDocumentPosition(newList) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(existing).getAllByRole("button")).toHaveLength(5);
    expect(within(existing).queryByRole("button", { name: /KNOWN-5/ })).toBeNull();
    expect(within(newList).getAllByRole("button")).toHaveLength(10);
    expect(within(existing).getAllByText("已有资料").every((tag) => tag.classList.contains("capture-candidate-existing"))).toBe(true);
    expect(within(newList).getAllByText("待确认新 PN").every((tag) => tag.classList.contains("capture-candidate-new"))).toBe(true);
    expect(within(existing).getAllByText(/近似匹配，请核对/)).toHaveLength(4);
    expect(within(existing).getAllByText("OCR-TOKEN")).toHaveLength(4);
    expect(screen.queryByRole("button", { name: /确认.*保存/ })).toBeNull();
    expect(errors.mock.calls.some((args) => args.some((entry) => typeof entry === "string" && /same key|unique.*key/i.test(entry)))).toBe(false);

    fireEvent.click(within(existing).getByRole("button", { name: /KNOWN-1/ }));
    await screen.findByRole("heading", { name: "KNOWN-1" });
    expect(fetchMock.mock.calls.some(([path]) => path === "/api/pn/known-1")).toBe(true);
    expect(fetchMock.mock.calls.some(([path]) => String(path).startsWith("/api/pn/lookup") || path === "/api/pn" || path === "/api/images")).toBe(false);
    fireEvent.change(screen.getByLabelText("手动输入 PN"), { target: { value: "EDITED" } });
    expect(screen.queryByRole("button", { name: /确认.*保存/ })).toBeNull();
    fireEvent.click(within(existing).getByRole("button", { name: /KNOWN-1/ }));
    await screen.findByRole("heading", { name: "KNOWN-1" });
    fireEvent.click(screen.getByRole("button", { name: "确认是这个 PN，保存贴码照片" }));
    await screen.findByText("标签照片已加入此 PN 图集。");
    const writes = fetchMock.mock.calls.filter(([path]) => path === "/api/images");
    expect(writes).toHaveLength(1);
    expect(JSON.parse(String(writes[0][1]?.body))).toEqual({ upload_id: "phone-upload-1", pn_id: "known-1", source: "phone" });
  }, 30_000);

  it("无库内候选显示空态，旧响应的新 PN 仍可精确查询且不自动新建", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path === "/api/uploads/sign") return json(uploadTicket(1));
      if (path.startsWith("https://uploads.invalid/")) return new Response(null, { status: 204 });
      if (path === "/api/recognize") return json({ candidates: [{ raw_pn: "RAW-PN", pn_norm: "RAW-PN", confidence: 0.7, pn: null }] });
      if (path === "/api/pn/lookup?raw=RAW-PN") return json({ detail: "未找到 PN" }, 404);
      throw new Error(`未登记的离线请求：${path}`);
    });
    vi.stubGlobal("fetch", fetchMock); renderCapture();
    choosePhoto("选择贴码照片", "未匹配.jpg");
    await screen.findByText("暂无已有 PN 候选，可核对下方识别值或手动输入。");
    expect(screen.queryByRole("list", { name: "可能对应的已有 PN" })).toBeNull();
    expect(screen.queryByText(/近似匹配/)).toBeNull();
    fireEvent.click(within(screen.getByRole("list", { name: "可能的新 PN" })).getByRole("button", { name: /RAW-PN/ }));
    await screen.findByRole("heading", { name: "RAW-PN" });
    expect(fetchMock.mock.calls.some(([path]) => path === "/api/pn" || path === "/api/images")).toBe(false);
    expect(screen.getByRole("button", { name: "确认新建这个 PN 并保存照片" })).toBeTruthy();
  });

  it.each(["existing", "new"])("识别失败后修改手输 PN 清除旧 %s 归属，重新查找前不能确认", async (match) => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path === "/api/uploads/sign") return json(uploadTicket(1));
      if (path.startsWith("https://uploads.invalid/")) return new Response(null, { status: 204 });
      if (path === "/api/recognize") return json({ detail: "视觉识别暂不可用，请重试或手动输入 PN" }, 503);
      if (path === "/api/pn/lookup?raw=OLD" && match === "existing") return json(existingPn);
      if (path.startsWith("/api/pn/lookup?")) return json({ detail: "未找到 PN" }, 404);
      throw new Error(`未登记的离线请求：${path}`);
    });
    vi.stubGlobal("fetch", fetchMock); renderCapture();
    choosePhoto("选择贴码照片", "识别失败.jpg");
    await screen.findByText("视觉识别暂不可用，请重试或手动输入 PN");
    const input = screen.getByLabelText("手动输入 PN");
    fireEvent.change(input, { target: { value: "OLD" } });
    fireEvent.click(screen.getByRole("button", { name: /查\s*找/ }));
    await screen.findByRole("heading", { name: match === "existing" ? existingPn.pn_display : "OLD" });
    fireEvent.change(input, { target: { value: "NEW" } });
    expect(screen.queryByRole("heading", { name: match === "existing" ? existingPn.pn_display : "OLD" })).toBeNull();
    expect(screen.queryByRole("button", { name: /确认.*保存/ })).toBeNull();
    expect(fetchMock.mock.calls.some(([path]) => path === "/api/images" || path === "/api/pn")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: /查\s*找/ }));
    await screen.findByRole("heading", { name: "NEW" });
    expect(screen.getByRole("button", { name: "确认新建这个 PN 并保存照片" })).toBeTruthy();
    fireEvent.change(input, { target: { value: "" } });
    expect(screen.queryByRole("button", { name: /确认.*保存/ })).toBeNull();
  });

  it("手动查询中仍可改字并取消旧查询，晚到结果不能重新显示旧 PN", async () => {
    let finish!: (response: Response) => void;
    let signal: AbortSignal | undefined;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path === "/api/uploads/sign") return json(uploadTicket(1));
      if (path.startsWith("https://uploads.invalid/")) return new Response(null, { status: 204 });
      if (path === "/api/recognize") return json({ detail: "视觉识别暂不可用，请重试或手动输入 PN" }, 503);
      if (path === "/api/pn/lookup?raw=OLD") {
        signal = init?.signal as AbortSignal;
        return new Promise<Response>((resolve) => { finish = resolve; });
      }
      throw new Error(`未登记的离线请求：${path}`);
    }));
    renderCapture(); choosePhoto("选择贴码照片", "识别失败.jpg");
    await screen.findByText("视觉识别暂不可用，请重试或手动输入 PN");
    const input = screen.getByLabelText("手动输入 PN") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "OLD" } });
    fireEvent.click(screen.getByRole("button", { name: /查\s*找/ }));
    await waitFor(() => expect(finish).toBeDefined());
    expect(input.disabled).toBe(false);
    fireEvent.change(input, { target: { value: "NEW" } });
    expect(signal?.aborted).toBe(true);
    await act(async () => { finish(json(existingPn)); });
    expect(screen.queryByRole("heading", { name: existingPn.pn_display })).toBeNull();
    expect(screen.queryByRole("button", { name: /确认.*保存/ })).toBeNull();
    expect(screen.queryByText("正在读取 PN 资料…")).toBeNull();
  });

  it("核对已有 PN 后才登记贴码照，单张相机输入可连续拍两面，拍另一个 PN 清除旧确认", async () => {
    let signed = 0;
    const registrations: RegistrationInput[] = [];
    const sessions = new Map<string, ResumableSession>();
    const sentParts: { id: string; bytes: number }[] = [];
    class MultipartXhr {
      url = ""; status = 200; responseURL = ""; withCredentials = true; timeout = 0;
      upload: { onprogress?: (value: { loaded: number }) => void } = {};
      onload?: () => void; onerror?: () => void; onabort?: () => void; ontimeout?: () => void;
      open(_method: string, url: string) { this.url = url; }
      setRequestHeader() {}
      abort() { this.onabort?.(); }
      send(body: Blob) {
        const url = new URL(this.url); const id = url.pathname.slice(1); const part = Number(url.searchParams.get("partNumber"));
        expect(this.withCredentials).toBe(false);
        sentParts.push({ id, bytes: body.size });
        sessions.get(id)!.parts.push({ part_number: part, etag: `etag-${part}`, size_bytes: body.size });
        queueMicrotask(() => { this.upload.onprogress?.({ loaded: body.size }); this.onload?.(); });
      }
    }
    vi.stubGlobal("XMLHttpRequest", MultipartXhr);
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path === "/api/uploads/sign" && init?.method === "POST") return json(uploadTicket(++signed));
      if (path === "/api/uploads/resumable" && init?.method === "POST") {
        const body = JSON.parse(String(init.body)); const id = `phone-upload-${++signed}`;
        const session: ResumableSession = { upload_id: id, status: "uploading", part_size: 1024 * 1024, parts: [], expires_at: "2099-01-01T00:00:00Z", bytes: body.bytes, filename: body.filename, content_type: body.content_type, pn_id: body.pn_id };
        sessions.set(id, session); return json(session);
      }
      const multipart = path.match(/^\/api\/uploads\/(phone-upload-\d+)\/(resumable|complete|parts\/(\d+)\/sign)$/);
      if (multipart) {
        const [, id, action, part] = multipart; const session = sessions.get(id)!;
        if (part) return json({ url: `https://multipart.invalid/${id}?partNumber=${part}`, headers: { "Content-Type": "application/octet-stream" }, expires_at: "2099-01-01T00:00:00Z" });
        if (action === "complete") session.status = "completed";
        return json(session);
      }
      if (path.startsWith("https://uploads.invalid/") && init?.method === "POST") return new Response(null, { status: 204 });
      if (path === "/api/recognize" && init?.method === "POST") return json({ candidates: [{ raw_pn: "H3C-PN-001", pn_norm: "H3C-PN-001", confidence: 0.98, pn: existingPn }] });
      if (path === "/api/pn/pn-existing" && init?.method === "GET") return json(existingPn);
      if (path === "/api/images" && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as RegistrationInput;
        registrations.push(body);
        return json(registered(body), 201);
      }
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderCapture();
    const labelInput = choosePhoto("拍摄贴码照片", "贴码.jpg");
    expect(labelInput.getAttribute("capture")).toBe("environment");
    expect(labelInput.multiple).toBe(false);
    const candidates = await screen.findByRole("list", { name: "可能对应的已有 PN" });
    expect(registrations).toHaveLength(0);
    fireEvent.click(within(candidates).getByRole("button", { name: /H3C-PN-001/ }));
    await screen.findByRole("heading", { name: "H3C-PN-001" });
    expect(screen.getByText("新华三 · 存储 · 硬盘")).toBeTruthy();
    expect(screen.getByAltText("H3C-PN-001 已有图片").getAttribute("src")).toBe(mainImage.thumb_url);
    expect(screen.getByAltText("已有通用图片 1").getAttribute("src")).toBe(mainImage.thumb_url);
    expect(registrations).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: "确认是这个 PN，保存贴码照片" }));
    await screen.findByText("标签照片已加入此 PN 图集。");
    expect(registrations).toEqual([{ upload_id: "phone-upload-1", pn_id: "pn-existing", source: "phone" }]);
    const nextInput = screen.getByLabelText("拍摄下一面") as HTMLInputElement;
    expect(nextInput.getAttribute("capture")).toBe("environment");
    expect(nextInput.getAttribute("type")).toBe("file");
    expect(nextInput.multiple).toBe(false);
    choosePhoto("拍摄下一面", "正面.jpg");
    await waitFor(() => expect(registrations).toHaveLength(2));
    expect(nextInput.value).toBe("");
    expect(screen.getByLabelText("拍摄下一面")).toBe(nextInput);
    choosePhoto("拍摄下一面", "背面.jpg");
    await waitFor(() => expect(registrations).toHaveLength(3));
    expect(nextInput.value).toBe("");
    expect(registrations.map(({ upload_id, pn_id, source }) => ({ upload_id, pn_id, source }))).toEqual([
      { upload_id: "phone-upload-1", pn_id: "pn-existing", source: "phone" },
      { upload_id: "phone-upload-2", pn_id: "pn-existing", source: "phone" },
      { upload_id: "phone-upload-3", pn_id: "pn-existing", source: "phone" },
    ]);
    expect(fetchMock.mock.calls.filter(([path]) => path === "/api/uploads/sign")).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(([path]) => path === "/api/uploads/resumable")).toHaveLength(2);
    expect(sentParts.map(({ id }) => id)).toEqual(["phone-upload-2", "phone-upload-3"]);
    expect(fetchMock.mock.calls.filter(([path]) => String(path).startsWith("https://uploads.invalid/"))).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(([path]) => path === "/api/recognize")).toHaveLength(1);
    expect(compressPhonePhoto).toHaveBeenCalledTimes(3);
    for (const [path, init] of fetchMock.mock.calls.filter(([path]) => path === "/api/images" || path === "/api/uploads/sign" || path === "/api/uploads/resumable")) {
      expect(new Headers(init?.headers).get("X-CSRF-Token"), String(path)).toBe("offline-phone-csrf");
    }

    choosePhoto("拍摄贴码照片", "另一个零件.jpg");
    await screen.findByRole("list", { name: "可能对应的已有 PN" });
    expect(registrations).toHaveLength(3);
    expect(fetchMock.mock.calls.filter(([path]) => path === "/api/recognize")).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "确认是这个 PN，保存贴码照片" })).toBeNull();
  }, 60_000);

  it("识别失败后手输新 PN，查无资料时仍需明确确认才新建并登记照片", async () => {
    const newPn: Pn = { ...existingPn, id: "pn-new", pn_norm: "NEW-PN-42", pn_display: "NEW-PN-42", brand: null, has_image: false, main_image: null, images: [], fill_status: "pending" };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path === "/api/uploads/sign") return json(uploadTicket(1));
      if (path.startsWith("https://uploads.invalid/")) return new Response(null, { status: 204 });
      if (path === "/api/recognize") return json({ detail: "识别服务暂不可用，请手动输入 PN" }, 503);
      if (path === "/api/pn/lookup?raw=NEW-PN-42") return json({ detail: "未找到 PN" }, 404);
      if (path === "/api/pn" && init?.method === "POST") return json(newPn, 201);
      if (path === "/api/images" && init?.method === "POST") return json(registered(JSON.parse(String(init.body))), 201);
      throw new Error(`未登记的离线请求：${init?.method} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderCapture();
    choosePhoto("选择贴码照片", "新件贴码.jpg");
    await screen.findByText("识别服务暂不可用，请手动输入 PN");
    fireEvent.change(screen.getByLabelText("手动输入 PN"), { target: { value: " NEW-PN-42 " } });
    fireEvent.click(screen.getByRole("button", { name: /查\s*找/ }));
    await screen.findByRole("heading", { name: "NEW-PN-42" });
    expect(screen.getByText("没有找到这个完整 PN。请确认标签上的编号无误，再新建并保存贴码照片。")).toBeTruthy();
    expect(fetchMock.mock.calls.filter(([path]) => path === "/api/pn" || path === "/api/images")).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: "确认新建这个 PN 并保存照片" }));
    await screen.findByText("正在拍摄这个 PN");
    const writes = fetchMock.mock.calls.filter(([path]) => path === "/api/pn" || path === "/api/images");
    expect(writes.map(([path]) => path)).toEqual(["/api/pn", "/api/images"]);
    expect(JSON.parse(String(writes[0][1]?.body))).toEqual({ pn_display: "NEW-PN-42" });
    expect(JSON.parse(String(writes[1][1]?.body))).toEqual({ upload_id: "phone-upload-1", pn_id: "pn-new", source: "phone" });
    expect(screen.getByRole("link", { name: "查看 PN 图集" }).getAttribute("href")).toBe("/pn/pn-new");
    expect(screen.getByLabelText("拍摄下一面")).toBeTruthy();
  }, 60_000);
  it("两张标签独立识别，后组先完成仍须按拍摄顺序确认，完成后可补拍再进入下一组", async () => {
    let signed = 0;
    let firstRecognition!: (response: Response) => void;
    const registrations: RegistrationInput[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path === "/api/uploads/sign") return json(uploadTicket(++signed));
      if (path.startsWith("https://uploads.invalid/")) return new Response(null, { status: 204 });
      if (path === "/api/recognize") {
        if (JSON.parse(String(init?.body)).upload_id === "phone-upload-1") return new Promise<Response>((resolve) => { firstRecognition = resolve; });
        return json({ candidates: [{ raw_pn: "SAME-OCR", pn_norm: "SAME-OCR", confidence: 0.9, pn: existingPn }] });
      }
      if (path === "/api/pn/pn-existing") return json(existingPn);
      if (path === "/api/images") { const body = JSON.parse(String(init?.body)); registrations.push(body); return json(registered(body)); }
      throw new Error(`未登记请求：${path}`);
    });
    vi.stubGlobal("fetch", fetchMock); renderCapture();
    const album = screen.getByLabelText("选择贴码照片") as HTMLInputElement;
    expect(album.multiple).toBe(true);
    fireEvent.change(album, { target: { files: [new File(["one"], "第一张.jpg", { type: "image/jpeg" }), new File(["two"], "第二张.jpg", { type: "image/jpeg" })] } });
    const second = await screen.findByRole("button", { name: "第 2 组 第二张.jpg 待确认" });
    expect(screen.getByRole("region", { name: "核对第 1 组" })).toBeTruthy();
    expect(registrations).toHaveLength(0);
    fireEvent.click(second);
    fireEvent.click(within(screen.getByRole("list", { name: "可能对应的已有 PN" })).getByRole("button", { name: /H3C-PN-001/ }));
    await screen.findByRole("heading", { name: "H3C-PN-001" });
    expect((screen.getByRole("button", { name: "确认是这个 PN，保存贴码照片" }) as HTMLButtonElement).disabled).toBe(true);
    await act(async () => firstRecognition(json({ candidates: [{ raw_pn: "SAME-OCR", pn_norm: "SAME-OCR", confidence: 0.9, pn: existingPn }] })));
    fireEvent.click(screen.getByRole("button", { name: "回到待确认组" }));
    fireEvent.click(within(screen.getByRole("list", { name: "可能对应的已有 PN" })).getByRole("button", { name: /H3C-PN-001/ }));
    await screen.findByRole("heading", { name: "H3C-PN-001" });
    fireEvent.click(screen.getByRole("button", { name: "确认是这个 PN，保存贴码照片" }));
    await screen.findByText("标签照片已加入此 PN 图集。");
    expect(screen.getByLabelText("拍摄下一面")).toBeTruthy();
    expect(registrations.map((entry) => entry.upload_id)).toEqual(["phone-upload-1"]);
    fireEvent.click(screen.getByRole("button", { name: "处理下一组" }));
    fireEvent.click(screen.getByRole("button", { name: "确认是这个 PN，保存贴码照片" }));
    await waitFor(() => expect(registrations.map((entry) => entry.upload_id)).toEqual(["phone-upload-1", "phone-upload-2"]));
    expect(registrations.every((entry) => entry.pn_id === "pn-existing")).toBe(true);
    expect(screen.getByRole("list", { name: "按拍摄顺序的待确认组" }).children).toHaveLength(2);
  }, 15_000);

});
