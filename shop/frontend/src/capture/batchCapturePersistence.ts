import type { Pn } from "../api/types";
import type { PnCandidate } from "../api/recognize";

/** Only the app ticket identity is durable. OSS signatures and object URLs never enter IndexedDB. */
export interface CaptureTicket { upload_id: string; expires_at: string; uploaded: boolean }
export interface SavedCaptureGroup {
  id: string; order: number; name: string; file: File | null; prepared: File | null;
  ticket: CaptureTicket | null; candidates: PnCandidate[]; selected: Pn | null;
  newPn: string | null; fixed: boolean; completed: boolean; reviewed: boolean;
  /** 识别物品的规范大类与置信度；旧记录或模型未给出时缺失。 */
  itemCategory?: string | null; categoryConfidence?: number | null;
}
export interface CapturePersistence {
  load(): Promise<SavedCaptureGroup[]>;
  save(groups: SavedCaptureGroup[]): Promise<void>;
  close(): void;
}

/** Hold a browser-managed user lock until page disposal; another tab reads only after acquiring it. */
export function acquireCaptureOwnership(userId: string): { acquired: Promise<void>; release: () => void } {
  const controller = new AbortController();
  let granted!: () => void, failed!: (error: unknown) => void, release!: () => void;
  const acquired = new Promise<void>((resolve, reject) => { granted = resolve; failed = reject; });
  const held = new Promise<void>((resolve) => { release = resolve; });
  // A page can disappear while its predecessor is still saving; consume rejection until load awaits it.
  void acquired.catch(() => {});
  void navigator.locks.request(`pn-label-capture:${userId}`, { mode: "exclusive", signal: controller.signal }, async () => {
    granted(); await held;
  }).catch(failed);
  return { acquired, release: () => { controller.abort(); release(); } };
}

/** Separate from the confirmed-PN upload queue, and isolated by authenticated user. */
export class IndexedCapturePersistence implements CapturePersistence {
  private db?: Promise<IDBDatabase>;
  private known = new Map<string, { file: File | null; prepared: File | null; metadata: string }>();
  constructor(private readonly userId: string) {}
  private open() {
    return this.db ??= new Promise<IDBDatabase>((resolve, reject) => {
      if (typeof indexedDB === "undefined") { reject(new Error("本地存储不可用")); return; }
      const request = indexedDB.open(`pn-label-capture-v1:${this.userId}`, 1);
      request.onupgradeneeded = () => { request.result.createObjectStore("groups", { keyPath: "id" }); request.result.createObjectStore("files"); };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
      request.onblocked = () => reject(new Error("本地存储被其他页面占用"));
    });
  }
  async load(): Promise<SavedCaptureGroup[]> {
    const db = await this.open();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(["groups", "files"], "readonly");
      const groups = tx.objectStore("groups").getAll(), files = tx.objectStore("files").getAll(), keys = tx.objectStore("files").getAllKeys();
      tx.onerror = () => reject(tx.error); tx.onabort = () => reject(tx.error);
      tx.oncomplete = () => {
        const byId = new Map(keys.result.map((key, index) => [key, files.result[index]]));
        const restored: SavedCaptureGroup[] = [];
        for (const meta of groups.result) {
          if (typeof meta.id !== "string" || !Number.isSafeInteger(meta.order)) continue;
          const restore = (kind: "original" | "prepared") => {
            const blob = byId.get(`${meta.id}:${kind}`), info = meta[kind];
            return blob instanceof Blob && info ? new File([blob], info.name, { type: info.type, lastModified: info.lastModified }) : null;
          };
          const file = restore("original"), prepared = restore("prepared");
          if (!file && !meta.completed) continue;
          const { original: _original, prepared: _prepared, ...data } = meta;
          restored.push({ ...data, file, prepared });
          this.known.set(meta.id, { file, prepared, metadata: JSON.stringify(meta) });
        }
        resolve(restored);
      };
    });
  }
  async save(groups: SavedCaptureGroup[]) {
    const db = await this.open();
    const next = new Map<string, { file: File | null; prepared: File | null; metadata: string }>();
    return new Promise<void>((resolve, reject) => {
      const tx = db.transaction(["groups", "files"], "readwrite");
      const info = (file: File | null) => file ? { name: file.name, type: file.type, lastModified: file.lastModified } : null;
      for (const group of groups) {
        const { file, prepared, ...data } = group;
        const metadata = { ...data, original: info(file), prepared: info(prepared) };
        const serialized = JSON.stringify(metadata), previous = this.known.get(group.id);
        if (previous?.metadata !== serialized) tx.objectStore("groups").put(metadata);
        for (const [kind, blob, before] of [["original", file, previous?.file], ["prepared", prepared, previous?.prepared]] as const) {
          if (blob !== before) {
            if (blob) tx.objectStore("files").put(blob, `${group.id}:${kind}`);
            else tx.objectStore("files").delete(`${group.id}:${kind}`);
          }
        }
        next.set(group.id, { file, prepared, metadata: serialized });
      }
      for (const id of this.known.keys()) if (!next.has(id)) {
        tx.objectStore("groups").delete(id);
        tx.objectStore("files").delete(`${id}:original`); tx.objectStore("files").delete(`${id}:prepared`);
      }
      tx.oncomplete = () => { this.known = next; resolve(); };
      tx.onerror = () => reject(tx.error); tx.onabort = () => reject(tx.error);
    });
  }
  close() { void this.db?.then((db) => db.close()).catch(() => {}); }
}
