/**
 * 内存状态。页面上的动作直接改这里；刷新即回到初始样例。
 * 后端就绪后整个 src/mock 目录删除，src/api 换成 fetch。
 */
import {
  buildAudit,
  buildBatches,
  buildDossiers,
  buildInbox,
  DEFAULT_SETTINGS,
  USERS,
} from "./data.ts";
import type { AuditLog, BusinessSettings, Dossier, ImportBatch, InboxItem, User } from "../domain/types.ts";

export interface Store {
  users: User[];
  currentUserId: string;
  dossiers: Dossier[];
  batches: ImportBatch[];
  inbox: InboxItem[];
  settings: BusinessSettings;
  audit: AuditLog[];
  version: number;
}

const dossiers = buildDossiers();
export const store: Store = {
  users: USERS,
  currentUserId: "u_xiaozhao",
  dossiers,
  batches: buildBatches(dossiers),
  inbox: buildInbox(dossiers),
  settings: { ...DEFAULT_SETTINGS },
  audit: buildAudit(dossiers),
  version: 0,
};

const listeners = new Set<() => void>();
export function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}
export function notify(): void {
  store.version += 1;
  listeners.forEach((fn) => fn());
}
export function getVersion(): number {
  return store.version;
}

export function now(): string {
  return new Date().toISOString();
}
export function currentUser(): User {
  return store.users.find((u) => u.userId === store.currentUserId)!;
}
export function audit(action: string, entity: string, detail: string): void {
  store.audit.unshift({ at: now(), actor: currentUser().name, action, entity, detail });
}
