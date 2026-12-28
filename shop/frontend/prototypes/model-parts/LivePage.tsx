import { useCallback, useEffect, useRef, useState } from "react";
import { errorText, statusCode } from "./editorRequests";
import { commandBody, validMembershipVersion, type Commit, type FindCandidates, type Receipt } from "./operations";
import type { Catalog } from "./types";
import Workbench from "./Workbench";

export type PoolView = {
  catalog: Catalog;
  canMaintain: boolean;
  maintenanceUrl: string | null;
};

import type { PoolServices } from "./poolServices";

export type PoolHost = PoolServices & {
  read(signal: AbortSignal): Promise<PoolView>;
  candidates: FindCandidates;
  command(input: Record<string, unknown>): Promise<Receipt>;
};

function requestId(): string {
  // getRandomValues 同样支持通过本地 HTTP 地址访问的验收副本。
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, n => n.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

export default function LivePage({ host }: { host: PoolHost }) {
  const [received, setReceived] = useState<{ host: PoolHost; view: PoolView } | null>(null);
  const view = received?.host === host ? received.view : null;
  const catalog = view?.catalog;
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const readRequest = useRef<AbortController | null>(null);
  const afterWrite = useRef<number | undefined>(undefined);
  const acknowledgedRevision = useRef(0);
  const active = useRef<PoolHost | null>(null);
  const pending = useRef<{ fingerprint: string; id: string; revision: number } | null>(null);
  const refresh = useCallback(async () => {
    readRequest.current?.abort();
    const request = new AbortController();
    readRequest.current = request;
    setLoading(true);
    try {
      const snapshot = await host.read(request.signal);
      if (request.signal.aborted) return;
      if (snapshot.catalog?.version !== 2 && snapshot.catalog?.version !== 3) throw new Error("机型目录版本与页面不兼容，请在服务更新后刷新清单。");
      if (snapshot.catalog.revision < acknowledgedRevision.current) throw new Error("最新保存的版本尚未读回，请再刷新清单。");
      setReceived({ host, view: snapshot }); setError("");
    } catch (cause) {
      if (request.signal.aborted) return;
      const status = statusCode(cause);
      if (status === 401 || status === 403) setReceived(null);
      setError(errorText(cause));
    } finally {
      if (!request.signal.aborted) setLoading(false);
    }
  }, [host]);
  useEffect(() => {
    active.current = host; acknowledgedRevision.current = 0;
    pending.current = null;
    setReceived(null); setError("");
    void refresh();
    function onFocus() { if (document.visibilityState !== "hidden") void refresh(); }
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onFocus);
    return () => {
      active.current = null; readRequest.current?.abort(); window.clearTimeout(afterWrite.current);
      document.removeEventListener("visibilitychange", onFocus);
      window.removeEventListener("focus", onFocus);
    };
  }, [host, refresh]);

  const commit: Commit = async (action, revision) => {
    if (!view?.canMaintain || error || active.current !== host) throw new Error("请刷新目录并核对当前账号的维护权限。");
    if (revision < acknowledgedRevision.current) throw new Error("上一项修改已保存，请等最新清单读回再继续。");
    if (action.action === "remove" && !validMembershipVersion(action.expectedMembershipVersion)) throw new Error("缺少归属版本，请刷新清单后再移出。");
    const body = commandBody(action);
    const fingerprint = JSON.stringify(body);
    // 只有对原预览的重试才取旧回执。员工按新版本重新核对后，即使内容相同也是新操作。
    const attempt = pending.current?.fingerprint === fingerprint && pending.current.revision === revision
      ? pending.current : { fingerprint, id: requestId(), revision };
    pending.current = attempt;
    let receipt: Receipt;
    try {
      receipt = await host.command({ ...body, requestId: attempt.id, expectedRevision: attempt.revision });
    } catch (cause) {
      if (active.current === host) {
        const status = statusCode(cause);
        // 超时、锁竞争或限流也可能出现在追查上一笔回执时，继续沿用原请求号。
        if (status && status >= 400 && status < 500 && ![408, 423, 429].includes(status)) pending.current = null;
        if (status === 409 || status === 401 || status === 403) await refresh();
      }
      throw cause;
    }
    if (active.current !== host) throw new Error("当前账号已切换，请重新打开目录。");
    pending.current = null;
    acknowledgedRevision.current = Math.max(acknowledgedRevision.current, receipt.revision);
    readRequest.current?.abort();
    setLoading(true);
    // 先让发起操作的表单展示回执。刷新后相应的待核行可能已被从页面移出。
    window.clearTimeout(afterWrite.current);
    afterWrite.current = window.setTimeout(() => { if (active.current === host) void refresh(); }, 0);
    return receipt;
  };

  const retry = <button type="button" className="btn" disabled={loading} onClick={() => void refresh()}>{loading ? "正在刷新…" : "刷新清单"}</button>;
  if (!view || !catalog) return <div className="model-workbench"><section className="workspace">
    <header className="page-heading"><h1>机型备件池</h1>{retry}</header>
    {error ? <p className="store-warning" role="alert">机型清单读取失败。{error}</p> : <p role="status">正在读取机型与备件清单…</p>}
  </section></div>;
  return <Workbench services={host} catalog={catalog} canMaintain={view.canMaintain} requireMembershipVersion commit={commit} findCandidates={host.candidates}
    maintenanceUrl={view.maintenanceUrl} toolbar={retry} noticeBar={<>
      {error && <p className="store-warning" role="alert">刷新失败，当前显示上次读取的清单。{error}</p>}
    </>} />;
}
