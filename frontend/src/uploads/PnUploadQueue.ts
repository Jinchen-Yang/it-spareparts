import { ApiError } from "../api/client";
import { IMAGE_MIME_TYPES, MAX_IMAGE_BYTES, registerImage, signUpload, uploadToOss, type ImageRegistration, type PnImage, type UploadTicket } from "../api/images";
import type { MatchedPn } from "../api/uploads";
import type { SelectedFile } from "./collectFiles";
import { IMAGE_SELECTION_LIMIT_MESSAGE, MAX_IMAGES_PER_SELECTION } from "./uploadLimits";

export type PnUploadStage = "queued" | "signing" | "uploading" | "registering" | "done" | "duplicate" | "failed" | "cancelled";
export interface PnUploadItem {
  id: number;
  pn: MatchedPn;
  name: string;
  stage: PnUploadStage;
  progress: number;
  previewUrl?: string;
  image?: PnImage;
  error?: string;
  uploaded: boolean;
  retryable: boolean;
  restored?: boolean;
}

export const isUploading = (item: PnUploadItem) => ["queued", "signing", "uploading", "registering"].includes(item.stage);
export const canCancelUpload = (item: PnUploadItem) => ["queued", "signing", "uploading"].includes(item.stage) && !item.uploaded;

/** PN 已由拖放位置确定，不猜文件名；页面内统一限并发，避免每个 PN 各自抢满连接。 */
export class PnUploadQueue {
  private readonly records = new Map<number, PnUploadItem>();
  private readonly files = new Map<number, File>();
  private readonly tickets = new Map<number, UploadTicket>();
  private readonly controllers = new Map<number, AbortController>();
  private readonly pending: number[] = [];
  private active = 0;
  private nextId = 1;
  private alive = true;

  constructor(private readonly onChange: (items: PnUploadItem[]) => void, private readonly onRegistered: (pn: MatchedPn, result: ImageRegistration) => void, private readonly concurrency = 3) {}

  add(pn: MatchedPn, selected: SelectedFile[]): number[] {
    if (!this.alive) return [];
    if (selected.length > MAX_IMAGES_PER_SELECTION) throw new Error(IMAGE_SELECTION_LIMIT_MESSAGE);
    const ids = selected.map(({ file }) => {
      const id = this.nextId++;
      let error: string | undefined;
      if (!IMAGE_MIME_TYPES.some((type) => type === file.type)) error = "仅支持 JPEG、PNG 和 WebP 图片。";
      else if (!file.size) error = "图片文件为空，请重新选择。";
      else if (file.size > MAX_IMAGE_BYTES) error = "单张图片不能超过 20 MB，请重新选择。";
      else if (file.name.length > 255 || /[/\\\0]/.test(file.name)) error = "文件名无效或超过 255 个字符，请重命名后重新选择。";
      const item: PnUploadItem = { id, pn: { ...pn }, name: file.name, stage: error ? "failed" : "queued", progress: 0, uploaded: false, retryable: false, error };
      this.records.set(id, item);
      if (!error) {
        this.files.set(id, file);
        item.previewUrl = URL.createObjectURL(file);
        this.pending.push(id);
      }
      return id;
    });
    this.publish();
    this.pump();
    return ids;
  }

  retry(id: number) {
    const item = this.records.get(id);
    if (!this.alive || !item || item.stage !== "failed" || !item.retryable) return;
    item.stage = "queued";
    item.error = undefined;
    item.retryable = false;
    this.pending.push(id);
    this.publish();
    this.pump();
  }

  cancel(id: number) {
    const item = this.records.get(id);
    if (!item || !canCancelUpload(item)) return;
    item.stage = "cancelled";
    item.retryable = false;
    this.controllers.get(id)?.abort();
    this.files.delete(id);
    this.tickets.delete(id);
    this.releasePreview(item);
    this.publish();
    this.pump();
  }

  remove(id: number) {
    const item = this.records.get(id);
    if (!item || isUploading(item)) return;
    this.releasePreview(item);
    this.files.delete(id);
    this.tickets.delete(id);
    this.records.delete(id);
    this.publish();
  }

  /** OSS 缩略图真正显示后再释放本地预览，避免成功瞬间闪成空白。 */
  previewLoaded(id: number) {
    const item = this.records.get(id);
    if (item?.image && item.previewUrl) { this.releasePreview(item); this.publish(); }
  }

  refreshImages(pnId: string, images: PnImage[]) {
    let changed = false;
    for (const item of this.records.values()) {
      if (item.pn.id !== pnId || !item.image) continue;
      const latest = images.find((image) => image.id === item.image!.id);
      if (latest && (latest.thumb_url !== item.image.thumb_url || latest.thumbnail_status !== item.image.thumbnail_status)) { item.image = latest; changed = true; }
    }
    if (changed) this.publish();
  }

  dispose() {
    this.alive = false;
    for (const controller of this.controllers.values()) controller.abort();
    for (const item of this.records.values()) this.releasePreview(item);
    this.files.clear(); this.tickets.clear(); this.controllers.clear(); this.records.clear(); this.pending.length = 0;
  }

  private releasePreview(item: PnUploadItem) {
    if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
    item.previewUrl = undefined;
  }

  private publish() { if (this.alive) this.onChange(Array.from(this.records.values(), (item) => ({ ...item }))); }

  private pump() {
    while (this.alive && this.active < this.concurrency && this.pending.length) {
      const item = this.records.get(this.pending.shift()!);
      if (!item || item.stage !== "queued") continue;
      this.active += 1;
      const controller = new AbortController();
      this.controllers.set(item.id, controller);
      void this.run(item, controller.signal).finally(() => { this.controllers.delete(item.id); this.active -= 1; this.pump(); });
    }
  }

  private async run(item: PnUploadItem, signal: AbortSignal) {
    let ticket = this.tickets.get(item.id);
    try {
      if (!ticket) {
        const file = this.files.get(item.id);
        if (!file) throw new Error("本地文件已释放，请重新选择。");
        item.stage = "signing"; item.progress = 0; this.publish();
        ticket = await signUpload({ filename: file.name, bytes: file.size, content_type: file.type, pn_id: item.pn.id }, signal);
        if (signal.aborted || !this.alive) return;
        item.stage = "uploading"; this.publish();
        await uploadToOss(file, ticket, signal, (percent) => {
          if (!signal.aborted && this.alive) { item.progress = percent; this.publish(); }
        });
        if (signal.aborted || !this.alive) return;
        this.tickets.set(item.id, ticket);
        this.files.delete(item.id);
        item.uploaded = true;
      }
      item.stage = "registering"; this.publish();
      const result = await registerImage({ upload_id: ticket.upload_id, pn_id: item.pn.id, source: "upload" }, signal);
      if (signal.aborted || !this.alive) return;
      item.image = result.image;
      item.stage = result.duplicate && !result.restored ? "duplicate" : "done";
      item.restored = result.restored;
      item.retryable = false;
      this.tickets.delete(item.id);
      // 同一批反复拖入同图时，在 PN 的照片条中合并为一张。
      if (result.image) for (const previous of this.records.values()) {
        if (previous.id !== item.id && previous.pn.id === item.pn.id && previous.image?.id === result.image.id) {
          this.releasePreview(previous); this.records.delete(previous.id);
        }
      }
      this.onRegistered(item.pn, result);
    } catch (error) {
      if (signal.aborted || !this.alive) return;
      if (item.uploaded && error instanceof ApiError && [400, 409, 410, 413, 422].includes(error.status)) this.tickets.delete(item.id);
      item.stage = "failed";
      item.retryable = this.files.has(item.id) || this.tickets.has(item.id);
      const detail = error instanceof Error ? error.message : "操作未完成，请检查网络后重试。";
      item.error = item.retryable ? detail : `${detail} 请重新选择这张图片上传。`;
    }
    this.publish();
  }
}
