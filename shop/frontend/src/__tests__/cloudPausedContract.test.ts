// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { waitFor } from "@testing-library/react";
import { ApiError, onUnauthorized, request, setCsrfToken } from "../api/client";
import { getCloudServiceStatus, isCloudServicePaused } from "../api/cloud-service";
import { registerImage, type ImageRegistration } from "../api/images";
import type { ResumableUploadOptions } from "../api/resumable";
import { PnUploadQueue, type PnUploadItem } from "../uploads/PnUploadQueue";

const cloudMessage = "云图片服务超时或暂时不可用，任务已保留，服务恢复后自动继续。";
const cloudError = { detail: cloudMessage, code: "cloud_paused", reason_code: "unavailable" };
const pn = { id: "pn-a", pn_display: "DEMO-6248R", pn_norm: "DEMO-6248R", brand: null, category_major: null };
const queues: PnUploadQueue[] = [];
const json = (payload: unknown, status = 200) => new Response(JSON.stringify(payload), { status, headers: { "Content-Type": "application/json" } });
const completed = { image: { id: "existing-image", pn_id: pn.id, thumbnail_status: "ready" }, duplicate: true, restored: false, gallery_revision: 1 } as ImageRegistration;

beforeEach(() => {
  setCsrfToken("offline-csrf");
  vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:local-photo"); static revokeObjectURL = vi.fn(); });
});
afterEach(() => {
  queues.splice(0).forEach((queue) => queue.dispose());
  onUnauthorized(null); setCsrfToken(null); vi.unstubAllGlobals(); vi.restoreAllMocks();
});

function createQueue() {
  let items: PnUploadItem[] = [];
  const registered = vi.fn();
  // 只替代已经完成的 OSS 直传步骤；登记仍走真实 registerImage/request/fetch 错误解析。
  const transport = vi.fn(async (_file: File, options: ResumableUploadOptions) => {
    const state = { ...options.state!, uploadId: options.state?.uploadId || "retained-upload" };
    await options.onState?.(state);
    options.onStage?.("registering");
    return registerImage({ upload_id: state.uploadId, pn_id: options.pnId, source: "upload" }, options.signal);
  });
  const queue = new PnUploadQueue((next) => { items = next; }, registered, 1, { transport });
  queues.push(queue);
  const add = (name: string) => queue.add(pn, [{ file: new File(["photo"], name, { type: "image/jpeg" }), relativePath: name }])[0];
  return { queue, items: () => items, registered, transport, add };
}

it.each(["debt", "unavailable", "authentication"])("真实顶层云暂停JSON保留%s分类且不携带其他上游字段", async (reason) => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ ...cloudError, reason_code: reason, raw_upstream: "must-not-retain" }, 503)));
  const error = await request("/offline").catch((value: unknown) => value);
  expect(error).toBeInstanceOf(ApiError);
  expect(isCloudServicePaused(error)).toBe(true);
  expect(error).toMatchObject({ status: 503, message: cloudMessage, detail: { code: "cloud_paused", message: cloudMessage, reason_code: reason } });
  expect((error as ApiError).detail).not.toHaveProperty("raw_upstream");
});

it.each([
  [401, "请重新登录"],
  [403, "不允许访问"],
  [409, { message: "已合并", target_pn_id: "existing-target" }],
  [422, [{ loc: ["body", "field"], msg: "字段无效", type: "invalid" }]],
  [503, "普通存储失败"],
] as const)("状态%s的既有detail形状与会话语义保持兼容", async (status, detail) => {
  const unauthorized = vi.fn(); onUnauthorized(unauthorized);
  vi.stubGlobal("fetch", vi.fn(async () => json({ detail }, status)));
  const error = await request("/offline").catch((value: unknown) => value);
  expect((error as ApiError).detail).toEqual(detail);
  expect(isCloudServicePaused(error)).toBe(false);
  expect(unauthorized).toHaveBeenCalledTimes(status === 401 ? 1 : 0);
});

it("未知原因不复制任意文字，非503也不会被顶层code误判为云暂停", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(json({ ...cloudError, reason_code: "raw-private-diagnostic" }, 503)).mockResolvedValueOnce(json(cloudError, 403));
  vi.stubGlobal("fetch", fetch);
  const first = await request("/offline").catch((value: unknown) => value);
  expect(isCloudServicePaused(first)).toBe(true);
  expect((first as ApiError).detail).not.toHaveProperty("reason_code");
  const second = await request("/offline").catch((value: unknown) => value);
  expect(isCloudServicePaused(second)).toBe(false);
  expect((second as ApiError).detail).toBe(cloudMessage);
});

it("真实fetch云暂停将登记任务转等待，ready后沿原票据恢复且不启动人工暂停项", async () => {
  const requests: { path: string; body?: string }[] = [];
  let cloudReady = false;
  vi.stubGlobal("fetch", vi.fn(async (path: string, options: RequestInit) => {
    requests.push({ path, body: options.body as string });
    if (path === "/api/system/cloud-images") return json({ state: "ready", reason_code: null, message: "云图片服务正常" });
    expect(path).toBe("/api/images");
    return cloudReady ? json(completed) : json(cloudError, 503);
  }));
  const state = createQueue();
  const first = state.add("first.jpg"), manual = state.add("manual.jpg");
  await waitFor(() => expect(state.items().map((item) => item.stage)).toEqual(["waiting_cloud", "waiting_cloud"]));
  state.queue.pause(manual);
  expect(state.items().find((item) => item.id === first)).toMatchObject({ retryable: false, error: cloudMessage });
  const initialRequestId = state.transport.mock.calls[0][1].state!.clientRequestId;
  cloudReady = true;
  const status = await getCloudServiceStatus();
  state.queue.setCloudServicePaused(status.state === "ready" ? null : status.message);
  await waitFor(() => expect(state.items().find((item) => item.id === first)?.stage).toBe("duplicate"));
  expect(state.items().find((item) => item.id === manual)?.stage).toBe("paused");
  expect(state.registered).toHaveBeenCalledOnce();
  expect(state.transport).toHaveBeenCalledTimes(2);
  expect(state.transport.mock.calls[1][1].state).toMatchObject({ uploadId: "retained-upload", clientRequestId: initialRequestId });
  expect(requests.filter((item) => item.path === "/api/images").map((item) => JSON.parse(item.body!).upload_id)).toEqual(["retained-upload", "retained-upload"]);
  expect(requests.some((item) => item.path.includes("/uploads"))).toBe(false);
});

it("旧版丢失原因的failed不会自动归因，员工点一次重试后才沿原票据接入云等待恢复", async () => {
  let phase = 0;
  vi.stubGlobal("fetch", vi.fn(async () => phase === 0 ? json({ detail: cloudMessage }, 503) : phase === 1 ? json(cloudError, 503) : json(completed)));
  const state = createQueue(), id = state.add("old-failure.jpg");
  await waitFor(() => expect(state.items()[0].stage).toBe("failed"));
  expect(state.items()[0].retryable).toBe(true);
  state.queue.setCloudServicePaused(null);
  expect(state.items()[0].stage).toBe("failed");
  expect(state.transport).toHaveBeenCalledOnce();
  phase = 1; state.queue.retry(id);
  await waitFor(() => expect(state.items()[0].stage).toBe("waiting_cloud"));
  expect(state.transport.mock.calls[1][1].state?.uploadId).toBe("retained-upload");
  phase = 2; state.queue.setCloudServicePaused(null);
  await waitFor(() => expect(state.items()[0].stage).toBe("duplicate"));
  expect(state.transport.mock.calls[2][1].state?.uploadId).toBe("retained-upload");
  expect(state.registered).toHaveBeenCalledOnce();
});
