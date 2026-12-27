import { Alert } from "antd";
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { CLOUD_SERVICE_PAUSED_EVENT, getCloudServiceStatus, type CloudServiceStatus } from "../api/cloud-service";

const CloudServiceContext = createContext<CloudServiceStatus | null>(null);
export const useCloudService = () => useContext(CloudServiceContext);

/** 每个登录会话共用一份状态；页面查询不直接向云服务发起探测。 */
export default function CloudServiceProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<CloudServiceStatus | null>(null);
  useEffect(() => {
    let stopped = false;
    let controller: AbortController | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const refresh = async () => {
      clearTimeout(timer);
      controller?.abort(); const current = new AbortController(); controller = current;
      try {
        const next = await getCloudServiceStatus(current.signal);
        if (!stopped && !current.signal.aborted) setStatus(next);
      } catch { /* 网络失败不能推断服务已经恢复；继续保留最近状态。 */ }
      finally {
        if (!stopped && !current.signal.aborted) timer = setTimeout(() => void refresh(), 15_000);
      }
    };
    const paused = (event: Event) => {
      const message = (event as CustomEvent<{ message?: string }>).detail?.message;
      setStatus((previous) => ({
        state: "paused", reason_code: previous?.reason_code || null,
        message: message || "图片服务暂时不可用，已保留任务，恢复后自动继续。",
        paused_at: previous?.paused_at || null, next_probe_at: previous?.next_probe_at || null,
        last_probe_at: previous?.last_probe_at || null, recovered_at: previous?.recovered_at || null,
      }));
      void refresh();
    };
    window.addEventListener(CLOUD_SERVICE_PAUSED_EVENT, paused);
    void refresh();
    return () => { stopped = true; clearTimeout(timer); controller?.abort(); window.removeEventListener(CLOUD_SERVICE_PAUSED_EVENT, paused); };
  }, []);
  return <CloudServiceContext.Provider value={status}>
    {status?.state === "paused" && <Alert className="form-alert" showIcon type="warning" role="status"
      message={status.message || "图片服务暂时不可用，任务已等待恢复"}
      description={<span>任务进度已保留，服务恢复后自动继续；过期的上传会提示重新上传，手动暂停的上传仍由你决定是否继续。{status.next_probe_at && <> 下次检查：{new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(new Date(status.next_probe_at))}。</>}</span>} />}
    {children}
  </CloudServiceContext.Provider>;
}
