import type { PnImage } from "./image-types.ts";

export interface User {
  id: string;
  username: string;
  display_name: string;
  role: "admin" | "user";
  active: boolean;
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
  id: string;
  pn_norm: string;
  pn_display: string;
  source: "self" | "itsp";
  fill_status: FillStatus;
  confidence: number | null;
  brand: string | null;
  category_major: string | null;
  category_minor: string | null;
  summary: string | null;
  specs: Record<string, unknown>;
  has_image: boolean;
  main_image: PnImage | null;
  gallery_revision: number;
  images?: PnImage[];
  candidates?: PnImage[];
  created_at: string;
  updated_at: string;
  skus: Sku[];
}

export interface PnQuery {
  q?: string;
  category?: string;
  missing_image?: boolean;
  fill_status?: FillStatus;
  page?: number;
  page_size?: number;
}

export interface PnUpdate {
  brand?: string;
  category_major?: string;
  category_minor?: string;
  summary?: string;
  specs?: Record<string, unknown>;
  skus?: { grade: Grade; title: string; description: string }[];
}
