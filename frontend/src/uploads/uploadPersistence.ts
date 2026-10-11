import type { ResumableUploadState } from "../api/resumable";
import type { MatchedPn } from "../api/uploads";

/** 不保存临时签名、凭据或 Object URL；分片真值恢复时向服务端读取。 */
export interface SavedUpload {
  id: number;
  pn: MatchedPn;
  file: File;
  state: ResumableUploadState;
  source: "phone" | "upload";
  isDefect: boolean;
  prepare: boolean;
  prepared: boolean;
}
export interface UploadPersistence {
  load(): Promise<SavedUpload[]>;
  save(items: SavedUpload[]): Promise<void>;
  close(): void;
}

/** 每个登录用户单独的数据库；大文件仅首次写入，不随进度反复复制。 */
export class IndexedUploadPersistence implements UploadPersistence {
  private db?: Promise<IDBDatabase>;
  private known = new Map<number, { file: File; metadata: string }>();
  constructor(private readonly userId: string) {}
  private open() {
    if (!this.db) this.db = new Promise<IDBDatabase>((resolve, reject) => {
      if (typeof indexedDB === "undefined") { reject(new Error("此浏览器不支持本地续传存储")); return; }
      const request = indexedDB.open(`pn-uploads-v1:${this.userId}`, 1);
      request.onupgradeneeded = () => { request.result.createObjectStore("tasks", { keyPath: "id" }); request.result.createObjectStore("files"); };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error || new Error("无法打开本地续传存储"));
      request.onblocked = () => reject(new Error("其他页面占用本地续传存储"));
    });
    return this.db;
  }
  async load(): Promise<SavedUpload[]> {
    const db = await this.open();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(["tasks", "files"], "readonly");
      const tasks = tx.objectStore("tasks").getAll();
      const files = tx.objectStore("files").getAll();
      const keys = tx.objectStore("files").getAllKeys();
      tx.onerror = () => reject(tx.error); tx.onabort = () => reject(tx.error);
      tx.oncomplete = () => {
        const byId = new Map(keys.result.map((id, index) => [id, files.result[index]]));
        const restored: SavedUpload[] = [];
        for (const meta of tasks.result) {
          const file = byId.get(meta.id);
          if (!(file instanceof Blob) || !meta.state?.clientRequestId || !meta.pn?.id) continue;
          const savedFile = file instanceof File ? file : new File([file], meta.fileName, { type: meta.fileType, lastModified: meta.lastModified });
          restored.push({ ...meta, file: savedFile });
          this.known.set(meta.id, { file: savedFile, metadata: JSON.stringify(meta) });
        }
        resolve(restored);
      };
    });
  }
  async save(items: SavedUpload[]) {
    const db = await this.open();
    const next = new Map<number, { file: File; metadata: string }>();
    return new Promise<void>((resolve, reject) => {
      const tx = db.transaction(["tasks", "files"], "readwrite");
      for (const item of items) {
        const { file, ...rest } = item;
        const metadata = { ...rest, fileName: file.name, fileType: file.type, lastModified: file.lastModified };
        const serialized = JSON.stringify(metadata), previous = this.known.get(item.id);
        if (previous?.metadata !== serialized) tx.objectStore("tasks").put(metadata);
        if (previous?.file !== file) tx.objectStore("files").put(file, item.id);
        next.set(item.id, { file, metadata: serialized });
      }
      for (const id of this.known.keys()) if (!next.has(id)) { tx.objectStore("tasks").delete(id); tx.objectStore("files").delete(id); }
      tx.oncomplete = () => { this.known = next; resolve(); };
      tx.onerror = () => reject(tx.error); tx.onabort = () => reject(tx.error);
    });
  }
  close() { void this.db?.then((db) => db.close()).catch(() => {}); }
}
