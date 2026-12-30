import { useLayoutEffect, useRef, useState } from "react";
import type { Overview } from "../../api";

export interface SubstituteReceipt {
  pn_a: string;
  pn_b: string;
}

export interface SubstituteControls {
  changed: (sourceId: number, receipt: SubstituteReceipt) => void;
  status: "refreshing" | "failed" | null;
  retry: () => void;
}

// 仅通知当前标签页已挂载的型号页。离开期间没有订阅者时，返回后的首次查询直接取新值。
const listeners = new Set<SubstituteControls["changed"]>();

interface Options {
  ov: Overview | null;
  session: string | null;
  urlPartId: string | null;
  urlPn: string | null;
  refresh: (id: number, token: string) => void;
  discard: () => void;
}

/** 只对已提交的当前路由重读，离开的写入方不直接操作新页面。 */
export function useSubstituteRefresh({ ov, session, urlPartId, urlPn, refresh, discard }: Options) {
  const [pending, setPending] = useState<{ id: number; failed: boolean } | null>(null);
  const [changes, setChanges] = useState<Array<SubstituteReceipt & { sourceId: number }>>([]);
  const selected = !!ov && (urlPartId ? Number(urlPartId) === ov.part.id : urlPn === ov.part.pn_std);
  const current = selected ? ov.part : null;
  const status = pending && current?.id === pending.id
    ? pending.failed ? "failed" : "refreshing"
    : null;

  // 按 ID 打开 B 时，在 GET 返回前尚不知道其 PN。只记录这次读取期间收到的变更。
  const reading = useRef<Set<number | string>>();
  const beginRead = () => {
    const changed = new Set<number | string>();
    reading.current = changed;
    return (part: Overview["part"]) => changed.has(part.id) || changed.has(part.pn_std);
  };

  useLayoutEffect(() => {
    if (!session) return;
    const receive: SubstituteControls["changed"] = (sourceId, { pn_a, pn_b }) => {
      if (session !== localStorage.getItem("token")) return;
      reading.current?.add(sourceId).add(pn_a).add(pn_b);
      setChanges(prev => [...prev, { sourceId, pn_a, pn_b }]);
    };
    listeners.add(receive);
    return () => { listeners.delete(receive); };
  }, [session]);

  const reread = (id: number) => {
    if (!session || session !== localStorage.getItem("token")) return;
    if (current?.id === id) setPending({ id, failed: false });
    refresh(id, session);
  };

  // 查询和回执可能在同一轮 React 更新中完成。以提交后的型号判断，两份回执也只刷新一次。
  useLayoutEffect(() => {
    if (!changes.length) return;
    setChanges([]);
    const affected = ov && changes.some(({ sourceId, pn_a, pn_b }) =>
      ov.part.id === sourceId || ov.part.pn_std === pn_a || ov.part.pn_std === pn_b);
    if (affected && !selected) discard();
    // 尚未展示的型号由 beginRead 处理，避免与在途查询同时触发第二次刷新。
    if (affected && current) reread(current.id);
  });

  // 后台重读完成前保留当前草稿，离开时不再复用旧关系。
  useLayoutEffect(() => {
    if (pending && current?.id !== pending.id) {
      if (ov?.part.id === pending.id) discard();
      setPending(null);
    }
  }, [pending, current, ov, discard]);

  const controls: SubstituteControls = {
    status,
    changed: (sourceId, receipt) => {
      if (!session || session !== localStorage.getItem("token")) return;
      for (const receive of listeners) receive(sourceId, receipt);
    },
    retry: () => { if (current && status === "failed") reread(current.id); },
  };
  return {
    controls,
    beginRead,
    accepted: () => { reading.current = undefined; setPending(null); },
    failed: () => setPending(prev => prev && { ...prev, failed: true }),
  };
}
