import { useSyncExternalStore } from "react";
import api from "../api";

// 重算跨路由继续执行。只共享进度和版本，查询条件、利润行和回执都留在调用页。
let snapshot = { recomputing: false, revision: 0 };
const listeners = new Set<() => void>();

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

function publish(recomputing: boolean, revision: number) {
  snapshot = { recomputing, revision };
  listeners.forEach((listener) => listener());
}

export function useProfitRecompute() {
  return useSyncExternalStore(subscribe, () => snapshot);
}

export function isCurrentProfitRevision(revision: number) {
  return !snapshot.recomputing && snapshot.revision === revision;
}

interface RecomputeResult {
  sales_lines: number;
  no_cost: number;
  neg_margin: number;
  excluded_part?: number;
}

export async function recomputeProfit() {
  if (snapshot.recomputing) return null;
  const { revision } = snapshot;
  publish(true, revision);
  try {
    const { data } = await api.post<RecomputeResult>("/profit/recompute");
    return data;
  } finally {
    // 即使回执丢失，服务端也可能已提交，结束后统一按当前条件重读。
    publish(false, revision + 1);
  }
}
