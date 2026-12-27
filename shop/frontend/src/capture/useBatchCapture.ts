import { useEffect, useRef, useState } from "react";
import type { PnCandidate } from "../api/recognize";
import { BatchCaptureQueue, type BatchCaptureOptions, type CaptureGroup } from "./BatchCaptureQueue";
import { acquireCaptureOwnership, IndexedCapturePersistence } from "./batchCapturePersistence";

export interface UseBatchCaptureOptions extends BatchCaptureOptions { userId: string; cloudPausedMessage?: string | null }
// A rapid route remount must finish the previous page's last transaction before reading it.
const closingStores = new Map<string, Promise<void>>();
export function useBatchCapture(options: UseBatchCaptureOptions) {
  const latest = useRef(options); latest.current = options;
  const [groups, setGroups] = useState<CaptureGroup[]>([]);
  const [activeGroupId, setActiveGroupId] = useState<string | null>(null);
  const [queue, setQueue] = useState<BatchCaptureQueue | null>(null);
  const [ready, setReady] = useState(false);
  const [storageNotice, setStorageNotice] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    setGroups([]); setActiveGroupId(null); setReady(false); setStorageNotice(null);
    // Injected stores own their locking (unit tests); browser IndexedDB always requires one active capture page.
    const canPersist = !!latest.current.persistence || !!navigator.locks?.request;
    const ownership = !latest.current.persistence && canPersist ? acquireCaptureOwnership(options.userId) : null;
    const persistence = canPersist ? latest.current.persistence || new IndexedCapturePersistence(options.userId) : null;
    let storeLoaded = !persistence;
    const waitingNotice = "正在取得本账户的贴码队列；若其他标签页正在处理，请先离开那一页，本页会自动继续。";
    if (ownership) setStorageNotice(waitingNotice);
    if (!canPersist) setStorageNotice("当前浏览器不支持多标签保护，标签照片仅保留在本页；请完成后再关闭，刷新将需要重新选择照片。");
    const previousClose = closingStores.get(options.userId);
    const value = new BatchCaptureQueue((next) => { if (active) setGroups(next); }, {
      persistence: persistence ? {
        load: async () => {
          await previousClose; await ownership?.acquired;
          if (active) setStorageNotice((notice) => notice === waitingNotice ? null : notice);
          const saved = await persistence.load(); storeLoaded = true; return saved;
        },
        save: (groups) => persistence.save(groups), close: () => persistence.close(),
      } : undefined,
      acquireUploadSlot: (signal) => latest.current.acquireUploadSlot?.(signal) ?? Promise.resolve(() => {}),
      onStorageError: (text) => { if (active) setStorageNotice(text); },
      onReady: () => { if (active) setReady(true); },
      now: () => latest.current.now?.() ?? Date.now(),
    });
    value.setCloudPaused(latest.current.cloudPausedMessage || null); setQueue(value);
    return () => {
      active = false;
      // Release only after durable writes; if still waiting, abort immediately so disposal can finish.
      if (!storeLoaded) ownership?.release();
      const closing = value.dispose().finally(() => ownership?.release()); closingStores.set(options.userId, closing);
      void closing.finally(() => { if (closingStores.get(options.userId) === closing) closingStores.delete(options.userId); });
    };
  }, [options.userId]);
  useEffect(() => { queue?.setCloudPaused(options.cloudPausedMessage || null); }, [queue, options.cloudPausedMessage]);
  const nextConfirmId = groups.find((group) => group.phase !== "complete")?.id ?? null;
  const selectedId = groups.some((group) => group.id === activeGroupId) ? activeGroupId : nextConfirmId || groups[0]?.id || null;
  useEffect(() => {
    if (!groups.some((group) => group.phase !== "complete")) return;
    const listener = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", listener);
    return () => window.removeEventListener("beforeunload", listener);
  }, [groups.some((group) => group.phase !== "complete")]);
  return { groups, activeGroupId: selectedId, activeGroup: groups.find((group) => group.id === selectedId) || null, nextConfirmId, queue, ready, storageNotice,
    selectGroup: setActiveGroupId,
    addPhotos: (files: File[]) => queue?.addPhotos(files) ?? Promise.resolve([]),
    lookup: (id: string, raw: string) => queue?.lookup(id, raw),
    clearSelection: (id: string) => queue?.clearSelection(id),
    chooseCandidate: (id: string, candidate: PnCandidate) => queue?.chooseCandidate(id, candidate),
    confirm: (id: string) => queue?.confirm(id),
    retry: (id: string) => queue?.retry(id), remove: (id: string) => queue?.remove(id),
  };
}
