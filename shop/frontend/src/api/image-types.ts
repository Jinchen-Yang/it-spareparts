export type ThumbnailStatus = "pending" | "ready" | "failed";

export interface PnImage {
  id: string;
  pn_id: string;
  file_no?: number;
  filename?: string;
  url: string;
  thumb_url: string | null;
  width: number;
  height: number;
  bytes: number;
  content_type: string;
  source: "phone" | "upload" | "crawl" | "legacy";
  status: "gallery" | "candidate" | "deleted";
  sort_order: number;
  is_defect: boolean;
  has_foreign_watermark?: boolean;
  thumbnail_status: ThumbnailStatus;
  created_at: string;
}

export interface UploadTicket {
  upload_id: string;
  method: "POST";
  url: string;
  fields: Record<string, string>;
  headers: Record<string, string>;
  expires_at: string;
  max_bytes: number;
}

export interface ImageRegistration {
  image: PnImage;
  duplicate: boolean;
  restored: boolean;
  gallery_revision: number;
}

export interface ImageUpdate {
  expected_revision: number;
  sort_order?: number;
  is_defect?: boolean;
  status?: "gallery";
}

export interface ImageUpdateResult {
  image: PnImage;
  gallery_revision: number;
}
