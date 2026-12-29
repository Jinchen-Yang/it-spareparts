/**
 * 维保展示板指标及概览数据契约（plan v1.3 §4.4/§4.5）。
 *
 * 六态信封（§4.6）：ready / partial / stale / not_imported / restricted / error。
 * not_imported / restricted / error 的 value 恒为 null —— 前端**任何状态都不渲染 0**
 * （铁律 5：未导入绝不伪装成 0）。渲染唯一入口是 components/maintenance/boss/StatCell。
 */
export type StatState =
  | "ready"
  | "partial"
  | "stale"
  | "not_imported"
  | "restricted"
  | "error";

export interface Stat<T = number | string | null> {
  state: StatState;
  value: T | null;
  as_of: string | null;
  unlinked?: number | null;
}

/** 「已知申请估算成本（含税）」五件套（§4.3）；缺价 → quality=incomplete「已知下限」。 */
export interface KnownCostValue {
  actual_amount: string | number;
  estimated_amount: string | number;
  /** null = 没有有效需求明细，不能把 SQL 聚合单位元 0 当成真实成本。 */
  known_amount: string | number | null;
  missing_lines: number;
  coverage_pct: number | null;
  quality: "actual_only" | "contains_estimate" | "incomplete";
}

export type KnownCostStat = Stat<KnownCostValue>;

export interface SourceHealth {
  readiness: "ready" | "partial" | "stale" | "not_imported";
  label: string;
  as_of: string | null;
  batch_id: string | null;
  uploaded_at: string | null;
  unlinked_rows: number | null;
}

export interface BoardHealth {
  sources: {
    wbdd: SourceHealth;
    ckd: SourceHealth;
    return_order: SourceHealth;
    rkd_inbound: SourceHealth;
  };
  stale_days: number;
}

export interface BoardWindow {
  from: string;
  to: string;
}

export interface BoardSummary {
  window: BoardWindow;
  orders_ytd: Stat<number>;
  lines_ytd: Stat<number>;
  known_apply_cost_inc_tax: KnownCostStat;
  prev_window: {
    window: BoardWindow;
    orders_ytd: Stat<number>;
    lines_ytd: Stat<number>;
    known_apply_cost_inc_tax: KnownCostStat;
  };
}

export interface AttentionItem {
  kind: string;
  project_id?: string | null;
  value?: unknown;
  evidence_link?: string | null;
}

export interface BoardAttention {
  items: AttentionItem[];
  registered_kinds: string[];
  /** M0-A 未拍板时为 "M0-A"：队列留空，不预置内容（不替业务拍板）。 */
  pending_decision: string | null;
}
