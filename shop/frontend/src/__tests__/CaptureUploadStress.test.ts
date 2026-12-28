// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { setCsrfToken } from "../api/client";
import type { ImageRegistration, PnImage } from "../api/images";
import type { Pn } from "../api/types";
import { BatchCaptureQueue } from "../capture/BatchCaptureQueue";
import { PnUploadQueue } from "../uploads/PnUploadQueue";

vi.mock("../capture/compressPhonePhoto", () => ({ compressPhonePhoto: vi.fn(async (file: File) => file) }));

const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
const product = (id: string): Pn => ({ id, pn_display: id, pn_norm: id, source: "self", fill_status: "confirmed", confidence: null, brand: null, category_major: null, category_minor: null, summary: null, specs: {}, has_image: false, main_image: null, gallery_revision: 0, images: [], candidates: [], skus: [], created_at: "2026-10-12", updated_at: "2026-10-12" });
const imageResult = (id: string, pnId: string): ImageRegistration => ({ image: { id, pn_id: pnId, file_no: 1, filename: id, url: "https://offline.example/image", thumb_url: null, width: 1, height: 1, bytes: 1, content_type: "image/png", source: "upload", status: "gallery", sort_order: 0, is_defect: false, thumbnail_status: "pending", created_at: "2026-10-12" } as PnImage, duplicate: false, restored: false, gallery_revision: 1 });
const photo = (name: string) => new File([name], name, { type: "image/png" });
// Drain promise continuations explicitly; transport completion order is controlled below.
const tick = async () => { for (let step = 0; step < 40; step++) await Promise.resolve(); };
let uploads: PnUploadQueue | undefined;
let captures: BatchCaptureQueue | undefined;
afterEach(async () => { await captures?.dispose(); uploads?.dispose(); captures = undefined; uploads = undefined; setCsrfToken(null); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("100标签组与300照片共享3上传槽、2识别槽：乱序仍唯一归属，取消释放且云恢复不启动人工暂停", async () => {
  setCsrfToken("offline-csrf");
  let nextBlob = 0;
  vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => `blob:stress-${++nextBlob}`); static revokeObjectURL = vi.fn(); });
  type Kind = "direct" | "label" | "ocr";
  const flights: { kind: Kind; name: string; done: boolean; finish: () => void }[] = [];
  const active = { direct: 0, label: 0, ocr: 0 }, peak = { uploads: 0, ocr: 0 };
  const start = <T,>(kind: Kind, name: string, signal: AbortSignal | null | undefined, value: T): Promise<T> => new Promise((resolve, reject) => {
    active[kind]++;
    peak.uploads = Math.max(peak.uploads, active.direct + active.label);
    peak.ocr = Math.max(peak.ocr, active.ocr);
    const flight = { kind, name, done: false, finish: () => settle() };
    const settle = (aborted = false) => {
      if (flight.done) return;
      flight.done = true; active[kind]--; signal?.removeEventListener("abort", abort);
      if (aborted) reject(new DOMException("已取消", "AbortError")); else resolve(value);
    };
    const abort = () => settle(true);
    flights.push(flight); signal?.addEventListener("abort", abort, { once: true });
    if (signal?.aborted) abort();
  });
  const directCalls: { name: string; pnId: string; requestId: string }[] = [];
  const completed: string[] = [];
  const cancelled = vi.fn(async () => {});
  uploads = new PnUploadQueue(() => {}, (_pn, result) => completed.push(result.image.id), 3, {
    cancelTransport: cancelled,
    transport: (file, options) => {
      directCalls.push({ name: file.name, pnId: options.pnId!, requestId: options.state!.clientRequestId });
      options.onStage?.("uploading");
      return start("direct", file.name, options.signal, imageResult(file.name, options.pnId!));
    },
  });
  const labelTickets = new Map<string, string>();
  const registrations: { upload_id: string; pn_id: string }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input), body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    if (path === "/api/uploads/sign") {
      const ticket = `ticket-${body.filename}`; labelTickets.set(ticket, body.filename);
      return json({ upload_id: ticket, method: "POST", url: `https://offline.example/oss/${ticket}`, fields: {}, headers: {}, expires_at: new Date(Date.now() + 3600_000).toISOString(), max_bytes: 20971520 });
    }
    if (path.startsWith("https://offline.example/oss/")) {
      const name = labelTickets.get(path.split("/").at(-1)!)!;
      expect((init!.body as FormData).get("file")).toMatchObject({ name });
      return start("label", name, init?.signal, new Response(null, { status: 204 }));
    }
    if (path === "/api/recognize") {
      const name = labelTickets.get(body.upload_id)!;
      // Different labels can have the same OCR value; they remain separate groups.
      const id = `LABEL-PN-${Number(name.slice(6, -4)) % 7}`;
      return start("ocr", name, init?.signal, json({ candidates: [{ raw_pn: id, pn_norm: id, confidence: 0.9, pn: product(id) }] }));
    }
    if (path.startsWith("/api/pn/")) return json(product(path.split("/").at(-1)!));
    if (path === "/api/images") { registrations.push(body); return json(imageResult(body.upload_id, body.pn_id)); }
    throw new Error(`未登记测试请求：${path}`);
  }));
  captures = new BatchCaptureQueue(() => {}, { acquireUploadSlot: (signal) => uploads!.acquireUploadSlot(signal) });
  captures.setCloudPaused("测试排队");
  uploads.pauseAll();
  const expectedPn = new Map<string, string>();
  const directIds: number[] = [];
  for (let group = 0; group < 100; group++) {
    const pn = product(`DIRECT-${group}`);
    const files = Array.from({ length: 3 }, (_, face) => {
      const name = `direct-${group}-${face}.png`; expectedPn.set(name, pn.id);
      return { file: photo(name), relativePath: name };
    });
    directIds.push(...uploads.add(pn, files));
    pn.id = "MUTATED-AFTER-ADD";
  }
  const captureIds: string[] = [];
  for (let batch = 0; batch < 10; batch++) captureIds.push(...await captures.addPhotos(Array.from({ length: 10 }, (_, index) => photo(`label-${batch * 10 + index}.png`))));
  expect(flights).toHaveLength(0);
  uploads.resumeAll(); await tick();
  expect(active.direct).toBe(3);
  captures.setCloudPaused(null); await tick();
  const cancelledNames = new Set(["direct-0-0.png", "direct-99-2.png"]);
  uploads.cancel(directIds[0]); uploads.cancel(directIds[299]);
  uploads.pause(directIds[100]);
  // Cancelling an active transfer releases its slot to an already waiting label upload.
  await tick(); expect(active.label).toBe(1); expect(active.direct).toBe(2);
  expect(cancelled).toHaveBeenCalledTimes(2);

  uploads.setCloudServicePaused("测试云暂停"); captures.setCloudPaused("测试云暂停");
  for (let round = 0; round < 10; round++) { flights.filter((item) => !item.done).reverse().forEach((item) => item.finish()); await tick(); }
  expect(active).toEqual({ direct: 0, label: 0, ocr: 0 });
  const beforeResume = flights.length; await tick(); expect(flights).toHaveLength(beforeResume);
  uploads.setCloudServicePaused(null); captures.setCloudPaused(null);
  for (let round = 0; round < 700; round++) {
    await tick();
    const waiting = flights.filter((item) => !item.done);
    if (!waiting.length && captures.snapshot().every((item) => item.phase === "review")) break;
    waiting.reverse().forEach((item) => item.finish());
  }
  await tick();
  expect(peak).toEqual({ uploads: 3, ocr: 2 });
  expect(active).toEqual({ direct: 0, label: 0, ocr: 0 });
  expect(completed).toHaveLength(297);
  expect(uploads.snapshot().find((item) => item.id === directIds[100])?.stage).toBe("paused");
  expect(uploads.snapshot().filter((item) => item.stage === "cancelled")).toHaveLength(2);
  expect(captures.snapshot().map((item) => item.id)).toEqual(captureIds);
  expect(captures.snapshot().every((item) => item.phase === "review")).toBe(true);
  expect(registrations).toEqual([]);
  expect(flights.filter((item) => item.kind === "label")).toHaveLength(100);
  expect(flights.filter((item) => item.kind === "ocr")).toHaveLength(100);
  const firstOcr = flights.findIndex((item) => item.kind === "ocr");
  expect(flights.slice(firstOcr + 1).some((item) => item.kind === "direct")).toBe(true);
  expect(flights.slice(firstOcr + 1).some((item) => item.kind === "label")).toBe(true);

  // Finishing later labels first never bypasses capture-order confirmation.
  const last = captures.snapshot().at(-1)!;
  await captures.chooseCandidate(last.id, last.candidates[0]); await captures.confirm(last.id);
  expect(registrations).toEqual([]);
  for (const group of captures.snapshot()) {
    await captures.chooseCandidate(group.id, group.candidates[0]); await captures.confirm(group.id);
  }
  expect(registrations).toHaveLength(100);
  expect(new Set(registrations.map((item) => item.upload_id)).size).toBe(100);
  registrations.forEach((entry, index) => expect(entry).toMatchObject({ upload_id: `ticket-label-${index}.png`, pn_id: `LABEL-PN-${index % 7}` }));
  expect(captures.snapshot().every((item) => item.phase === "complete" && item.previewUrl === null)).toBe(true);
  uploads.resume(directIds[100]); await tick(); flights.filter((item) => !item.done).forEach((item) => item.finish()); await tick();
  expect(completed).toHaveLength(298);
  expect(new Set(completed).size).toBe(298);
  expect(new Set(directCalls.map((item) => item.requestId)).size).toBe(299);
  expect(directCalls).toHaveLength(299);
  directCalls.forEach((entry) => expect(entry.pnId).toBe(expectedPn.get(entry.name)));
  expect(new Set(completed)).toEqual(new Set([...expectedPn.keys()].filter((name) => !cancelledNames.has(name))));
  expect(URL.revokeObjectURL).toHaveBeenCalledTimes(400);
}, 20_000);
