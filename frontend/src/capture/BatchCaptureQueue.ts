import { ApiError } from "../api/client";
import { createPn, getPn, lookupPn } from "../api/index";
import type { Pn } from "../api/types";
import { announceCloudServicePause, isCloudServicePaused } from "../api/cloud-service";
import { MAX_IMAGE_BYTES, registerImage, signUpload, uploadToOss } from "../api/images";
import { recognizePhoto, type PnCandidate } from "../api/recognize";
import { compressPhonePhoto } from "./compressPhonePhoto";
import type { CapturePersistence, SavedCaptureGroup } from "./batchCapturePersistence";

export type CaptureGroupPhase = "queued" | "preparing" | "uploading" | "recognizing" | "review" | "saving" | "complete" | "paused" | "waiting_cloud";
export interface CaptureGroup {
  id: string; order: number; name: string; phase: CaptureGroupPhase; previewUrl: string | null;
  candidates: PnCandidate[]; selected: Pn | null; newPn: string | null; fixed: boolean;
  ticketReady: boolean; expired: boolean; error: string | null; notice: string | null;
  busy: boolean; lookingUp: boolean;
  /** 识别物品的规范大类与置信度；旧数据或模型未给出时为 null。 */
  itemCategory: string | null; categoryConfidence: number | null;
}
interface RecordGroup extends SavedCaptureGroup { phase: CaptureGroupPhase; previewUrl: string | null; error: string | null; notice: string | null; lookingUp: boolean }
export interface BatchCaptureOptions {
  persistence?: CapturePersistence;
  acquireUploadSlot?: (signal: AbortSignal) => Promise<() => void>;
  onStorageError?: (message: string) => void;
  onReady?: () => void;
  now?: () => number;
}

const message = (error: unknown) => error instanceof Error ? error.message : "操作未完成，请重试。";
const busyPhases = new Set<CaptureGroupPhase>(["preparing", "uploading", "recognizing", "saving"]);
/** Persist product data, never short-lived gallery URLs returned by getPn. */
function durablePn(pn: Pn | null): Pn | null {
  if (!pn) return null;
  return { id: pn.id, pn_norm: pn.pn_norm, pn_display: pn.pn_display, source: pn.source, fill_status: pn.fill_status,
    confidence: pn.confidence, brand: pn.brand, category_major: pn.category_major, category_minor: pn.category_minor,
    summary: pn.summary, specs: pn.specs, has_image: pn.has_image, main_image: null, images: [], candidates: [],
    gallery_revision: pn.gallery_revision, created_at: pn.created_at, updated_at: pn.updated_at, skus: [] };
}

/** One immutable file/ticket identity per photo; only explicit per-group confirmation registers it. */
export class BatchCaptureQueue {
  private records = new Map<string, RecordGroup>();
  private controllers = new Map<string, AbortController>();
  private alive = true;
  private ready = false;
  private active = 0;
  private nextOrder = 0;
  private cloudPaused: string | null = null;
  private saving: Promise<void> = Promise.resolve();
  private disposal?: Promise<void>;
  private storageFailed = false;
  private persistenceWritable = true;
  readonly initialized: Promise<void>;
  constructor(private readonly onChange: (groups: CaptureGroup[]) => void, private readonly options: BatchCaptureOptions = {}) {
    this.initialized = this.restore();
  }
  private now() { return this.options.now?.() ?? Date.now(); }
  private expired(group: RecordGroup) { const expires = group.ticket && Date.parse(group.ticket.expires_at); return !!group.ticket && (!Number.isFinite(expires) || expires! <= this.now()); }
  snapshot(): CaptureGroup[] {
    return [...this.records.values()].sort((a, b) => a.order - b.order).map((group) => ({
      id: group.id, order: group.order, name: group.name, phase: group.phase, previewUrl: group.previewUrl,
      candidates: group.candidates, selected: group.selected, newPn: group.newPn, fixed: group.fixed,
      ticketReady: !!group.ticket?.uploaded && (!this.expired(group) || group.fixed), expired: this.expired(group),
      error: group.error, notice: group.notice, lookingUp: group.lookingUp, busy: group.lookingUp || busyPhases.has(group.phase),
      itemCategory: group.itemCategory ?? null, categoryConfidence: group.categoryConfidence ?? null,
    }));
  }
  private publish() { if (this.alive) this.onChange(this.snapshot()); }
  nextConfirmId() { return this.snapshot().find((group) => group.phase !== "complete")?.id ?? null; }
  async addPhotos(files: File[]): Promise<string[]> {
    await this.initialized;
    if (!this.alive) return [];
    if (files.length > 10) throw new Error("每次最多选择 10 张标签照片，可分次继续追加。");
    if (files.some((file) => !file.size || file.size > MAX_IMAGE_BYTES || !file.type.startsWith("image/"))) throw new Error("请选择有效照片，每张不能超过 20 MiB。");
    const ids = files.map((file) => {
      const id = crypto.randomUUID();
      this.records.set(id, { id, order: this.nextOrder++, name: file.name, file, prepared: null, ticket: null, candidates: [], selected: null,
        newPn: null, fixed: false, completed: false, reviewed: false, itemCategory: null, categoryConfidence: null,
        phase: this.cloudPaused ? "waiting_cloud" : "queued", previewUrl: URL.createObjectURL(file), error: null, notice: null, lookingUp: false });
      return id;
    });
    this.publish(); await this.persist(); this.pump(); return ids;
  }
  setCloudPaused(value: string | null) {
    if (!this.alive) return;
    this.cloudPaused = value;
    for (const group of this.records.values()) {
      if (value && group.phase === "queued") { group.phase = "waiting_cloud"; group.notice = value; }
      else if (!value && group.phase === "waiting_cloud") { group.phase = "queued"; group.notice = null; }
    }
    this.publish(); this.pump();
  }
  clearSelection(id: string) {
    const group = this.records.get(id);
    if (!this.alive || !group || group.fixed || group.completed) return;
    this.controllers.get(id)?.abort(); this.controllers.delete(id);
    group.lookingUp = false; group.selected = null; group.newPn = null; group.error = null; group.notice = null;
    group.phase = "review"; group.reviewed = true;
    this.publish(); void this.persist();
  }
  async lookup(id: string, raw: string) {
    if (!raw.trim()) return;
    return this.chooseCandidate(id, { raw_pn: raw.trim(), pn_norm: "", confidence: 0, pn: null });
  }
  async chooseCandidate(id: string, candidate: PnCandidate) {
    const group = this.records.get(id);
    if (!this.alive || !group || group.fixed || group.completed) return;
    this.clearSelection(id);
    const controller = this.begin(group); group.lookingUp = true; this.publish();
    try {
      const pn = candidate.pn ? await getPn(candidate.pn.id, controller.signal) : await lookupPn(candidate.raw_pn, controller.signal);
      if (this.current(group, controller)) group.selected = pn;
    } catch (error) {
      if (!this.current(group, controller)) return;
      if (!candidate.pn && error instanceof ApiError && error.status === 404) group.newPn = candidate.raw_pn;
      else group.error = message(error);
    } finally {
      if (this.current(group, controller)) { group.lookingUp = false; this.controllers.delete(id); this.publish(); await this.persist(); }
    }
  }
  async confirm(id: string) {
    const group = this.records.get(id);
    if (!this.alive || !group || group.completed || id !== this.nextConfirmId() || group.lookingUp || busyPhases.has(group.phase)) return;
    if (!group.ticket?.uploaded) { group.error = "请先上传这张标签照片，再确认归属。"; this.publish(); return; }
    if (!group.fixed && this.expired(group)) { group.error = "标签照片票据已过期，请重新上传后确认。"; this.publish(); return; }
    if (!group.selected && !group.newPn) return;
    const controller = this.begin(group); group.phase = "saving"; group.error = null; this.publish();
    try {
      if (!group.selected && group.newPn) {
        try {
          const created = await createPn(group.newPn, controller.signal);
          if (!this.current(group, controller)) return;
          group.selected = created;
        }
        catch (error) {
          if (!this.current(group, controller)) return;
          if (!(error instanceof ApiError && error.status === 409)) throw error;
          const existing = await lookupPn(group.newPn, controller.signal);
          if (!this.current(group, controller)) return;
          group.selected = existing;
          group.newPn = null; group.phase = "review"; group.notice = "这个 PN 刚刚已有记录，请核对后再次确认。";
          return;
        }
        if (!this.current(group, controller)) return;
      }
      await this.register(group, controller);
    } catch (error) { if (this.current(group, controller)) this.fail(group, error); }
    finally { if (this.current(group, controller)) { this.controllers.delete(id); this.publish(); await this.persist(); } }
  }
  retry(id: string) {
    const group = this.records.get(id);
    if (!this.alive || !group || group.completed || group.lookingUp || busyPhases.has(group.phase)) return;
    // An unknown registration result must be checked with its original ticket, even after expiry.
    if (!group.fixed && this.expired(group)) group.ticket = null;
    group.error = null; group.notice = null; group.phase = this.cloudPaused ? "waiting_cloud" : "queued";
    this.publish(); void this.persist().then(() => this.pump());
  }
  remove(id: string) {
    const group = this.records.get(id);
    if (!this.alive || !group || (group.fixed && !group.completed)) return;
    this.controllers.get(id)?.abort(); this.controllers.delete(id);
    if (group.previewUrl) URL.revokeObjectURL(group.previewUrl);
    this.records.delete(id); this.publish(); void this.persist();
  }
  private begin(group: RecordGroup) {
    this.controllers.get(group.id)?.abort(); const controller = new AbortController(); this.controllers.set(group.id, controller); return controller;
  }
  private current(group: RecordGroup, controller: AbortController) { return this.alive && !controller.signal.aborted && this.records.get(group.id) === group && this.controllers.get(group.id) === controller; }
  private pump() {
    if (!this.alive || !this.ready || this.cloudPaused) return;
    while (this.active < 2) {
      const group = [...this.records.values()].find((entry) => entry.phase === "queued" && !this.controllers.has(entry.id));
      if (!group) return;
      this.active += 1;
      const controller = this.begin(group);
      void this.process(group, controller).finally(() => { if (this.controllers.get(group.id) === controller) this.controllers.delete(group.id); this.active -= 1; this.pump(); });
    }
  }
  private async process(group: RecordGroup, controller: AbortController) {
    let release: (() => void) | undefined;
    try {
      if (!group.file) throw new Error("本地照片已丢失，请重新拍摄。");
      if (!group.ticket?.uploaded) {
        if (!group.prepared) {
          group.phase = "preparing"; this.publish();
          const file = await compressPhonePhoto(group.file, controller.signal);
          if (!this.current(group, controller)) return;
          group.prepared = file; await this.persist();
        }
        if (!this.current(group, controller)) return;
        group.phase = "uploading"; this.publish();
        release = await this.options.acquireUploadSlot?.(controller.signal);
        if (!this.current(group, controller)) return;
        const file = group.prepared;
        const ticket = await signUpload({ filename: file.name, bytes: file.size, content_type: file.type, ...(group.fixed && group.selected ? { pn_id: group.selected.id } : {}) }, controller.signal);
        if (!this.current(group, controller)) return;
        await uploadToOss(file, ticket, controller.signal);
        if (!this.current(group, controller)) return;
        group.ticket = { upload_id: ticket.upload_id, expires_at: ticket.expires_at, uploaded: true };
        await this.persist(); release?.(); release = undefined;
      }
      if (!this.current(group, controller)) return;
      if (group.fixed) { await this.register(group, controller); return; }
      if (this.expired(group)) { group.phase = "review"; group.error = "标签照片票据已过期，请点继续重新上传。"; return; }
      group.phase = "recognizing"; this.publish();
      const result = await recognizePhoto(group.ticket!.upload_id, controller.signal);
      if (!this.current(group, controller)) return;
      group.candidates = result.candidates; group.itemCategory = result.item_category ?? null; group.categoryConfidence = result.category_confidence ?? null;
      group.reviewed = true; group.phase = "review";
      group.notice = result.candidates.length ? "请逐组核对 PN，确认前不会登记照片。" : "未识别到 PN，可手动输入这张照片上的编号。";
    } catch (error) { if (this.current(group, controller)) this.fail(group, error); }
    finally { release?.(); if (this.current(group, controller)) { this.publish(); await this.persist(); } }
  }
  private async register(group: RecordGroup, controller: AbortController) {
    if (!group.selected || !group.ticket) return;
    group.fixed = true; group.newPn = null; group.phase = "saving"; group.error = null;
    await this.persist();
    if (!this.current(group, controller)) return;
    this.publish();
    const result = await registerImage({ upload_id: group.ticket.upload_id, pn_id: group.selected.id, source: "phone" }, controller.signal);
    if (!this.current(group, controller)) return;
    group.completed = true; group.phase = "complete"; group.file = null; group.prepared = null; group.ticket = null;
    group.notice = result.duplicate ? "这个 PN 已有同图，已确认登记。" : "标签照片已加入此 PN 图集。";
    if (group.previewUrl) URL.revokeObjectURL(group.previewUrl);
    group.previewUrl = null;
  }
  private fail(group: RecordGroup, error: unknown) {
    if (isCloudServicePaused(error)) {
      group.phase = "waiting_cloud"; group.notice = message(error); group.error = null;
      this.setCloudPaused(message(error)); announceCloudServicePause(message(error)); return;
    }
    group.phase = "review"; group.reviewed = true; group.error = message(error);
    if (error instanceof ApiError && [404, 410].includes(error.status)) { group.ticket = null; group.error += " 请重新上传这张照片。"; }
  }
  private async restore() {
    try {
      const groups = await this.options.persistence?.load() ?? [];
      if (!this.alive) return;
      for (const saved of groups.sort((a, b) => a.order - b.order)) {
        this.nextOrder = Math.max(this.nextOrder, saved.order + 1);
        const phase = saved.completed ? "complete" : saved.reviewed || saved.fixed ? "review" : "paused";
        const group: RecordGroup = { ...saved, phase, previewUrl: saved.file ? URL.createObjectURL(saved.file) : null, error: null, notice: saved.completed ? "此前已完成登记。" : "已恢复本地任务，请核对后继续。", lookingUp: false };
        if (!saved.fixed && this.expired(group)) group.error = "标签照片票据已过期，请重新上传后确认。";
        this.records.set(group.id, group);
      }
    } catch { this.persistenceWritable = false; this.storageError(); }
    finally { if (this.alive) { this.ready = true; this.publish(); this.options.onReady?.(); } }
  }
  private persist() {
    if (!this.options.persistence || !this.persistenceWritable) return Promise.resolve();
    const groups: SavedCaptureGroup[] = [...this.records.values()].map((group) => ({
      id: group.id, order: group.order, name: group.name, file: group.file, prepared: group.prepared,
      ticket: group.ticket && { ...group.ticket }, candidates: group.candidates.map((candidate) => ({
        raw_pn: candidate.raw_pn, pn_norm: candidate.pn_norm, confidence: candidate.confidence, match_type: candidate.match_type,
        category_consistency: candidate.category_consistency ?? null,
        pn: candidate.pn && { id: candidate.pn.id, pn_display: candidate.pn.pn_display, pn_norm: candidate.pn.pn_norm, brand: candidate.pn.brand, category_major: candidate.pn.category_major },
      })), selected: durablePn(group.selected), newPn: group.newPn, fixed: group.fixed, completed: group.completed, reviewed: group.reviewed,
      itemCategory: group.itemCategory ?? null, categoryConfidence: group.categoryConfidence ?? null,
    }));
    this.saving = this.saving.then(() => this.options.persistence!.save(groups)).catch(() => this.storageError());
    return this.saving;
  }
  private storageError() {
    if (!this.storageFailed) this.options.onStorageError?.("本地照片保存失败，当前页面仍可操作；请勿关闭页面，未完成照片可能需要重新选择。");
    this.storageFailed = true;
  }
  async flush() { if (this.disposal) { await this.disposal; return; } await this.initialized; await this.persist(); await this.saving; }
  dispose() {
    if (this.disposal) return this.disposal;
    this.alive = false;
    for (const controller of this.controllers.values()) controller.abort();
    for (const group of this.records.values()) if (group.previewUrl) URL.revokeObjectURL(group.previewUrl);
    // StrictMode / rapid navigation can unmount before load finishes. Never replace unread data with an empty snapshot.
    return this.disposal = (this.ready ? this.persist() : this.initialized).finally(() => this.options.persistence?.close());
  }
}
