import { ApiError } from "../api/client";
import { IMAGE_MIME_TYPES, MAX_IMAGE_BYTES, registerImage, signUpload, uploadToOss, type UploadTicket } from "../api/images";
import { matchUploadFilenames, type MatchedPn } from "../api/uploads";
import { PnUploadQueue, type PnUploadItem } from "./PnUploadQueue";
import type { SelectedFile } from "./collectFiles";

export type BulkStage = "matching" | "unmatched" | "queued" | "signing" | "uploading" | "registering" | "waiting_cloud" | "done" | "duplicate" | "failed" | "paused" | "cancelled";

export interface BulkUploadItem {
  id: number;
  name: string;
  relativePath: string;
  stage: BulkStage;
  pn: MatchedPn | null;
  previewUrl?: string;
  error?: string;
  failureStep?: "match" | "upload";
  retryable: boolean;
  uploaded: boolean;
  restored?: boolean;
}

/** 页面存活期间持有文件；请求与本地预览在 dispose 时统一释放。 */
export class BulkUploadQueue {
  private readonly onChange: (items: BulkUploadItem[]) => void;
  private readonly items = new Map<number, BulkUploadItem>();
  private readonly files = new Map<number, File>();
  private readonly tickets = new Map<number, UploadTicket>();
  private readonly controller = new AbortController();
  private pending: number[] = [];
  private matching: Promise<void> = Promise.resolve();
  private nextId = 1;
  private running = false;
  private alive = true;
  private readonly sharedIds = new Map<number, number>();
  private unsubscribe?: () => void;

  constructor(onChange: (items: BulkUploadItem[]) => void, private readonly sharedQueue?: PnUploadQueue) {
    this.onChange = onChange;
    this.unsubscribe = sharedQueue?.subscribe((items) => this.syncShared(items));
  }

  private syncShared(items: PnUploadItem[]) {
    if (!this.alive) return;
    for (const item of this.items.values()) {
      const uploaded = items.find((entry) => entry.id === this.sharedIds.get(item.id));
      if (!uploaded) continue;
      item.stage = uploaded.stage === "preparing" ? "signing" : uploaded.stage === "receiving" ? "registering" : uploaded.stage;
      item.error = uploaded.error; item.retryable = uploaded.retryable;
      item.uploaded = uploaded.uploaded; item.restored = uploaded.restored;
      item.failureStep = uploaded.stage === "failed" ? "upload" : undefined;
    }
    this.publish();
  }

  add({ file, relativePath }: SelectedFile): number {
    const id = this.nextId++;
    if (!this.alive) return id;
    let error: string | undefined;
    if (!IMAGE_MIME_TYPES.some((type) => type === file.type)) error = "仅支持 JPEG、PNG 和 WebP 图片。";
    else if (!file.size) error = "图片文件为空，请重新选择。";
    else if (file.size > MAX_IMAGE_BYTES) error = "单张图片不能超过 20 MB，请重新选择。";
    else if (file.name.length > 255 || /[/\\\0]/.test(file.name)) error = "文件名无效或超过 255 个字符，请重命名后重新选择。";
    this.items.set(id, { id, name: file.name, relativePath, stage: error ? "failed" : "matching", pn: null, retryable: false, uploaded: false, error });
    if (!error) this.files.set(id, file);
    return id;
  }

  match(ids: number[]): Promise<void> {
    this.publish();
    this.matching = this.matching.then(async () => {
      for (let offset = 0; offset < ids.length && this.alive; offset += 200) {
        const batch = ids.slice(offset, offset + 200).map((id) => this.items.get(id)).filter((item): item is BulkUploadItem => !!item && item.stage === "matching");
        if (!batch.length) continue;
        try {
          const result = await matchUploadFilenames(batch.map((item) => item.name), this.controller.signal);
          if (!this.alive) return;
          if (result.items.length !== batch.length || result.items.some((value, index) => value.filename !== batch[index].name)) throw new Error("文件名匹配响应不完整，请重试。");
          batch.forEach((item, index) => {
            if (!this.items.has(item.id) || item.stage !== "matching") return;
            const pn = result.items[index].pn;
            if (pn) this.enqueue(item, pn);
            else { item.stage = "unmatched"; this.preview(item); }
          });
          this.publish();
          void this.process();
        } catch (error) {
          if (!this.alive) return;
          for (const item of batch) {
            if (!this.items.has(item.id)) continue;
            item.stage = "failed";
            item.failureStep = "match";
            item.retryable = true;
            item.error = error instanceof Error ? error.message : "匹配失败，请重试。";
            this.preview(item);
          }
          this.publish();
        }
      }
    });
    return this.matching;
  }

  assign(ids: number[], pn: MatchedPn) {
    if (!this.alive) return;
    for (const id of ids) {
      const item = this.items.get(id);
      if (item && (item.stage === "unmatched" || (item.stage === "failed" && item.failureStep === "match"))) this.enqueue(item, pn);
    }
    this.publish();
    void this.process();
  }

  retry(id: number) {
    const item = this.items.get(id);
    if (!this.alive || !item || item.stage !== "failed" || !item.retryable) return;
    const sharedId = this.sharedIds.get(id);
    if (sharedId !== undefined && this.sharedQueue) { this.sharedQueue.retry(sharedId); return; }
    item.error = undefined;
    item.retryable = false;
    if (item.failureStep === "match") {
      item.stage = "matching";
      this.publish();
      void this.match([id]);
    } else if (item.pn) {
      this.enqueue(item, item.pn);
      this.publish();
      void this.process();
    }
  }

  remove(id: number) {
    const item = this.items.get(id);
    if (!item || ["matching", "queued", "signing", "uploading", "registering"].includes(item.stage)) return;
    this.releasePreview(item);
    this.files.delete(id);
    this.tickets.delete(id);
    this.items.delete(id);
    this.publish();
  }

  dispose() {
    this.alive = false;
    this.controller.abort();
    this.unsubscribe?.();
    for (const item of this.items.values()) this.releasePreview(item);
    this.files.clear();
    this.tickets.clear();
    this.items.clear();
    this.pending = [];
  }

  private preview(item: BulkUploadItem) {
    const file = this.files.get(item.id);
    if (file && !item.previewUrl) item.previewUrl = URL.createObjectURL(file);
  }

  private releasePreview(item: BulkUploadItem) {
    if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
    item.previewUrl = undefined;
  }

  private enqueue(item: BulkUploadItem, pn: MatchedPn) {
    this.releasePreview(item);
    item.pn = pn;
    item.stage = "queued";
    item.error = undefined;
    item.failureStep = undefined;
    item.retryable = false;
    if (this.sharedQueue) {
      const file = this.files.get(item.id);
      if (!file) return;
      const [sharedId] = this.sharedQueue.add(pn, [{ file, relativePath: item.relativePath }]);
      this.sharedIds.set(item.id, sharedId); this.files.delete(item.id);
      this.syncShared(this.sharedQueue.snapshot());
    } else this.pending.push(item.id);
  }

  private publish() {
    if (this.alive) this.onChange(Array.from(this.items.values(), (item) => ({ ...item })));
  }

  private async process() {
    if (this.sharedQueue || this.running || !this.alive) return;
    this.running = true;
    try {
      while (this.pending.length && this.alive) {
        const item = this.items.get(this.pending.shift()!);
        if (!item?.pn) continue;
        let file = this.files.get(item.id);
        let ticket = this.tickets.get(item.id);
        try {
          if (!ticket) {
            if (!file) throw new Error("本地文件已释放，请重新选择。");
            item.stage = "signing"; this.publish();
            ticket = await signUpload({ filename: file.name, bytes: file.size, content_type: file.type, pn_id: item.pn.id }, this.controller.signal);
            if (!this.alive) return;
            item.stage = "uploading"; this.publish();
            await uploadToOss(file, ticket, this.controller.signal);
            if (!this.alive) return;
            this.tickets.set(item.id, ticket);
            this.files.delete(item.id);
            file = undefined;
            item.uploaded = true;
          }
          item.stage = "registering"; this.publish();
          const result = await registerImage({ upload_id: ticket.upload_id, pn_id: item.pn.id, source: "upload" }, this.controller.signal);
          if (!this.alive) return;
          this.tickets.delete(item.id);
          item.stage = result.duplicate && !result.restored ? "duplicate" : "done";
          item.restored = result.restored;
          item.retryable = false;
        } catch (error) {
          if (!this.alive) return;
          if (item.uploaded && error instanceof ApiError && [400, 409, 410, 413, 422].includes(error.status)) this.tickets.delete(item.id);
          item.stage = "failed";
          item.failureStep = "upload";
          item.retryable = this.files.has(item.id) || this.tickets.has(item.id);
          const message = error instanceof Error ? error.message : "上传未完成，请重试。";
          item.error = item.retryable ? message : `${message} 请重新选择这张图片上传。`;
        } finally { file = undefined; }
        this.publish();
      }
    } finally { this.running = false; }
  }
}
