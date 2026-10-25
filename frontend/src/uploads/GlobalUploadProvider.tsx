import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { getPn } from "../api";
import { PnUploadQueue, isUnfinished, isUploading, type PnUploadItem, type QueueOptions } from "./PnUploadQueue";
import { IndexedUploadPersistence } from "./uploadPersistence";
import FloatingUploadPanel from "../components/FloatingUploadPanel";
import { useCloudService } from "../components/CloudServiceProvider";

interface UploadContextValue { queue: PnUploadQueue | null; items: PnUploadItem[]; storageNotice: string | null; restoring: boolean }
const UploadContext = createContext<UploadContextValue | null>(null);
/** 没有队列的独立页面仍可读待办；接收回执由队列继续核对。 */
export function useUploadInProgress() {
  const uploads = useContext(UploadContext);
  return uploads?.items.some((item) => isUploading(item) || item.stage === "receiving") ?? false;
}

/** 队列回读只取图库元数据；失败由队列自身限次重试，不弹提示。 */
const defaultFetchPnImages = async (pnId: string, signal: AbortSignal) => (await getPn(pnId, signal)).images || [];

export function GlobalUploadProvider({ userId, children, persistent = true, panel = true, queueOptions }: { userId: string; children: ReactNode; persistent?: boolean; panel?: boolean; queueOptions?: QueueOptions }) {
  const [items, setItems] = useState<PnUploadItem[]>([]);
  const [queue, setQueue] = useState<PnUploadQueue | null>(null);
  const [storageNotice, setStorageNotice] = useState<string | null>(null);
  const [restoring, setRestoring] = useState(persistent);
  const cloudService = useCloudService();
  useEffect(() => {
    let active = true;
    setItems([]); setStorageNotice(null); setRestoring(persistent);
    const next = new PnUploadQueue((value) => { if (active) setItems(value); }, () => {}, 3, {
      ...queueOptions,
      persistence: queueOptions?.persistence || (persistent ? new IndexedUploadPersistence(userId) : undefined),
      onStorageError: (message) => { if (active) setStorageNotice(message); },
      onReady: () => { if (active) setRestoring(false); },
      fetchPnImages: queueOptions?.fetchPnImages ?? defaultFetchPnImages,
    });
    setQueue(next);
    const timer = setInterval(() => next.tick(), 1000);
    return () => { active = false; clearInterval(timer); next.dispose(); };
  }, [userId, persistent, queueOptions]);
  useEffect(() => {
    if (cloudService && queue) queue.setCloudServicePaused(cloudService.state === "paused" ? cloudService.message || "图片服务暂时不可用，恢复后自动继续。" : null);
  }, [cloudService, queue]);
  useEffect(() => {
    if (!items.some(isUnfinished)) return;
    const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", beforeUnload);
    return () => window.removeEventListener("beforeunload", beforeUnload);
  }, [items.some(isUnfinished)]);
  return <UploadContext.Provider value={{ queue, items, storageNotice, restoring }}>{children}{panel && queue && <FloatingUploadPanel queue={queue} items={items} storageNotice={storageNotice} restoring={restoring} />}</UploadContext.Provider>;
}

export const useUploads = () => {
  const value = useContext(UploadContext);
  if (!value) throw new Error("上传队列尚未初始化");
  return value;
};
/** 独立组件预览也复用同一实现；正式应用由登录用户级 Provider 包裹所有路由。 */
export function UploadBoundary({ children }: { children: ReactNode }) {
  return useContext(UploadContext) ? <>{children}</> : <GlobalUploadProvider userId="component-preview" persistent={false} panel={false}>{children}</GlobalUploadProvider>;
}
