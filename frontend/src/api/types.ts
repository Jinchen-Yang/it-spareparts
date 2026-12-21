import type { PnImage } from "./image-types.ts";

export interface User {
  inventree_enabled?: boolean;
  inventree_backend?: "shop" | "external" | null;
  id: string;
  username: string;
  display_name: string;
  role: "admin" | "user";
  active: boolean;
  can_view_purchase: boolean;
  created_at: string;
}

export interface Session {
  user: User;
  csrf_token: string;
}

export interface PageResult<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export type FillStatus = "pending" | "ai_filled" | "confirmed" | "needs_review";
export type Grade = "good" | "bad";

export interface Sku {
  id: string;
  pn_id: string;
  grade: Grade;
  title: string;
  description: string;
  qty_on_hand: number;
  stock_revision: number;
  desc_status: string;
  desc_confidence: number | null;
}

export interface Pn {
  warehouse_bound?: boolean | null;
  listing_copy?: { title: string; description: string } | null;
  catalog_revision?: number;
  catalog_completeness?: import("./catalogTasks").CatalogCompleteness;
  id: string;
  pn_norm: string;
  pn_display: string;
  source: "self" | "itsp";
  fill_status: FillStatus;
  confidence: number | null;
  brand: string | null;
  manufacturer?: string | null;
  ordered_pns?: string[];
  matched_ordered_pns?: string[];
  catalog_active?: boolean;
  master_part_id?: number | null;
  category_major: string | null;
  category_minor: string | null;
  summary: string | null;
  display_summary?: string | null;
  specs: Record<string, unknown>;
  has_image: boolean;
  main_image: PnImage | null;
  gallery_revision: number;
  images?: PnImage[];
  candidates?: PnImage[];
  // 写穿主数据时无法映射、仍保存在本地的参数键；非写穿响应为空。
  pn_master_unmapped_specs?: string[];
  created_at: string;
  updated_at: string;
  skus: Sku[];
}

export interface PnQuery {
  q?: string;
  category?: string;
  missing_image?: boolean;
  fill_status?: FillStatus;
  stock?: "in_stock" | "all";
  page?: number;
  page_size?: number;
}

export interface PnUpdate {
  expected_catalog_revision?: number;
  brand?: string;
  manufacturer?: string;
  category_major?: string;
  category_minor?: string;
  summary?: string;
  specs?: Record<string, unknown>;
  specs_patch?: Record<string, unknown | null>;
  skus?: { grade: Grade; title?: string; description?: string }[];
}

export type PnSuggestion = Pick<Pn, "id" | "pn_norm" | "pn_display" | "summary" | "display_summary" | "brand" | "manufacturer" | "ordered_pns" | "matched_ordered_pns" | "category_major" | "specs" | "skus">;
export interface FieldSource { source: string; value: unknown; part_id?: number; checked_at?: string; raw_key?: string; raw_value?: string; unit?: string; upstream_source?: string }
export interface ExcelDescription { description: string; parsed: { fields: Record<string, unknown>; conflicts: Record<string, unknown>; unparsed: string[] }; sources: { batch_id: string; row_number: number; sheet: string; ordered_pn: string; received_pn: string }[] }
export interface PnSources {
  field_sources: Record<string, FieldSource>;
  source_conflicts: Record<string, { value?: unknown; source: string; count?: number; status?: string }[]>;
  excel_descriptions: ExcelDescription[];
  itsp_snapshot: { status?: string; fields?: Record<string, unknown>; part_id?: number; pn?: string; checked_at?: string } | null;
}
export interface PnReceipt { ordered_pn: string | null; received_pn: string | null; grade: Grade; quantity: number; batch_id: string; batch_name: string }
export interface PnReceipts { items: PnReceipt[]; adjustments: { id?: string; grade: Grade; quantity?: number; qty?: number; reason: string; created_at?: string }[]; total_quantity: number }
