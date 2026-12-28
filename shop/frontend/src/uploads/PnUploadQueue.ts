import { ApiError } from "../api/client";
import { announceCloudServicePause, isCloudServicePaused } from "../api/cloud-service";
import { IMAGE_MIME_TYPES, MAX_IMAGE_BYTES, type ImageRegistration, type PnImage } from "../api/images";
import { cancelResumable, uploadResumable, uploadResumableFile, type ResumableUploadState, type ResumableFileOptions } from "../api/resumable";
import type { MatchedPn } from "../api/uploads";
import { compressPhonePhoto } from "../capture/compressPhonePhoto";
import type { SelectedFile } from "./collectFiles";
import { UploadPersistenceConflict, type SavedUpload, type UploadPersistence } from "./uploadPersistence";
import { getInbox, receiveInbox, retryInbox, type InboxItem } from "../api/inbox";
import { IMAGE_SELECTION_LIMIT_MESSAGE, MAX_IMAGES_PER_SELECTION } from "./uploadLimits";

export type PnUploadStage = "queued" | "preparing" | "signing" | "uploading" | "registering" | "receiving" | "waiting_cloud" | "paused" | "done" | "duplicate" | "failed" | "cancelled";
export interface PnUploadItem {
  id: number; pn: MatchedPn | null; name: string; stage: PnUploadStage; progress: number;
  bytes?: number; totalBytes?: number; speed?: number; eta?: number | null;
  previewUrl?: string; image?: PnImage; error?: string; uploaded: boolean; retryable: boolean; restored?: boolean;
  intake?: IntakeOptions; inboxId?: string; inbox?: InboxItem; restartRequired?: boolean; localFileMissing?: boolean; source?: "phone" | "upload"; isDefect?: boolean;
}
export interface IntakeOptions { groupId: string; recognize: boolean; clientOrder?: number }
export interface AddUploadOptions { intake?: IntakeOptions; source?: "phone" | "upload"; isDefect?: boolean; prepare?: boolean }
export interface QueueOptions {
  persistence?: UploadPersistence;
  onStorageError?: (message: string) => void;
  onReady?: () => void;
  transport?: typeof uploadResumable;
  intakeTransport?: typeof uploadResumableFile;
  receive?: typeof receiveInbox;
  readInbox?: typeof getInbox;
  retryInbox?: typeof retryInbox;
  cancelTransport?: typeof cancelResumable;
  timeoutMs?: number;
  now?: () => number;
  fetchPnImages?: (pnId: string, signal: AbortSignal) => Promise<PnImage[]>;
  /** 缩略图回读轮询间隔，默认 5 秒；仅用于测试缩短等待。 */
  thumbnailPollMs?: number;
}
export const isUploading = (item: PnUploadItem) => ["queued", "preparing", "signing", "uploading", "registering"].includes(item.stage);
export const isUnfinished = (item: PnUploadItem) => isUploading(item) || item.stage === "paused" || item.stage === "failed" || item.stage === "waiting_cloud" || item.stage === "receiving";
export const canPauseUpload = (item: PnUploadItem) => ["queued", "preparing", "signing", "uploading", "waiting_cloud"].includes(item.stage);
export const canCancelUpload = (item: PnUploadItem) => isUnfinished(item) && item.stage !== "registering" && !item.inboxId;

/** 认证用户级队列：所有页面共用文件槽，每个文件由 transport 串行处理分片。 */
export class PnUploadQueue {
  private readonly records = new Map<number, PnUploadItem>();
  private readonly files = new Map<number, File>();
  private readonly states = new Map<number, ResumableUploadState>();
  private readonly preparations = new Map<number, { prepare: boolean; prepared: boolean }>();
  private readonly controllers = new Map<number, AbortController>();
  private readonly cleanupControllers = new Set<AbortController>();
  private readonly samples = new Map<number, { time: number; bytes: number }>();
  private readonly listeners = new Set<(items: PnUploadItem[]) => void>();
  private readonly registeredListeners = new Set<(pn: MatchedPn, result: ImageRegistration) => void>();
  private readonly pending: number[] = [];
  private readonly slotWaiters: { signal: AbortSignal; resolve: (release: () => void) => void; reject: (error: Error) => void; abort: () => void }[] = [];
  private active = 0;
  private polling = false;
  private pollAt = 0;
  private readonly thumbnailPolls = new Map<string, { rounds: number; renewal: number; controller: AbortController; timer?: ReturnType<typeof setTimeout> }>();
  private readonly receiptController = new AbortController();
  // 标签页在同一毫秒打开也不会从同一序号起步；IDB 另做行级冲突检查。
  private nextId = crypto.getRandomValues(new Uint32Array(1))[0] * 1_000_000;
  private alive = true;
  private allPaused = false;
  private cloudPausedMessage: string | null = null;
  private progressTimer?: ReturnType<typeof setTimeout>;
  private ready: boolean;
  private saving: Promise<void> = Promise.resolve();
  private pendingSave: SavedUpload[] | null = null;
  private savingNow = false;
  private storageFailed = false;
  private readonly now: () => number;
  readonly initialized: Promise<void>;

  constructor(private readonly onChange: (items: PnUploadItem[]) => void, private readonly onRegistered: (pn: MatchedPn, result: ImageRegistration) => void, private readonly concurrency = 3, private readonly options: QueueOptions = {}) {
    this.now = options.now || Date.now;
    this.ready = !options.persistence;
    this.initialized = options.persistence ? this.restore() : Promise.resolve();
  }
  snapshot() { return Array.from(this.records.values(), (item) => ({ ...item })); }
  subscribe(listener: (items: PnUploadItem[]) => void) { this.listeners.add(listener); return () => { this.listeners.delete(listener); }; }
  subscribeRegistered(listener: (pn: MatchedPn, result: ImageRegistration) => void) { this.registeredListeners.add(listener); return () => { this.registeredListeners.delete(listener); }; }

  setCloudServicePaused(message: string | null) {
    if (!this.alive) return;
    this.cloudPausedMessage = message;
    for (const item of this.records.values()) {
      if (message && item.stage === "queued") {
        item.stage = "waiting_cloud"; item.error = message; this.resetRate(item);
      } else if (!message && item.stage === "waiting_cloud") {
        item.stage = this.allPaused ? "paused" : "queued"; item.error = undefined;
        if (!this.pending.includes(item.id)) this.pending.push(item.id);
      }
    }
    if (message) {
      for (const waiter of this.slotWaiters.splice(0)) {
        waiter.signal.removeEventListener("abort", waiter.abort);
        waiter.reject(new ApiError(503, message, { code: "cloud_paused" }));
      }
    }
    this.publish(); void this.persist().then(() => this.pump());
  }

  /** 未确认 PN 的贴码照只借用并发槽，仍需员工确认后才归档。 */
  acquireUploadSlot(signal: AbortSignal): Promise<() => void> {
    return new Promise((resolve, reject) => {
      if (!this.alive || signal.aborted) { reject(new DOMException("上传已取消", "AbortError")); return; }
      if (this.cloudPausedMessage) { reject(new ApiError(503, this.cloudPausedMessage, { code: "cloud_paused" })); return; }
      const waiter = { signal, resolve, reject, abort: () => {
        const index = this.slotWaiters.indexOf(waiter);
        if (index !== -1) this.slotWaiters.splice(index, 1);
        reject(new DOMException("上传已取消", "AbortError"));
      } };
      signal.addEventListener("abort", waiter.abort, { once: true });
      this.slotWaiters.push(waiter); this.pump();
    });
  }

  add(pn: MatchedPn | null, selected: SelectedFile[], options: AddUploadOptions = {}): number[] {
    if (!this.alive) return [];
    if (!pn && !options.intake) throw new Error("请先选择 PN 或使用共享收件箱。");
    if (selected.length > MAX_IMAGES_PER_SELECTION) throw new Error(IMAGE_SELECTION_LIMIT_MESSAGE);
    const ids = selected.map(({ file }, index) => {
      while (this.records.has(this.nextId)) this.nextId += 1;
      const id = this.nextId++;
      let error: string | undefined;
      if (!options.prepare && !IMAGE_MIME_TYPES.some((type) => type === file.type)) error = "仅支持 JPEG、PNG 和 WebP 图片。";
      else if (!file.size) error = "图片文件为空，请重新选择。";
      else if (!options.prepare && file.size > MAX_IMAGE_BYTES) error = "单张图片不能超过 20 MB，请重新选择。";
      else if (file.name.length > 255 || /[/\\\0]/.test(file.name)) error = "文件名无效或超过 255 个字符，请重命名后重新选择。";
      const item: PnUploadItem = { id, pn: pn ? { ...pn } : null, intake: options.intake && { ...options.intake, clientOrder: (options.intake.clientOrder || 0) + index }, name: file.name, stage: error ? "failed" : this.allPaused ? "paused" : this.cloudPausedMessage ? "waiting_cloud" : "queued", progress: 0, bytes: 0, totalBytes: file.size, speed: 0, eta: null, uploaded: false, retryable: false, error: error || this.cloudPausedMessage || undefined, source: options.source || "upload", isDefect: !!options.isDefect };
      this.records.set(id, item);
      if (!error) {
        this.files.set(id, file);
        this.states.set(id, { clientRequestId: crypto.randomUUID(), pnId: pn?.id });
        this.preparations.set(id, { prepare: !!options.prepare, prepared: false });
        item.previewUrl = URL.createObjectURL(file);
        this.pending.push(id);
      }
      return id;
    });
    this.publish();
    // client_request_id 必须先落盘，初始化响应丢失也可安全恢复同一次上传。
    void this.persist().then(() => this.pump());
    return ids;
  }
  retry(id: number) {
    const item = this.records.get(id);
    if (!this.alive || !item || item.stage !== "failed" || !item.retryable || item.restartRequired) return;
    if (item.inboxId) { void this.retryReceipt(item); return; }
    this.enqueue(item);
  }
  private async retryReceipt(item: PnUploadItem) {
    item.retryable = false; this.publish();
    try {
      const current = await (this.options.readInbox || getInbox)(item.inboxId!, this.receiptController.signal);
      if (!this.alive) return;
      item.inbox = current;
      if (current.status === "failed") item.inbox = await (this.options.retryInbox || retryInbox)(current.id, current.revision, this.receiptController.signal);
      if (!this.alive) return;
      item.stage = "receiving"; item.error = undefined; this.applyReceipt(item, item.inbox); this.publish(); await this.persist();
    } catch (error) { if (this.alive) { item.error = error instanceof Error ? error.message : "读取共享任务失败，请重试。"; item.retryable = true; this.publish(); } }
  }
  restart(id: number) {
    const item = this.records.get(id);
    if (!item || item.stage !== "failed" || !item.restartRequired || !this.files.has(id)) return;
    this.states.set(id, { clientRequestId: crypto.randomUUID(), pnId: item.pn?.id });
    item.inboxId = undefined; item.inbox = undefined;
    item.bytes = 0; item.progress = 0; item.uploaded = false; item.restartRequired = false;
    this.enqueue(item);
  }
  pause(id: number) {
    const item = this.records.get(id);
    if (!item || !canPauseUpload(item)) return;
    item.stage = "paused"; this.resetRate(item); this.controllers.get(id)?.abort();
    this.publish(); void this.persist(); this.pump();
  }
  resume(id: number) {
    const item = this.records.get(id);
    if (item?.stage === "paused") this.enqueue(item);
  }
  pauseAll() { this.allPaused = true; for (const item of this.records.values()) this.pause(item.id); }
  resumeAll() { this.allPaused = false; for (const item of this.records.values()) if (item.stage === "paused") this.enqueue(item); }
  retryAll() { for (const item of this.records.values()) this.retry(item.id); }
  cancel(id: number) {
    const item = this.records.get(id);
    if (!item || !canCancelUpload(item)) return;
    item.stage = "cancelled"; item.retryable = false; this.resetRate(item); this.controllers.get(id)?.abort();
    const state = this.states.get(id);
    this.files.delete(id); this.states.delete(id); this.preparations.delete(id); this.releasePreview(item);
    if (state) {
      const cleanup = new AbortController(); this.cleanupControllers.add(cleanup);
      void (this.options.cancelTransport || cancelResumable)(state, cleanup.signal).catch(() => {
        if (this.alive && item.stage === "cancelled") { item.error = "已停止上传，云端分片清理暂未完成，将按有效期自动清理。"; this.publish(); }
      }).finally(() => this.cleanupControllers.delete(cleanup));
    }
    this.publish(); void this.persist(); this.pump();
  }
  remove(id: number) {
    const item = this.records.get(id);
    if (!item || isUploading(item) || item.stage === "paused" || item.stage === "waiting_cloud" || item.stage === "receiving") return;
    if (item.stage === "failed") this.cancel(id);
    this.releasePreview(item); this.files.delete(id); this.states.delete(id); this.preparations.delete(id); this.records.delete(id);
    this.publish(); void this.persist();
  }
  clearFinished() { for (const item of this.records.values()) if (["done", "duplicate", "cancelled"].includes(item.stage)) this.remove(item.id); }
  previewLoaded(id: number) {
    const item = this.records.get(id);
    if (item?.image && item.previewUrl) { this.releasePreview(item); this.publish(); }
  }
  refreshImages(pnId: string, images: PnImage[]) {
    let changed = false;
    for (const item of this.records.values()) {
      if (item.pn?.id !== pnId || !item.image) continue;
      const latest = images.find((image) => image.id === item.image!.id);
      if (latest && (latest.thumb_url !== item.image.thumb_url || latest.thumbnail_status !== item.image.thumbnail_status)) { item.image = latest; changed = true; }
    }
    if (changed) this.publish();
  }
  /** 直传登记成功但缩略图仍在处理时，由队列自身限时回读，不依赖员工停留在商品列表页。 */
  private scheduleThumbnailPoll(pnId: string) {
    if (!this.options.fetchPnImages) return;
    const key = `pn:${pnId}`;
    const active = this.thumbnailPolls.get(key);
    if (active) { active.rounds = 0; active.renewal += 1; return; } // 续期时也使旧回读的停止判断失效。
    this.boundedPoll(key, async (signal) => {
      const images = await this.options.fetchPnImages!(pnId, signal);
      this.refreshImages(pnId, images);
      return [...this.records.values()].some((item) => item.pn?.id === pnId && item.image?.thumbnail_status === "pending");
    });
  }
  /** 共享收件箱收妥但缩略图未生成时按收据限时回读，手机路径的队列条目也能自动补齐预览。 */
  private scheduleInboxThumbnailPoll(inboxId: string) {
    const readInbox = this.options.readInbox || getInbox;
    this.boundedPoll(`inbox:${inboxId}`, async (signal) => {
      const receipt = await readInbox(inboxId, signal);
      let stillWaiting = false;
      for (const item of this.records.values()) {
        if (item.inboxId !== inboxId || !item.inbox) continue;
        if (receipt.thumb_url && !item.inbox.thumb_url) { item.inbox = { ...item.inbox, thumb_url: receipt.thumb_url }; this.publish(); }
        if (!item.inbox.thumb_url) stillWaiting = true;
      }
      return stillWaiting;
    });
  }
  /** 有界轮询：最多 12 轮（失败轮同样计入，防止持续失败时无限请求），间隔 thumbnailPollMs，dispose 可中止；step 返回 true 才继续。 */
  private boundedPoll(key: string, step: (signal: AbortSignal) => Promise<boolean>) {
    if (!this.alive || this.thumbnailPolls.has(key)) return;
    const poll = { rounds: 0, renewal: 0, controller: new AbortController(), timer: undefined as ReturnType<typeof setTimeout> | undefined };
    this.thumbnailPolls.set(key, poll);
    void (async () => {
      try {
        while (this.alive && this.thumbnailPolls.get(key) === poll && poll.rounds < 12) {
          const renewal = poll.renewal;
          poll.rounds += 1;
          let keepGoing = true;
          try { keepGoing = await step(poll.controller.signal); } catch { /* 单次失败不中止整个轮询，下一轮继续。 */ }
          if (this.thumbnailPolls.get(key) !== poll) return;
          // 回读已判定旧图就绪但尚未结束时，新图可能完成登记；不能沿用旧停止结果。
          if (poll.renewal !== renewal) keepGoing = true;
          if (!keepGoing || poll.rounds >= 12 || poll.controller.signal.aborted) break;
          await new Promise<void>((resolve) => {
            const done = () => resolve();
            poll.controller.signal.addEventListener("abort", done, { once: true });
            poll.timer = setTimeout(() => { poll.controller.signal.removeEventListener("abort", done); done(); }, this.options.thumbnailPollMs ?? 5000);
          });
        }
      } finally {
        if (this.thumbnailPolls.get(key) === poll) {
          this.thumbnailPolls.delete(key);
          if (poll.timer) clearTimeout(poll.timer);
          poll.controller.abort();
        }
      }
    })();
  }
  tick() {
    if (this.now() >= this.pollAt) { this.pollAt = this.now() + 3000; void this.pollReceipts(); }
    let changed = false;
    for (const item of this.records.values()) if (item.speed && this.now() - (this.samples.get(item.id)?.time || 0) > 3000) { item.speed = 0; item.eta = null; changed = true; }
    if (changed) this.publish();
  }
  async flush() { await this.initialized; await this.persist(); await this.saving; }
  dispose() {
    this.alive = false;
    this.receiptController.abort();
    for (const poll of this.thumbnailPolls.values()) { if (poll.timer) clearTimeout(poll.timer); poll.controller.abort(); }
    this.thumbnailPolls.clear();
    clearTimeout(this.progressTimer);
    for (const waiter of this.slotWaiters.splice(0)) { waiter.signal.removeEventListener("abort", waiter.abort); waiter.reject(new DOMException("上传已取消", "AbortError")); }
    for (const controller of this.controllers.values()) controller.abort();
    for (const controller of this.cleanupControllers) controller.abort();
    for (const item of this.records.values()) this.releasePreview(item);
    this.listeners.clear(); this.registeredListeners.clear();
    void this.saving.finally(() => this.options.persistence?.close());
    this.files.clear(); this.states.clear(); this.preparations.clear(); this.records.clear(); this.pending.length = 0;
  }
  private async restore() {
    try {
      const saved = await this.options.persistence!.load();
      if (!this.alive) return;
      for (const item of saved) {
        if (this.records.has(item.id)) continue;
        const missing = !item.file;
        this.records.set(item.id, { id: item.id, pn: item.pn, intake: item.intake, inboxId: item.inboxId, name: item.file?.name || item.fileName || item.state.fingerprint?.name || "原始照片", stage: item.inboxId ? "receiving" : missing ? "failed" : "paused", progress: 0, bytes: 0, totalBytes: item.file?.size ?? item.fileSize ?? item.state.fingerprint?.size ?? 0, speed: 0, eta: null, uploaded: false, retryable: false, localFileMissing: missing, error: missing && !item.inboxId ? "原文件丢失，请重新选择；如曾提交共享收件箱，请先核对共享任务，避免重复上传。" : undefined, source: item.source, isDefect: item.isDefect, previewUrl: item.file ? URL.createObjectURL(item.file) : undefined });
        if (item.file) this.files.set(item.id, item.file);
        this.states.set(item.id, item.state);
        this.preparations.set(item.id, { prepare: item.prepare, prepared: item.prepared });
      }
    } catch (error) { this.storageError(error); }
    finally { if (this.alive) { this.ready = true; this.publish(); this.options.onReady?.(); await this.persist(); this.pump(); } }
  }
  private storageError(error?: unknown) {
    this.storageFailed = true;
    this.options.onStorageError?.(error instanceof UploadPersistenceConflict ? error.message : "浏览器容量或权限不足，上传仅在本次页面会话中保留；切换系统页面可继续，刷新或关闭后需重新选择文件。");
  }
  private persist(): Promise<void> {
    if (!this.ready || !this.options.persistence || this.storageFailed || !this.alive) return this.saving;
    const saved: SavedUpload[] = [];
    for (const item of this.records.values()) {
      const file = this.files.get(item.id), state = this.states.get(item.id), prepare = this.preparations.get(item.id);
      if (isUnfinished(item) && state && prepare) saved.push({ id: item.id, pn: item.pn, intake: item.intake, inboxId: item.inboxId, file, fileName: item.name, fileSize: item.totalBytes, fileType: file?.type ?? state.fingerprint?.type, lastModified: file?.lastModified ?? state.fingerprint?.lastModified, state: { ...state }, source: item.source || "upload", isDefect: !!item.isDefect, ...prepare });
    }
    // 连续加入大量文件时只保留下一份最新快照，不积压 N 份包含相同 File 的写入。
    this.pendingSave = saved;
    if (!this.savingNow) { this.savingNow = true; this.saving = this.savePending(); }
    return this.saving;
  }
  private async savePending() {
    try {
      while (this.pendingSave) {
        const saved = this.pendingSave; this.pendingSave = null;
        await this.options.persistence!.save(saved);
      }
    } catch (error) { this.pendingSave = null; this.storageError(error); }
    finally { this.savingNow = false; }
  }
  private enqueue(item: PnUploadItem) {
    if (!this.files.has(item.id)) return;
    item.stage = this.cloudPausedMessage ? "waiting_cloud" : "queued"; item.error = this.cloudPausedMessage || undefined; item.retryable = false; this.resetRate(item);
    if (!this.pending.includes(item.id)) this.pending.push(item.id);
    this.publish(); void this.persist().then(() => this.pump());
  }
  private releasePreview(item: PnUploadItem) { if (item.previewUrl) URL.revokeObjectURL(item.previewUrl); item.previewUrl = undefined; }
  private resetRate(item: PnUploadItem) { item.speed = 0; item.eta = null; this.samples.delete(item.id); }
  private publish() { clearTimeout(this.progressTimer); this.progressTimer = undefined; if (this.alive) { const items = this.snapshot(); this.onChange(items); for (const listener of this.listeners) listener(items); } }
  private pump() {
    while (this.alive && this.ready && !this.cloudPausedMessage && this.active < Math.max(1, Math.min(3, this.concurrency))) {
      const waiter = this.slotWaiters.shift();
      if (waiter) {
        waiter.signal.removeEventListener("abort", waiter.abort);
        if (waiter.signal.aborted) { waiter.reject(new DOMException("上传已取消", "AbortError")); continue; }
        this.active += 1;
        let released = false;
        waiter.resolve(() => { if (!released) { released = true; this.active -= 1; this.pump(); } });
        continue;
      }
      const index = this.pending.findIndex((id) => this.records.get(id)?.stage === "queued" && !this.controllers.has(id));
      if (index === -1) break;
      const item = this.records.get(this.pending.splice(index, 1)[0])!;
      this.active += 1;
      const controller = new AbortController(); this.controllers.set(item.id, controller);
      void this.run(item, controller.signal).finally(() => { this.controllers.delete(item.id); this.active -= 1; this.pump(); });
    }
  }
  private applyReceipt(item: PnUploadItem, receipt: InboxItem) {
    item.inbox = receipt;
    if (["ready", "assigning", "assigned"].includes(receipt.status)) {
      item.stage = "done"; item.error = undefined; item.retryable = false; item.progress = 100; item.bytes = item.totalBytes;
      this.files.delete(item.id); this.states.delete(item.id); this.preparations.delete(item.id); this.releasePreview(item);
      if (!receipt.thumb_url) this.scheduleInboxThumbnailPoll(item.inboxId!);
    } else if (receipt.status === "failed") {
      item.stage = "failed"; item.restartRequired = receipt.error_code === "source_missing"; item.retryable = !item.restartRequired; item.error = item.restartRequired && item.localFileMissing ? "服务端原始文件与本机原文件均不可用，请重新选择图片；原共享任务仍保留追溯。" : receipt.error_message || "服务端接收失败，可从共享收件箱重试。";
    } else if (receipt.status === "deleted") {
      item.stage = "cancelled"; this.files.delete(item.id); this.states.delete(item.id); this.preparations.delete(item.id); this.releasePreview(item);
    }
  }
  private async pollReceipts() {
    if (this.polling || !this.alive) return;
    this.polling = true;
    const waiting = [...this.records.values()].filter((item) => item.stage === "receiving" && item.inboxId);
    let index = 0;
    try {
      await Promise.all(Array.from({ length: Math.min(3, waiting.length) }, async () => {
        while (index < waiting.length && this.alive) {
          const item = waiting[index++];
          try {
            const receipt = await (this.options.readInbox || getInbox)(item.inboxId!, this.receiptController.signal);
            if (!this.alive || !this.records.has(item.id)) return;
            this.applyReceipt(item, receipt);
          } catch { if (this.alive) item.error = "暂时无法读取云端保存结果；任务仍在服务端，可到共享收件箱查看。"; }
        }
      }));
      if (this.alive) { this.publish(); await this.persist(); }
    } finally { this.polling = false; }
  }
  private async run(item: PnUploadItem, signal: AbortSignal) {
    let firstProgress = true;
    let timeout: ReturnType<typeof setTimeout>;
    const resetTimeout = () => { clearTimeout(timeout); timeout = setTimeout(() => {
      if (!this.alive || signal.aborted) return;
      item.stage = "failed"; item.retryable = true; item.error = "上传长时间没有响应，请检查网络后重试，将从已完成分片继续。";
      this.resetRate(item); this.controllers.get(item.id)?.abort(); this.publish(); void this.persist();
    }, this.options.timeoutMs || 240_000); };
    resetTimeout();
    try {
      let file = this.files.get(item.id);
      if (!file) throw new Error("本地文件已释放，请重新选择。");
      const preparation = this.preparations.get(item.id)!;
      if (preparation.prepare && !preparation.prepared) {
        item.stage = "preparing"; this.publish();
        file = await compressPhonePhoto(file, signal);
        if (signal.aborted || !this.alive) return;
        this.files.set(item.id, file); preparation.prepared = true; item.totalBytes = file.size;
        await this.persist();
      }
      if (signal.aborted || !this.alive) return;
      this.samples.set(item.id, { bytes: item.bytes || 0, time: this.now() });
      const transferOptions: ResumableFileOptions = {
        pnId: item.pn?.id, source: item.source, isDefect: item.isDefect, state: this.states.get(item.id), signal,
        onState: async (state) => { if (this.alive && !signal.aborted && item.stage !== "cancelled") { this.states.set(item.id, { ...state }); await this.persist(); } },
        onStage: (stage) => { if (!signal.aborted && this.alive) { resetTimeout(); item.stage = stage; if (stage === "registering") item.uploaded = true; this.publish(); } },
        onProgress: ({ loaded, total }) => {
          if (signal.aborted || !this.alive) return;
          resetTimeout();
          const time = this.now();
          if (firstProgress) { this.samples.set(item.id, { bytes: loaded, time }); firstProgress = false; }
          const previous = this.samples.get(item.id)!;
          const elapsed = (time - previous.time) / 1000, delta = loaded - previous.bytes;
          if (elapsed >= 0.2 || delta < 0) {
            item.speed = delta > 0 && elapsed > 0 ? delta / elapsed : 0;
            this.samples.set(item.id, { time, bytes: loaded });
          }
          item.bytes = Math.max(0, Math.min(loaded, total)); item.totalBytes = total;
          item.progress = total > 0 ? Math.round(item.bytes / total * 100) : 0;
          item.eta = item.speed ? Math.max(0, total - item.bytes) / item.speed : null;
          this.progressTimer ??= setTimeout(() => this.publish(), 250);
        },
      };
      if (item.intake) {
        const session = await (this.options.intakeTransport || uploadResumableFile)(file, transferOptions);
        if (signal.aborted || !this.alive) return;
        const receipt = await (this.options.receive || receiveInbox)({ upload_id: session.upload_id, source: item.source || "upload", group_id: item.intake.groupId, client_order: item.intake.clientOrder || 0, recognize: item.intake.recognize, is_defect: item.isDefect, ...(item.pn ? { target_pn_id: item.pn.id } : {}) }, signal);
        if (signal.aborted || !this.alive) return;
        item.inboxId = receipt.id; item.stage = "receiving"; item.uploaded = true;
        this.applyReceipt(item, receipt);
        return;
      }
      const result = await (this.options.transport || uploadResumable)(file, { ...transferOptions, pnId: item.pn!.id });
      if (signal.aborted || !this.alive) return;
      item.image = result.image; item.stage = result.duplicate && !result.restored ? "duplicate" : "done";
      item.restored = result.restored; item.retryable = false; item.bytes = item.totalBytes; item.progress = 100; item.uploaded = true;
      this.files.delete(item.id); this.states.delete(item.id); this.preparations.delete(item.id);
      // 完成结果只保留元数据；缩略图未就绪也不能继续持有原图 Blob。
      this.releasePreview(item);
      if (result.image.thumbnail_status === "pending") this.scheduleThumbnailPoll(item.pn!.id);
      this.onRegistered(item.pn!, result); for (const listener of this.registeredListeners) listener(item.pn!, result);
    } catch (error) {
      if (signal.aborted || !this.alive) return;
      if (isCloudServicePaused(error)) {
        item.stage = "waiting_cloud"; item.error = error.message; item.retryable = false;
        this.setCloudServicePaused(error.message);
        announceCloudServicePause(error.message);
        return;
      }
      item.stage = "failed";
      item.restartRequired = !!(error && typeof error === "object" && "restartRequired" in error && error.restartRequired);
      item.retryable = this.files.has(item.id) && !(error instanceof ApiError && [400, 401, 403, 413, 422].includes(error.status)) && !item.restartRequired;
      const detail = error instanceof Error ? error.message : "操作未完成，请检查网络后重试。";
      item.error = item.restartRequired ? `${detail} 请选择重新上传，已过期的分片不能继续。` : item.retryable ? detail : `${detail} 请重新选择这张图片上传。`;
    } finally {
      clearTimeout(timeout!); this.resetRate(item); this.publish(); await this.persist();
    }
  }
}
