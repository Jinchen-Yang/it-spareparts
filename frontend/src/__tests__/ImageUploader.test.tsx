// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, configure, fireEvent, render, screen, waitFor } from "@testing-library/react";
import ImageUploader from "../components/ImageUploader";
import { setCsrfToken } from "../api/client";
import { MAX_IMAGE_BYTES, type ImageRegistration, type UploadTicket } from "../api/images";

interface RegistrationBody {
  upload_id: string;
  pn_id: string;
  source: "upload";
  is_defect: boolean;
}

function json(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
}

function ticket(id: number): UploadTicket {
  return {
    upload_id: `upload-${id}`, method: "POST", url: "https://offline-bucket.example/upload",
    fields: { key: `temporary/${id}`, policy: "offline-policy", signature: "offline-oss-signature" }, headers: {},
    expires_at: "2099-01-01T00:00:00Z", max_bytes: MAX_IMAGE_BYTES,
  };
}

function registered(body: RegistrationBody): ImageRegistration {
  return {
    image: {
      id: `image-${body.upload_id}`, pn_id: body.pn_id, url: "https://offline-bucket.example/image.png", thumb_url: null,
      width: 100, height: 100, bytes: 5, content_type: "image/png", source: body.source, status: "gallery", sort_order: 0,
      is_defect: body.is_defect, thumbnail_status: "pending", created_at: "2026-10-11T10:00:00Z",
    },
    duplicate: false, restored: false, gallery_revision: 1,
  };
}

function stubTransfers(register: (body: RegistrationBody) => Response | Promise<Response>) {
  let nextTicket = 1;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path === "/api/uploads/sign") return json(ticket(nextTicket++));
    if (path === "https://offline-bucket.example/upload") return new Response(null, { status: 204 });
    if (path === "/api/images") return register(JSON.parse(String(init?.body)) as RegistrationBody);
    throw new Error(`未登记的离线请求：${path}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function selectFiles(names: string[]) {
  fireEvent.change(screen.getByLabelText("选择上传图片"), {
    target: { files: names.map((name) => new File(["image"], name, { type: "image/png" })) },
  });
}

beforeEach(() => {
  configure({ asyncUtilTimeout: 5_000 });
  setCsrfToken("offline-system-csrf");
});

afterEach(() => {
  cleanup();
  setCsrfToken(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("图片上传队列", () => {
  it("OSS 成功后登记网络失败，仅重试登记，且 OSS 不携带系统凭据", async () => {
    let attempts = 0;
    const fetchMock = stubTransfers((body) => {
      if (++attempts === 1) throw new TypeError("离线模拟登记连接中断");
      return json(registered(body), 201);
    });
    const onRegistered = vi.fn();
    render(<ImageUploader pnId="pn-1" onRegistered={onRegistered} />);
    selectFiles(["正面.png"]);
    await screen.findByText("登记失败");
    fireEvent.click(screen.getByRole("button", { name: "重试 正面.png" }));
    await waitFor(() => expect(onRegistered).toHaveBeenCalledOnce());
    expect(fetchMock.mock.calls.filter(([path]) => path === "/api/uploads/sign")).toHaveLength(1);
    const ossCalls = fetchMock.mock.calls.filter(([path]) => String(path).startsWith("https://"));
    expect(ossCalls).toHaveLength(1);
    expect(ossCalls[0][1]?.credentials).toBe("omit");
    expect(new Headers(ossCalls[0][1]?.headers).has("X-CSRF-Token")).toBe(false);
    expect(new Headers(ossCalls[0][1]?.headers).has("Authorization")).toBe(false);
    expect(new Headers(ossCalls[0][1]?.headers).has("Cookie")).toBe(false);
    expect((ossCalls[0][1]?.body as FormData).get("file")).toBeInstanceOf(File);
    const registrations = fetchMock.mock.calls.filter(([path]) => path === "/api/images");
    expect(registrations).toHaveLength(2);
    expect(registrations[0][1]?.body).toBe(registrations[1][1]?.body);
    expect(new Headers(registrations[1][1]?.headers).get("X-CSRF-Token")).toBe("offline-system-csrf");
    expect(screen.getByText("成功")).toBeTruthy();
    expect((screen.getByLabelText("选择上传图片") as HTMLInputElement).value).toBe("");
  }, 15_000);

  it("允许分次追加超过10张，并保留每次选择时的瑕疵标记", async () => {
    let completeFirst!: (response: Response) => void;
    const firstResponse = new Promise<Response>((resolve) => { completeFirst = resolve; });
    const bodies: RegistrationBody[] = [];
    const fetchMock = stubTransfers((body) => {
      bodies.push(body);
      return bodies.length === 1 ? firstResponse : json(registered(body), 201);
    });
    const onRegistered = vi.fn();
    const onBusyChange = vi.fn();
    const { rerender } = render(<ImageUploader pnId="pn-1" isDefect onRegistered={onRegistered} onBusyChange={onBusyChange} />);
    selectFiles(Array.from({ length: 10 }, (_, index) => `瑕疵-${index + 1}.png`));
    await waitFor(() => expect(bodies).toHaveLength(1));
    rerender(<ImageUploader pnId="pn-1" isDefect={false} onRegistered={onRegistered} onBusyChange={onBusyChange} />);
    selectFiles(["通用图.png"]);
    await act(async () => { completeFirst(json(registered(bodies[0]), 201)); });
    await waitFor(() => expect(onRegistered).toHaveBeenCalledTimes(11));
    expect(bodies.slice(0, 10).every((body) => body.is_defect)).toBe(true);
    expect(bodies[10].is_defect).toBe(false);
    expect(bodies.every((body) => body.pn_id === "pn-1" && body.source === "upload")).toBe(true);
    expect(fetchMock.mock.calls.filter(([path]) => path === "/api/uploads/sign")).toHaveLength(11);
    expect(screen.getAllByText("成功")).toHaveLength(11);
    expect(onBusyChange.mock.calls.map(([busy]) => busy)).toEqual([true, false]);
  }, 15_000);

  it("单次选择11张时全部拒绝，重新选择后正常上传", async () => {
    const fetchMock = stubTransfers((body) => json(registered(body), 201));
    const onRegistered = vi.fn();
    render(<ImageUploader pnId="pn-1" onRegistered={onRegistered} />);
    selectFiles(Array.from({ length: 11 }, (_, index) => `${index}.png`));
    expect(screen.getByRole("alert").textContent).toContain("每次最多上传 10 张图片，本次未上传");
    expect(fetchMock).not.toHaveBeenCalled();
    selectFiles(["单张.png"]);
    await waitFor(() => expect(onRegistered).toHaveBeenCalledOnce());
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("切换 PN 和卸载时中断请求，旧队列不继续上传", async () => {
    const signals: AbortSignal[] = [];
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) !== "/api/uploads/sign") throw new Error("不应继续旧上传队列");
      const signal = init?.signal as AbortSignal;
      signals.push(signal);
      return new Promise<Response>((_, reject) => {
        signal.addEventListener("abort", () => reject(new DOMException("已中断", "AbortError")), { once: true });
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    const onRegistered = vi.fn();
    const onBusyChange = vi.fn();
    const { rerender, unmount } = render(<ImageUploader pnId="pn-1" onRegistered={onRegistered} onBusyChange={onBusyChange} />);
    selectFiles(["旧图一.png", "旧图二.png"]);
    await waitFor(() => expect(signals).toHaveLength(1));
    rerender(<ImageUploader pnId="pn-2" onRegistered={onRegistered} onBusyChange={onBusyChange} />);
    expect(signals[0].aborted).toBe(true);
    expect(screen.queryByText("旧图一.png")).toBeNull();
    expect(screen.queryByText("旧图二.png")).toBeNull();
    selectFiles(["新图.png"]);
    await waitFor(() => expect(signals).toHaveLength(2));
    unmount();
    expect(signals[1].aborted).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(onRegistered).not.toHaveBeenCalled();
    expect(onBusyChange.mock.calls.map(([busy]) => busy)).toEqual([true, false, true, false]);
  }, 15_000);

  it.each([409, 410, 413, 422])("登记返回 %s 时提示重新选择，不再用旧票据重试", async (status) => {
    const fetchMock = stubTransfers(() => json({ detail: "原上传票据已不能使用" }, status));
    render(<ImageUploader pnId="pn-1" onRegistered={vi.fn()} />);
    selectFiles(["过期.png"]);
    await screen.findByText("原上传票据已不能使用 请重新选择这张图片上传。");
    expect(screen.queryByRole("button", { name: "重试 过期.png" })).toBeNull();
    expect(fetchMock.mock.calls.filter(([path]) => path === "/api/images")).toHaveLength(1);
  }, 15_000);
});
