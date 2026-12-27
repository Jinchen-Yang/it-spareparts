import type { Pn } from "../api";
import type { PnImage } from "../api/images";
import type { BundleOptions, ImageBundle } from "../api/bundles";

export const photo = (id: string, order: number, extra: Partial<PnImage> = {}): PnImage => ({
  id, pn_id: "pn-export", filename: `PN-EXPORT_${order + 1}.jpg`, file_no: order + 1,
  url: `https://offline.example/${id}.jpg?signature=original`, thumb_url: `https://offline.example/${id}-thumb.jpg?signature=thumb`,
  width: 1200, height: 800, bytes: 1024 * 1024, content_type: "image/jpeg", source: "upload", status: "gallery", sort_order: order, is_defect: false, thumbnail_status: "ready", created_at: "2026-10-11T00:00:00Z", ...extra,
});
export const gallery = [photo("front", 0), photo("back", 1), photo("defect", 2, { is_defect: true }), photo("candidate", 3, { status: "candidate" }), photo("deleted", 4, { status: "deleted" })];
export const product: Pn = {
  id: "pn-export", pn_norm: "PN-EXPORT", pn_display: "PN-EXPORT", source: "self", fill_status: "confirmed", confidence: null,
  brand: "测试品牌", category_major: "测试品类", category_minor: null, summary: "测试商品", specs: {}, has_image: true, main_image: gallery[0], gallery_revision: 7, images: gallery, candidates: [],
  created_at: "2026-10-11T00:00:00Z", updated_at: "2026-10-11T00:00:00Z",
  skus: ["good", "bad"].map((grade) => ({ id: `sku-${grade}`, pn_id: "pn-export", grade: grade as "good" | "bad", title: grade === "good" ? "功能正常测试商品" : "坏件拆件测试商品", description: grade === "good" ? "好件描述\n功能正常" : "坏件描述\n仅供拆件，瑕疵见图", qty_on_hand: grade === "good" ? 5 : 2, stock_revision: 0, desc_status: "confirmed", desc_confidence: null })),
};
export const options: BundleOptions = { pn_id: product.id, grade: "bad", gallery_revision: 7, image_count: 3, total_bytes: 3 * 1024 * 1024, watermark_available: true, limits: { max_images: 1000, max_bytes: 1024 ** 3, part_max_images: 100, part_max_bytes: 128 * 1024 ** 2 } };
export const bundle: ImageBundle = { id: "bundle-1", pn_id: product.id, grade: "bad", gallery_revision: 7, watermark: false, status: "queued", image_count: 3, total_bytes: 3 * 1024 * 1024, archives: [], error: null, expires_at: null };
export const archive = { part: 1, filename: "PN-EXPORT_坏件_1.zip", image_count: 3, bytes: 3000, url: "https://offline.example/bundle.zip?signature=private", expires_at: "2099-10-11T08:00:00Z" };
export const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
