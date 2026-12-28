import type { PnImage } from "../api/images";
import type { Grade } from "../api";
import type { BundleLimits } from "../api/bundles";

export function exportableImages(images: PnImage[], grade: Grade): PnImage[] {
  return images.filter((image) => image.status === "gallery" && (grade === "bad" || !image.is_defect)).sort((a, b) => a.sort_order - b.sort_order);
}

export function imageBatches(images: PnImage[], limits: BundleLimits): PnImage[][] {
  const batches: PnImage[][] = [];
  let batch: PnImage[] = [];
  let bytes = 0;
  for (const image of images) {
    if (batch.length && (batch.length >= limits.max_images || bytes + image.bytes > limits.max_bytes)) { batches.push(batch); batch = []; bytes = 0; }
    batch.push(image); bytes += image.bytes;
  }
  if (batch.length) batches.push(batch);
  return batches;
}

export function formatBytes(bytes: number) { return bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(2)} GB` : `${(bytes / 1024 ** 2).toFixed(1)} MB`; }
