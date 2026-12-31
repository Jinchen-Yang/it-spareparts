import type { ShopOption, XgjInventoryItem } from "../../api/xgj-listings";
import {
  descriptionMin, MAX_IMAGES, MAX_QUANTITY,
  type ListingDraft, type ListingValues, type Submission,
} from "./model";

export function entryKey(skuId: string, shop?: string | null) {
  return shop ? `${skuId}::${shop}` : skuId;
}

export function normalizedDescription(value: string) {
  return value.replace(/\r\n?/g, "\n").trim();
}

export function weightedLength(value: string) {
  return Array.from(value).reduce((total, char) => total + (char.charCodeAt(0) < 128 ? 1 : 2), 0);
}

export function descriptionLength(value: string) {
  return weightedLength(normalizedDescription(value));
}

export function pnDescription(pn: string) {
  const number = pn.trim();
  return descriptionLength(number) < descriptionMin ? `PN：${number}` : number;
}

export function canChooseCategory(item: XgjInventoryItem, categoryIds?: Set<string>) {
  if (item.category_locked) return false;
  if (!item.category_source || item.category_source === "missing") return true;
  if (categoryIds && categoryIds.size > 0 && (!item.category_id || !categoryIds.has(item.category_id))) {
    return true;
  }
  return false;
}

export function sameIds(a?: string[], b?: string[]) {
  if (!a && !b) return true;
  if (!a || !b || a.length !== b.length) return false;
  return a.every((id, index) => id === b[index]);
}

export function warehousePrice(base: XgjInventoryItem) {
  if (base.default_price_cents !== undefined) return base.default_price_cents;
  // 兼容旧快照，只有未挂牌且未使用成交价的投影才提供 SKU 默认价。
  return !base.listing_id && base.price_source !== "last_sale" ? base.price : null;
}

export function projectForShop(base: XgjInventoryItem, shop: string, shopName?: string): XgjInventoryItem {
  const existing = base.listings?.find((row) => row.shop === shop);
  if (existing) {
    return {
      ...base,
      shop: existing.shop,
      shop_name: existing.shop_name ?? shopName ?? existing.shop,
      shop_locked: true,
      listing_id: existing.listing_id,
      listing_revision: existing.listing_revision,
      publish_mode: existing.publish_mode,
      state: existing.state,
      price: existing.price,
      previous_price_cents: existing.previous_price_cents ?? null,
      price_source: existing.price_source,
      quantity: existing.quantity,
      title: existing.title ?? base.title,
      listing_description: existing.listing_description,
      images: existing.images,
      image_ids: existing.image_ids ?? existing.images.map((img) => img.id),
      category_id: existing.category_id ?? base.category_id,
      category_name: existing.category_name ?? base.category_name,
      category_source: existing.category_source ?? base.category_source,
      category_locked: existing.category_locked,
      external_listing_id: existing.external_listing_id,
      item_id: existing.item_id,
      error: existing.error,
      publish_blocked: existing.publish_blocked ?? null,
      content_revision: existing.content_revision ?? base.content_revision,
    };
  }
  if (base.shop === shop) return base;
  const defaultPrice = warehousePrice(base);
  const lastSale = base.last_sale_price_cents ?? (base.price_source === "last_sale" ? base.price : null);
  const hasServerDefault = base.default_images !== undefined || !base.listing_id;
  const fallbackImages =
    base.default_images ??
    (!base.listing_id
      ? base.images
      : (base.gallery_images?.slice(0, MAX_IMAGES) ?? base.images));
  const categoryLocked = false;
  return {
    ...base,
    shop,
    shop_name: shopName ?? shop,
    shop_locked: false,
    listing_id: null,
    listing_revision: null,
    publish_mode: "create",
    state: "unlisted",
    price: defaultPrice ?? lastSale,
    previous_price_cents: null,
    price_source: defaultPrice == null && lastSale != null ? "last_sale" : undefined,
    quantity: null,
    title: base.suggested_title ?? base.title ?? base.pn,
    listing_description: base.suggested_description ?? base.description ?? pnDescription(base.pn),
    images: fallbackImages,
    image_ids: fallbackImages.map((img) => img.id),
    explicit_images_on_create: !hasServerDefault && fallbackImages.length > 0,
    category_locked: categoryLocked,
    category_source: base.category_source === "locked" ? "saved" : base.category_source,
    external_listing_id: null,
    item_id: null,
    error: null,
    publish_blocked: base.legacy_conflict ? "请核对历史挂牌" : (base.stock_known !== undefined && !base.content_revision ? base.publish_blocked : null),
  };
}

export function listingDefaults(item: XgjInventoryItem, priceCents = item.price, shopMeta?: ShopOption): ListingDraft {
  const description = item.listing_description ?? item.description ?? "";
  const isNonPro = shopMeta?.is_pro === false;
  const initial = isNonPro ? 1 : item.stock_known === true ? Math.max(1, Math.min(MAX_QUANTITY, item.stock || 1)) : 1;
  const restocked = item.stock_known === true && item.publish_mode === "relist" && item.quantity === 0;
  const baseImageIds = item.image_ids ?? item.images.map((img) => img.id);
  const baseValues: ListingValues = {
    shop: item.shop,
    title: item.title,
    quantity: isNonPro ? 1 : (restocked ? initial : item.quantity ?? initial),
    price: priceCents == null ? null : priceCents / 100,
    categoryId: item.category_id,
    description,
    imageIds: baseImageIds,
  };
  return {
    ...baseValues,
    baseValues,
    baseRevision: item.listing_revision,
    contentRevision: item.content_revision,
    baseMode: item.publish_mode,
    baseQuantity: item.quantity,
  };
}

export function rebaseDraft(item: XgjInventoryItem, draft: ListingDraft, keep: "all" | "publish" | "description", shopMeta?: ShopOption) {
  const defaults = listingDefaults(item, item.price, shopMeta);
  const keepPriceAndQuantity = keep !== "description";
  return {
    ...defaults,
    shop: keepPriceAndQuantity && !item.shop_locked && draft.shop !== draft.baseValues.shop ? draft.shop : defaults.shop,
    title: keep !== "publish" && draft.title !== draft.baseValues.title ? draft.title : defaults.title,
    quantity: keepPriceAndQuantity && draft.quantity !== draft.baseValues.quantity ? draft.quantity : defaults.quantity,
    priceEdited: keepPriceAndQuantity && draft.priceEdited,
    price: keepPriceAndQuantity && draft.priceEdited ? draft.price : defaults.price,
    categoryId: keepPriceAndQuantity && canChooseCategory(item) && draft.categoryId !== draft.baseValues.categoryId ? draft.categoryId : defaults.categoryId,
    description: keep !== "publish" && draft.description !== draft.baseValues.description ? draft.description : defaults.description,
    imageIds: keep !== "publish" && !sameIds(draft.imageIds, draft.baseValues.imageIds) ? draft.imageIds : defaults.imageIds,
  };
}

function keepEdited(draft: ListingDraft) {
  const { baseValues } = draft;
  if (
    draft.priceEdited ||
    draft.title !== baseValues.title ||
    draft.shop !== baseValues.shop ||
    draft.quantity !== baseValues.quantity ||
    draft.price !== baseValues.price ||
    draft.categoryId !== baseValues.categoryId ||
    draft.description !== baseValues.description ||
    !sameIds(draft.imageIds, baseValues.imageIds)
  ) return draft;
}

export function settleDraft(item: XgjInventoryItem, draft: ListingDraft, submission: Submission | undefined, shopMeta?: ShopOption) {
  if (
    submission?.status !== "queued" ||
    item.listing_revision === draft.baseRevision ||
    item.error ||
    (item.state !== "published" && item.state !== "offline" && item.state !== "unlisted")
  ) return draft;
  const operation = submission.operation;
  if (operation.input.expected_revision !== draft.baseRevision) return draft;
  if (operation.input.shop && operation.input.shop !== item.shop) return draft;
  if (
    operation.action === "description" &&
    item.listing_description === operation.input.description &&
    (!operation.input.title || item.title === operation.input.title) &&
    (!operation.input.image_ids || sameIds(item.image_ids, operation.input.image_ids))
  ) {
    return keepEdited(rebaseDraft(item, draft, "publish", shopMeta));
  }
  if (
    operation.action === "publish" &&
    item.state === "published" &&
    item.price === operation.input.price &&
    item.category_id === operation.input.category_id &&
    (item.quantity === operation.input.quantity || (operation.input.mode === "update" && operation.input.quantity === draft.baseQuantity)) &&
    (operation.input.description === undefined || item.listing_description === operation.input.description) &&
    (!operation.input.title || item.title === operation.input.title) &&
    (!operation.input.image_ids || sameIds(item.image_ids, operation.input.image_ids))
  ) {
    return operation.input.mode === "create" ? undefined : keepEdited(rebaseDraft(item, draft, "description", shopMeta));
  }
  return draft;
}
