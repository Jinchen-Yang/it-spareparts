import type {
  XgjDelistInput, XgjDescriptionInput, XgjImageRef, XgjInventoryItem, XgjListingInput,
} from "../../api/xgj-listings";

export const PAGE_SIZE = 20;
export const MAX_BATCH = 200;
export const MAX_QUANTITY = 399960;
export const MAX_PRICE_CENTS = 100_000_000;
export const MAX_IMAGES = 9;
export const status: Record<XgjInventoryItem["state"], { label: string; color?: string }> = {
  unlisted: { label: "未上架" },
  queued: { label: "等待执行", color: "blue" },
  running: { label: "执行中", color: "blue" },
  published: { label: "在售", color: "green" },
  offline: { label: "已下架" },
  failed: { label: "操作失败", color: "red" },
  needs_review: { label: "需核对闲鱼状态", color: "orange" },
  legacy: { label: "历史挂牌", color: "orange" },
};

export interface CategoryOption { label: string; value: string }

export type ViewMode = "single" | "matrix";

export type ListingValues = {
  shop?: string;
  title?: string;
  quantity: number | null;
  price: number | null;
  categoryId: string | null;
  description: string;
  imageIds?: string[];
};

export type ListingDraft = ListingValues & {
  priceEdited?: boolean;
  baseRevision: XgjInventoryItem["listing_revision"];
  contentRevision?: string;
  baseMode: XgjInventoryItem["publish_mode"];
  baseQuantity: number | null;
  baseValues: ListingValues;
};

export type ListingOperation = {
  skuId: string;
  shop?: string;
  shopLabel?: string;
  key: string;
  product: string;
  detail?: string;
  preview?: { title?: string; description: string; images: XgjImageRef[] };
} & (
  | { action: "publish"; input: XgjListingInput }
  | { action: "delist"; input: XgjDelistInput }
  | { action: "description"; input: XgjDescriptionInput }
);

export type ListingConfirmation = {
  title: string;
  label: string;
  operations: ListingOperation[];
  skipped?: number;
  skipReasons?: string[];
  requestId?: string;
};
export type Submission = {
  operation: ListingOperation;
  status: "queued" | "rejected" | "unknown" | "not_sent";
  text: string;
};
export type InventorySession = {
  drafts: Record<string, ListingDraft>;
  feedback: Record<string, Submission>;
  pending?: PendingBatch;
};

export type PendingBatch = { id: string; operations: ListingOperation[] };

export const titleMax = 60;
export const descriptionMin = 5;
export const descriptionMax = 5000;
