import { useEffect, useMemo, useRef, useState, type MutableRefObject } from "react";
import { useQuery, type QueryClient } from "@tanstack/react-query";
import { Alert, Button, Card, Checkbox, Empty, Image, Input, InputNumber, Modal, Pagination, Segmented, Select, Spin, Tabs, Tag, Typography } from "antd";
import { Link, useSearchParams } from "react-router-dom";
import {
  delistXgjInventory, getXgjBatch, listXgjCategories, listXgjInventory, listXgjStoreListings,
  publishXgjInventory, syncXgjCategories, submitXgjBatch, updateXgjDescription, type XgjBatch, type XgjBatchOperation,
  type ShopOption, type XgjDelistInput, type XgjDescriptionInput, type XgjImageRef, type XgjInventoryItem,
  type XgjListingInput, type XgjShopListing,
} from "../api/xgj-listings";
import { useListingPrices, type ListingQuote } from "./xgjListingPrices";
import { ApiError } from "../api/client";
import { usePageCache } from "../cache/PageCache";
import ShopAccounts, { useShops } from "./XgjShopAccounts";
import { OrderRecords } from "./warehouse/Records";
import "./WarehousePage.css";
import XgjBatchHistory from "./XgjBatchHistory";
import { shopUrl } from "../deployment";
import "./XgjInventoryPage.css";

const PAGE_SIZE = 20;
const MAX_BATCH = 200;
const MAX_QUANTITY = 399960;
const MAX_PRICE_CENTS = 100_000_000;
const MAX_IMAGES = 9;
const inventoryKey = ["xgj-inventory"];
const status: Record<XgjInventoryItem["state"], { label: string; color?: string }> = {
  unlisted: { label: "未上架" },
  queued: { label: "等待执行", color: "blue" },
  running: { label: "执行中", color: "blue" },
  published: { label: "在售", color: "green" },
  offline: { label: "已下架" },
  failed: { label: "操作失败", color: "red" },
  needs_review: { label: "需核对闲鱼状态", color: "orange" },
  legacy: { label: "历史挂牌", color: "orange" },
};

interface CategoryOption { label: string; value: string }

type ViewMode = "single" | "matrix";

type ListingValues = {
  shop?: string;
  title?: string;
  quantity: number | null;
  price: number | null;
  categoryId: string | null;
  description: string;
  imageIds?: string[];
};

type ListingDraft = ListingValues & {
  priceEdited?: boolean;
  baseRevision: XgjInventoryItem["listing_revision"];
  contentRevision?: string;
  baseMode: XgjInventoryItem["publish_mode"];
  baseQuantity: number | null;
  baseValues: ListingValues;
};

type ListingOperation = {
  skuId: string;
  shop?: string;
  key: string;
  product: string;
  detail?: string;
  preview?: { title?: string; description: string; images: XgjImageRef[] };
} & (
  | { action: "publish"; input: XgjListingInput }
  | { action: "delist"; input: XgjDelistInput }
  | { action: "description"; input: XgjDescriptionInput }
);

type ListingConfirmation = {
  title: string;
  label: string;
  operations: ListingOperation[];
  skipped?: number;
  skipReasons?: string[];
  requestId?: string;
};
type Submission = {
  operation: ListingOperation;
  status: "queued" | "rejected" | "unknown" | "not_sent";
  text: string;
};
type InventorySession = {
  drafts: Record<string, ListingDraft>;
  feedback: Record<string, Submission>;
  pending?: PendingBatch;
};

type PendingBatch = { id: string; operations: ListingOperation[] };

// 草稿跟随登录会话的页面缓存实例，仅保存在内存里。
const inventorySessions = new WeakMap<QueryClient, InventorySession>();

const titleMax = 60;
const descriptionMin = 5;
const descriptionMax = 5000;

function entryKey(skuId: string, shop?: string | null) {
  return shop ? `${skuId}::${shop}` : skuId;
}

function normalizedDescription(value: string) {
  return value.replace(/\r\n?/g, "\n").trim();
}

function weightedLength(value: string) {
  return Array.from(value).reduce((total, char) => total + (char.charCodeAt(0) < 128 ? 1 : 2), 0);
}

function descriptionLength(value: string) {
  return weightedLength(normalizedDescription(value));
}

function pnDescription(pn: string) {
  const number = pn.trim();
  return descriptionLength(number) < descriptionMin ? `PN：${number}` : number;
}

function canChooseCategory(item: XgjInventoryItem, categoryIds?: Set<string>) {
  if (item.category_locked) return false;
  if (!item.category_source || item.category_source === "missing") return true;
  if (categoryIds && categoryIds.size > 0 && (!item.category_id || !categoryIds.has(item.category_id))) {
    return true;
  }
  return false;
}

function sameIds(a?: string[], b?: string[]) {
  if (!a && !b) return true;
  if (!a || !b || a.length !== b.length) return false;
  return a.every((id, index) => id === b[index]);
}

function projectForShop(base: XgjInventoryItem, shop: string, shopName?: string): XgjInventoryItem {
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
  if (!base.listings && base.shop === shop) return base;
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
    price: base.last_sale_price_cents ?? (base.listing_id ? null : base.price),
    previous_price_cents: null,
    price_source: base.last_sale_price_cents != null ? "last_sale" : undefined,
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

function listingDefaults(item: XgjInventoryItem, priceCents = item.price, shopMeta?: ShopOption): ListingDraft {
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

function rebaseDraft(item: XgjInventoryItem, draft: ListingDraft, keep: "all" | "publish" | "description", shopMeta?: ShopOption) {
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

function settleDraft(item: XgjInventoryItem, draft: ListingDraft, submission: Submission | undefined, shopMeta?: ShopOption) {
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

function resolveSelectedImages(item: XgjInventoryItem, imageIds?: string[]): XgjImageRef[] {
  const pool = item.gallery_images?.length ? item.gallery_images : item.images;
  if (!imageIds) return item.images;
  const byId = new Map(pool.map((img) => [img.id, img]));
  return imageIds.map((id) => byId.get(id)).filter((img): img is XgjImageRef => Boolean(img));
}

function listingActions(
  item: XgjInventoryItem,
  form: ListingDraft,
  categoryIds: Set<string>,
  shops: ShopOption[] | undefined,
  autoStockCapEnabled: boolean,
) {
  const listingConflict = form.baseRevision !== item.listing_revision || form.baseMode !== item.publish_mode;
  const conflict =
    listingConflict ||
    form.contentRevision !== item.content_revision ||
    (item.shop_locked && form.shop !== item.shop) ||
    (!!item.category_source && form.baseValues.categoryId !== item.category_id);
  const locked = ["queued", "running", "legacy", "needs_review"].includes(item.state);
  const { baseMode: mode, quantity, price, categoryId } = form;
  const shopMeta = shops?.find((option) => option.login === form.shop);
  const isNonPro = shopMeta?.is_pro === false;
  const cents = price == null ? 0 : Math.round(price * 100);
  const maxQuantity = isNonPro ? 1 : (autoStockCapEnabled ? Math.min(item.stock, MAX_QUANTITY) : MAX_QUANTITY);
  const baseCents = form.baseValues.price == null ? null : Math.round(form.baseValues.price * 100);
  const priceOnly = mode === "update" && quantity === form.baseQuantity && cents !== baseCents;
  const validQuantity =
    quantity != null &&
    Number.isSafeInteger(quantity) &&
    quantity >= 1 &&
    quantity <= maxQuantity;
  const validPrice = Number.isSafeInteger(cents) && cents >= 1 && cents <= MAX_PRICE_CENTS;
  const validCategory = !!categoryId && (canChooseCategory(item, categoryIds) ? categoryIds.has(categoryId) : categoryId === item.category_id);
  const entered = normalizedDescription(form.description);
  const invalidControl = /[\p{Cc}\p{Cf}\p{Surrogate}]/u.test(entered.replace(/[\n\t]/g, ""));
  const enteredLength = descriptionLength(entered);
  const pnFallback = mode === "create" && !invalidControl && enteredLength < descriptionMin ? pnDescription(item.pn) : undefined;
  const description = pnFallback ?? entered;
  const titleTrimmed = (form.title ?? "").trim();
  const titleChanged = form.title !== form.baseValues.title;
  const titleLen = weightedLength(titleTrimmed);
  const invalidTitle = titleChanged && (!titleTrimmed || titleLen > titleMax || /[\p{Cc}\p{Cf}\p{Surrogate}]/u.test(titleTrimmed));
  const imagesChanged = !sameIds(form.imageIds, form.baseValues.imageIds);
  const selectedImages = resolveSelectedImages(item, form.imageIds);
  const shop = form.shop ? { shop: form.shop } : {};
  const textChanged = titleChanged || description !== normalizedDescription(form.baseValues.description);
  const copyOrImageChanged = textChanged || imagesChanged;
  const length = pnFallback ? descriptionLength(pnFallback) : enteredLength;
  const validDescription = length >= descriptionMin && length <= descriptionMax && !invalidControl;
  const publishedTitle = mode === "create" && titleChanged && !invalidTitle ? titleTrimmed : undefined;
  const publishedDescription = mode === "create" && textChanged ? description : undefined;
  const publishedImageIds =
    mode === "create" &&
    (imagesChanged || Boolean(item.explicit_images_on_create)) &&
    selectedImages.length > 0
      ? selectedImages.map((img) => img.id)
      : undefined;
  const canEditDescription = !item.legacy_conflict && (mode === "create" || item.category_locked);
  const product = `${item.pn} ${item.quality === "good" ? "好件" : "坏件"}`;
  const key = entryKey(item.sku_id, form.shop);
  const operationBase = { skuId: item.sku_id, shop: form.shop, key, product };
  const writable = !locked && !conflict;
  const shopUnavailable = shops !== undefined && (
    shops.length === 0 ? !!form.shop : !shops.some((option) => option.login === form.shop)
  );
  const shopWarning = shopUnavailable && (shops?.length && !item.shop_locked
    ? "所选店铺已不可用，请重新选择上架店铺"
    : "所属店铺不可用，请同步授权和 ERP 权益");
  const block = item.publish_blocked || shopWarning || (
    autoStockCapEnabled && item.stock_known === false
      ? "可售库存未知，请核对仓库"
      : item.stock_known === true && !item.content_revision
        ? "缺少商品版本，请刷新核对"
        : null
  );
  const needsDescription = mode === "create" && (textChanged || item.stock_known !== undefined);
  const hasImages = item.category_locked ? (imagesChanged ? selectedImages.length > 0 : true) : selectedImages.length > 0;
  const reason = block || (
    item.legacy_conflict ? "请核对历史挂牌"
      : locked ? status[item.state].label
        : conflict ? "库存或商品资料已变化"
          : isNonPro && quantity != null && quantity > 1 ? "普通号单件商品只能挂 1 件"
            : !validQuantity ? "请核对上架数量"
              : !hasImages ? "请补充商品图片"
                : !validPrice ? "请填写单价"
                  : !validCategory ? (categoryIds.size ? "请选择闲鱼类目" : "请先同步闲鱼类目")
                    : invalidTitle ? `标题须为 1–${titleMax} 字符`
                      : needsDescription && !validDescription ? "请核对商品简介"
                        : null
  );
  const actions: { publish?: ListingOperation; delist?: ListingOperation; description?: ListingOperation } = {};
  if (!reason && quantity != null && categoryId) {
    const money = `¥ ${(cents / 100).toFixed(2)} / 件`;
    actions.publish = {
      ...operationBase,
      action: "publish",
      detail: priceOnly ? `新单价 ${money}` : `${quantity} 件 · ${money}`,
      preview: (item.title || item.stock_known !== undefined || imagesChanged) && mode !== "update" ? {
        title: publishedTitle ?? item.title,
        description: mode === "create" ? description : item.listing_description,
        images: selectedImages,
      } : undefined,
      input: {
        ...shop,
        quantity,
        price: cents,
        category_id: categoryId,
        mode,
        expected_revision: form.baseRevision,
        ...(form.contentRevision === undefined ? {} : { content_revision: form.contentRevision }),
        ...(publishedTitle === undefined ? {} : { title: publishedTitle }),
        ...(publishedDescription === undefined ? {} : { description: publishedDescription }),
        ...(publishedImageIds === undefined ? {} : { image_ids: publishedImageIds }),
      },
    };
  }
  if (!locked && !listingConflict && item.state === "published" && item.listing_revision) {
    actions.delist = { ...operationBase, action: "delist", input: { ...shop, expected_revision: item.listing_revision } };
  }
  if (
    writable &&
    canEditDescription &&
    item.category_locked &&
    item.listing_revision &&
    copyOrImageChanged &&
    validDescription &&
    !invalidTitle &&
    (!imagesChanged || selectedImages.length > 0)
  ) {
    actions.description = {
      ...operationBase,
      action: "description",
      preview: {
        title: titleTrimmed || form.title,
        description,
        images: selectedImages,
      },
      input: {
        ...shop,
        ...(titleChanged ? { title: titleTrimmed } : {}),
        description,
        ...(imagesChanged ? { image_ids: selectedImages.map((img) => img.id) } : {}),
        expected_revision: form.baseRevision ?? item.listing_revision,
      },
    };
  }
  return {
    actions,
    canEditDescription,
    conflict,
    invalidControl,
    invalidTitle,
    imagesChanged,
    selectedImages,
    isNonPro,
    length,
    locked,
    maxQuantity,
    product,
    reason,
    block,
    pnFallback,
    shopUnavailable,
    invalidDescription: (textChanged || needsDescription) && !validDescription,
  };
}

function singleConfirmation(operation: ListingOperation): ListingConfirmation {
  if (operation.action === "description") {
    const hasImages = operation.input.image_ids !== undefined;
    return {
      title: hasImages ? "确认提交商品图文修改？" : "确认提交商品简介？",
      label: hasImages ? "确认提交图文" : "确认提交简介",
      operations: [operation],
    };
  }
  if (operation.action === "delist") {
    return { title: "确认从闲鱼下架？", label: "确认下架", operations: [operation] };
  }
  const mode = operation.input.mode;
  const label = mode === "update" ? "更新挂牌" : mode === "relist" ? "重新上架" : "上架";
  return {
    title: mode === "update" ? "确认更新闲鱼挂牌？" : `确认将该商品${label}到闲鱼？`,
    label: `确认${label}`,
    operations: [operation],
  };
}

function awaitingQueue(submission: Submission | undefined, item: XgjInventoryItem) {
  return submission?.status === "queued" && submission.operation.input.expected_revision === item.listing_revision;
}

function ListingPhotos({ images, product, size }: { images: XgjImageRef[]; product: string; size: number }) {
  if (!images.length) return <Typography.Text type="secondary">暂无商品图片</Typography.Text>;
  return <Image.PreviewGroup items={images.map(({ url }) => shopUrl(url))}>
    <div className="xgj-listing-photos">
      {images.slice(0, 4).map((photo, index) =>
        <Image key={photo.id} src={shopUrl(photo.url)} alt={`${product} 商品图 ${index + 1}`} width={size} height={size} loading="lazy" />)}
      {images.length > 4 && <Typography.Text type="secondary">共 {images.length} 张</Typography.Text>}
    </div>
  </Image.PreviewGroup>;
}

function ShopImagePicker({
  pool,
  selectedIds,
  product,
  disabled,
  onChange,
}: {
  pool: XgjImageRef[];
  selectedIds: string[];
  product: string;
  disabled: boolean;
  onChange: (ids: string[]) => void;
}) {
  const byId = new Map(pool.map((img) => [img.id, img]));
  const validIds = selectedIds.filter((id) => byId.has(id));
  const staleIds = selectedIds.filter((id) => !byId.has(id));
  if (pool.length <= 1 && staleIds.length === 0) return null;
  const selectedSet = new Set(validIds);
  const ordered = [
    ...validIds.map((id) => byId.get(id)!),
    ...pool.filter((img) => !selectedSet.has(img.id)),
  ];
  const toggle = (id: string) => {
    if (disabled) return;
    if (selectedSet.has(id)) {
      if (validIds.length <= 1) return;
      onChange(validIds.filter((value) => value !== id));
    } else if (validIds.length < MAX_IMAGES) {
      onChange([...validIds, id]);
    }
  };
  const makeCover = (id: string) => {
    if (disabled) return;
    if (!selectedSet.has(id) && validIds.length >= MAX_IMAGES) return;
    const rest = validIds.filter((value) => value !== id);
    onChange([id, ...rest].slice(0, MAX_IMAGES));
  };
  return (
    <div className="xgj-image-picker" aria-label={`${product} 店铺选图`}>
      <div className="xgj-image-picker-head">
        <Typography.Text type="secondary">本账号选图（{validIds.length} / {Math.min(MAX_IMAGES, pool.length)}，首图可切换）</Typography.Text>
        {staleIds.length > 0 && (
          <>
            <Typography.Text type="warning"> · 含 {staleIds.length} 张失效图片</Typography.Text>
            <Button size="small" type="link" disabled={disabled || validIds.length === 0} onClick={() => onChange(validIds)}>
              移除失效图
            </Button>
          </>
        )}
      </div>
      <div className="xgj-image-picker-grid">
        {ordered.map((photo, index) => {
          const order = validIds.indexOf(photo.id);
          const isSelected = order >= 0;
          const coverBlocked = !isSelected && validIds.length >= MAX_IMAGES;
          return (
            <div key={photo.id} className={`xgj-image-picker-item${isSelected ? " is-selected" : ""}`}>
              <img src={shopUrl(photo.url)} alt={`${product} 选图`} width={44} height={44} loading="lazy" />
              <div className="xgj-image-picker-controls">
                <Checkbox
                  aria-label={isSelected ? `移除图片 ${order + 1}` : `加入 ${product} 图片 ${index + 1}`}
                  checked={isSelected}
                  disabled={disabled || (isSelected && validIds.length <= 1) || (!isSelected && validIds.length >= MAX_IMAGES)}
                  onChange={() => toggle(photo.id)}
                >
                  {order === 0 ? "首图" : isSelected ? `图${order + 1}` : "选用"}
                </Checkbox>
                {order !== 0 && (
                  <Button
                    size="small"
                    type="link"
                    disabled={disabled || coverBlocked}
                    onClick={() => makeCover(photo.id)}
                  >
                    设为首图
                  </Button>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function ShopStatusSummaryTags({
  listings,
  currentShop,
  shops,
  onPickShop,
}: {
  listings: XgjShopListing[];
  currentShop?: string;
  shops: ShopOption[];
  onPickShop?: (shop: string) => void;
}) {
  const others = listings.filter((row) => row.shop !== currentShop);
  if (!others.length) return null;
  const shopName = (login: string, fallback?: string) =>
    shops.find((s) => s.login === login)?.name ?? fallback ?? login;
  return (
    <div className="xgj-other-shops" aria-label="其他店铺状态">
      <Typography.Text type="secondary">他店：</Typography.Text>
      {others.map((row) => {
        const meta = status[row.state];
        const detail = row.price != null ? ` ¥${(row.price / 100).toFixed(2)}` : "";
        const qty = row.quantity != null ? `×${row.quantity}` : "";
        return (
          <Tag
            key={row.shop}
            color={meta.color}
            className={onPickShop ? "xgj-other-shop-tag" : undefined}
            onClick={onPickShop ? () => onPickShop(row.shop) : undefined}
          >
            {`${shopName(row.shop, row.shop_name)} ${meta.label}${detail}${qty}`}
          </Tag>
        );
      })}
    </div>
  );
}

function ListingFields({
  item,
  form,
  row,
  quote,
  categories,
  shops,
  enabled,
  busy,
  selected,
  onSelected,
  onEdit,
  onReset,
  onRebase,
  onConfirm,
  feedback,
  compact,
  shopBadge,
}: {
  item: XgjInventoryItem;
  form: ListingDraft;
  row: ReturnType<typeof listingActions>;
  quote?: ListingQuote;
  categories: CategoryOption[];
  shops: ShopOption[];
  enabled: boolean;
  busy: boolean;
  selected: boolean;
  onSelected: (checked: boolean) => void;
  onEdit: (values: Partial<ListingValues>) => void;
  onReset: () => void;
  onRebase: () => void;
  onConfirm: (operation: ListingOperation) => void;
  feedback?: Submission;
  compact?: boolean;
  shopBadge?: boolean;
}) {
  const { actions, canEditDescription, conflict, invalidControl, invalidDescription, invalidTitle, imagesChanged, isNonPro, length, locked, maxQuantity, product } = row;
  const awaiting = awaitingQueue(feedback, item);
  const fieldsLocked = locked || busy || conflict || awaiting;
  const { quantity, price, categoryId, description } = form;
  const lastPrice = item.last_sale_price_cents ?? (item.price_source === "last_sale" ? item.price : null);
  const publishLabel = form.baseMode === "update" ? "更新挂牌" : form.baseMode === "relist" ? "重新上架" : "上架";
  const currentStatus = status[item.state];
  const descriptionError = invalidControl
    ? "商品简介含有不支持的字符"
    : `商品简介须为 ${descriptionMin}–${descriptionMax} 字符，中文等字符按 2 个计`;
  const canSubmit = enabled && !busy && !awaiting && feedback?.status !== "unknown";
  const pool = item.gallery_images?.length ? item.gallery_images : item.images;
  const currentImageIds = form.imageIds ?? item.image_ids ?? item.images.map((img) => img.id);
  const canEditTitle = canEditDescription && (form.baseMode === "create" || item.category_locked);
  const saveCopyLabel = imagesChanged ? "保存图文" : "保存简介";
  const shopDisplay = shops.find((shop) => shop.login === form.shop)?.name ?? item.shop_name ?? form.shop;

  return (
    <div className={compact ? "xgj-matrix-shop-row" : "xgj-listing-shop-body"} aria-label={compact && form.shop ? `${product} ${shopDisplay}` : undefined}>
      {compact && (
        <div className="xgj-matrix-shop-head">
          <Checkbox
            aria-label={`选择 ${product} ${shopDisplay}`}
            checked={selected}
            disabled={busy || locked}
            onChange={(event) => onSelected(event.target.checked)}
          />
          <Typography.Text strong>{shopDisplay}</Typography.Text>
          {shopBadge && isNonPro && <Tag>普通号限1件</Tag>}
          {shopBadge && !isNonPro && shops.find((s) => s.login === form.shop)?.is_pro === true && <Tag color="blue">鱼小铺</Tag>}
          <Tag color={currentStatus.color}>{currentStatus.label}</Tag>
          {item.item_id && <Typography.Text type="secondary">闲鱼 ID {item.item_id}</Typography.Text>}
        </div>
      )}
      <div className="xgj-listing-fields">
        {!compact && item.stock_known !== undefined && <div className="xgj-stock-info">
          <strong>{item.stock_known ? `可售 ${item.stock} 件（参考）` : "可售库存未知（参考）"}</strong>
          <span>{item.on_hand == null ? "在手数量未知" : `在手 ${item.on_hand} 件`}</span>
          {item.quantity != null && item.state === "published" && <span>上次挂量 {item.quantity} 件</span>}
        </div>}
        <label className="xgj-listing-quantity">
          <span>
            上架数量
            {!compact && item.stock_known === undefined && <Typography.Text type="secondary"> 在手 {item.stock} 件</Typography.Text>}
            {isNonPro && <Typography.Text type="secondary">（普通号限 1 件）</Typography.Text>}
          </span>
          <InputNumber
            aria-label="上架数量"
            min={1}
            max={Math.max(1, maxQuantity)}
            precision={0}
            value={quantity}
            disabled={fieldsLocked}
            onChange={(value) => onEdit({ quantity: value })}
          />
        </label>
        <label className="xgj-listing-price">
          <span>单价（元）</span>
          {item.previous_price_cents != null && <Typography.Text type="secondary"> · 原价 ¥{(item.previous_price_cents / 100).toFixed(2)}</Typography.Text>}
          <InputNumber
            aria-label="单价（元）"
            min={0.01}
            max={MAX_PRICE_CENTS / 100}
            precision={2}
            value={price}
            placeholder="填写单价"
            disabled={fieldsLocked}
            onChange={(value) => onEdit({ price: value })}
          />
        </label>
        {quote && <div className="xgj-listing-category">
          <Typography.Text type="secondary">{quote.status === "ready" ? `未税采购均价 × 60% · 建议 ¥${quote.yuan}` :
            quote.status === "loading" ? "正在查询采购价…" :
              quote.status === "skipped" ? "已跳过采购价查询" : quote.status === "unavailable" ? "采购价暂不可用" : "暂无可用未税采购价"}</Typography.Text>
          {quote.status === "ready" && price !== quote.yuan && <Button disabled={fieldsLocked} type="link" size="small"
            onClick={() => onEdit({ price: quote.yuan })}>采用建议价</Button>}
        </div>}
        {lastPrice != null && <div className="xgj-listing-category">
          <Typography.Text type="secondary">同档上次成交 ¥{(lastPrice / 100).toFixed(2)}</Typography.Text>
          {price !== lastPrice / 100 && <Button disabled={fieldsLocked} type="link" size="small"
            onClick={() => onEdit({ price: lastPrice / 100 })}>采用成交价</Button>}
        </div>}
        <div className="xgj-listing-category">
          <div>闲鱼类目</div>
          {canChooseCategory(item, new Set(categories.map((c) => c.value))) ?
            <Select aria-label="闲鱼类目" showSearch optionFilterProp="label" options={categories} value={categoryId ?? undefined}
              placeholder="选择类目" disabled={fieldsLocked || !categories.length} onChange={(value) => onEdit({ categoryId: value })} /> :
            <Typography.Text strong>{item.category_name || categoryId}</Typography.Text>}
          {item.category_source === "rule" && <Typography.Text type="secondary" className="xgj-category-hint"> · 自动匹配</Typography.Text>}
        </div>
        {canEditTitle && <div className="xgj-listing-description">
          <label htmlFor={`xgj-title-${entryKey(item.sku_id, form.shop)}`}>商品标题</label>
          <Input
            id={`xgj-title-${entryKey(item.sku_id, form.shop)}`}
            aria-label="商品标题"
            value={form.title ?? ""}
            disabled={fieldsLocked}
            status={invalidTitle ? "error" : undefined}
            placeholder="留空沿用默认标题"
            onChange={(event) => onEdit({ title: event.target.value })}
          />
          {invalidTitle && <Typography.Text type="danger">标题须为 1–{titleMax} 字符（中文按 2 计）</Typography.Text>}
        </div>}
        {canEditDescription && <div className="xgj-listing-description">
          <label htmlFor={`xgj-description-${entryKey(item.sku_id, form.shop)}`}>商品简介</label>
          {item.suggested_description && <Button size="small" type="link" disabled={fieldsLocked}
            onClick={() => onEdit({
              description: item.suggested_description!,
              ...(item.suggested_title ? { title: item.suggested_title } : {}),
            })}>
            {item.category_locked ? "套用标准标题和简介" : "套用标准简介"}</Button>}
          <Input.TextArea
            id={`xgj-description-${entryKey(item.sku_id, form.shop)}`}
            aria-label="商品简介"
            autoSize={{ minRows: 2, maxRows: 5 }}
            value={description}
            disabled={fieldsLocked}
            status={invalidDescription ? "error" : undefined}
            aria-invalid={invalidDescription || undefined}
            aria-describedby={`xgj-description-count-${entryKey(item.sku_id, form.shop)}`}
            onChange={(event) => onEdit({ description: event.target.value })}
          />
          <Typography.Text id={`xgj-description-count-${entryKey(item.sku_id, form.shop)}`} type={invalidDescription ? "danger" : "secondary"}>
            {invalidDescription ? descriptionError : row.pnFallback ? `简介不足，上架时使用 ${row.pnFallback}` : `${length} / ${descriptionMax}`}
          </Typography.Text>
        </div>}
        {canEditDescription && pool.length > 1 && (
          <ShopImagePicker
            pool={pool}
            selectedIds={currentImageIds}
            product={product}
            disabled={fieldsLocked}
            onChange={(imageIds) => onEdit({ imageIds })}
          />
        )}
      </div>
      <div className="xgj-listing-actions">
        {!compact && <Tag color={currentStatus.color}>{currentStatus.label}</Tag>}
        {!locked && <div className="xgj-listing-buttons">
          <Button type="primary" disabled={!canSubmit || !actions.publish} onClick={() => actions.publish && onConfirm(actions.publish)}>{publishLabel}</Button>
          {item.state === "published" && <Button danger disabled={!canSubmit || !actions.delist} onClick={() => actions.delist && onConfirm(actions.delist)}>下架</Button>}
          {canEditDescription && item.category_locked && <Button disabled={!canSubmit || !actions.description}
            onClick={() => actions.description && onConfirm(actions.description)}>{saveCopyLabel}</Button>}
        </div>}
        {conflict && !locked && <>
          <Typography.Text role="alert" type="warning">{form.contentRevision !== item.content_revision ? "库存或商品资料已变化，请核对后继续。" : "挂牌已变化。载入最新值后可重新编辑，当前草稿会被替换。"}</Typography.Text>
          <Button disabled={busy} onClick={onReset}>载入最新值</Button>
          <Button disabled={busy} onClick={onRebase}>核对最新值并保留草稿</Button>
        </>}
        {!conflict && !locked && row.reason && !item.legacy_conflict &&
          <Typography.Text type={row.block ? "warning" : "secondary"}>{row.reason}</Typography.Text>}
        {item.error && <Typography.Text type="danger">{item.error}</Typography.Text>}
        {feedback && <Typography.Text role={feedback.status === "queued" ? "status" : "alert"}
          type={feedback.status === "queued" ? "secondary" : "danger"}>{feedback.text}</Typography.Text>}
      </div>
    </div>
  );
}

function ConfirmationDialog({ confirmation, enabled, changed, cancel, submit }: {
  confirmation: ListingConfirmation;
  enabled: boolean;
  changed: boolean;
  cancel: () => void;
  submit: () => void;
}) {
  const bulk = confirmation.skipped !== undefined;
  const count = confirmation.operations.length;
  return (
    <Modal open title={confirmation.title} okText={confirmation.label} cancelText="取消" onCancel={cancel} onOk={submit}
      okButtonProps={{ disabled: !enabled || changed, danger: confirmation.operations[0].action === "delist" }}>
      {changed && <Alert showIcon type="warning" message="库存或挂牌信息已变化，请取消后重新确认" />}
      {bulk && <Typography.Paragraph>
        本次提交 {count} 项{confirmation.skipped ? `，另有 ${confirmation.skipped} 项不符合本次操作条件` : ""}
      </Typography.Paragraph>}
      <ul className="xgj-listing-operation-list">
        {confirmation.operations.map((operation) => <li key={operation.key}>
          <Typography.Paragraph strong>{operation.product}</Typography.Paragraph>
          {operation.input.shop && <Typography.Text>店铺 · {operation.input.shop}</Typography.Text>}
          {operation.detail && <Typography.Paragraph>{operation.detail}</Typography.Paragraph>}
          {operation.preview && <div className="xgj-batch-preview">
            {operation.action === "publish" && operation.input.mode === "relist" &&
              <Typography.Paragraph type="secondary">重新上架原商品，沿用已保存的图文</Typography.Paragraph>}
            <Typography.Paragraph strong>{operation.preview.title}</Typography.Paragraph>
            <Typography.Paragraph className="xgj-listing-description-preview">{operation.preview.description}</Typography.Paragraph>
            <ListingPhotos images={operation.preview.images} product={operation.product} size={38} />
          </div>}
          {!operation.preview && operation.action !== "delist" && operation.input.description !== undefined &&
            <Typography.Paragraph className="xgj-listing-description-preview">{operation.input.description}</Typography.Paragraph>}
        </li>)}
        {confirmation.skipReasons?.map((reason, index) => <li key={index}><Typography.Text type="warning">跳过 · {reason}</Typography.Text></li>)}
      </ul>
      {confirmation.requestId && <Typography.Text type="secondary">收到批次回执后可关闭页面，后台将逐项执行。稍后可在「我的批次」核对结果。</Typography.Text>}
    </Modal>
  );
}

async function enqueue(operation: ListingOperation, signal: AbortSignal) {
  const result = operation.action === "publish"
    ? await publishXgjInventory(operation.skuId, operation.input, signal)
    : operation.action === "delist"
      ? await delistXgjInventory(operation.skuId, operation.input, signal)
      : await updateXgjDescription(operation.skuId, operation.input, signal);
  if (result?.status !== "queued" || !result.job_id) throw new ApiError(0, "未收到有效的任务回执");
}

function StoreListings({ active }: { active: boolean }) {
  const cache = usePageCache();
  const [page, setPage] = useState(1);
  const [shop, setShop] = useState<string>();
  const registry = useShops(active);
  const shops = registry.data?.items.filter((row) => row.enabled && row.valid) ?? [];
  const lostAccess = !!shop && !!registry.data && !shops.some((row) => row.login === shop);
  const noShop = !!registry.data && !shops.length;
  const currentShop = (!lostAccess && shop) || (shops.some((row) => row.default) ? undefined : shops[0]?.login);
  useEffect(() => {
    if (lostAccess) {
      setShop(undefined);
      setPage(1);
    }
  }, [lostAccess]);
  const listings = useQuery({
    queryKey: ["xgj-store-listings", page, currentShop],
    queryFn: ({ signal }) => listXgjStoreListings(page, PAGE_SIZE, signal, currentShop),
    enabled: active && !noShop && !lostAccess,
    refetchOnWindowFocus: false,
    retry: false,
  }, cache);

  const visible = noShop || lostAccess || listings.isError ? undefined : listings.data;
  return (
    <>
      <div className="xgj-listing-toolbar xgj-store-toolbar">
        {(shops.length > 1 || shops.some((row) => !row.default)) && <Select className="xgj-shop-picker" aria-label="查看店铺"
          value={currentShop ?? shops.find((row) => row.default)?.login}
          onChange={(value) => { setShop(value); setPage(1); }}
          options={shops.map((row) => ({ value: row.login, label: row.name === row.login ? row.name : row.name + " · " + row.login }))} />}
        {visible && <Typography.Text strong>{visible.shop} · 在售 {visible.total} 件商品</Typography.Text>}
        <Button disabled={noShop} loading={listings.isFetching} onClick={() => { void listings.refetch(); }}>刷新在售</Button>
      </div>
      {noShop && <Alert type="warning" message="暂无可用店铺，请到店铺账号同步授权" />}
      {!noShop && listings.isError && <Alert type="error" showIcon message={listings.error.message} />}
      {!noShop && listings.isPending && <div className="xgj-listing-empty"><Spin aria-label="正在读取店铺在售商品" /></div>}
      {visible && !visible.items.length && <Empty description="店铺暂无在售商品" />}
      <div className="xgj-store-listings">
        {visible?.items.map((item) => (
          <article key={item.product_id} className="xgj-store-item">
            {item.image_url && <Image src={shopUrl(item.image_url)} width={64} height={64} alt={item.title} loading="lazy" referrerPolicy="no-referrer" />}
            <div className="xgj-store-item-text">
              <Typography.Text strong>{item.title}</Typography.Text>
              <Typography.Text type="secondary">闲鱼商品 ID {item.item_id ?? "暂无"}</Typography.Text>
            </div>
            <div className="xgj-store-item-details">
              <Typography.Text strong>{item.price == null ? "暂无标价" : `¥ ${(item.price / 100).toFixed(2)}`}</Typography.Text>
              <Typography.Text type="secondary">{item.quantity == null ? "库存未知" : `库存 ${item.quantity} 件`}</Typography.Text>
            </div>
          </article>
        ))}
      </div>
      {(visible?.total ?? 0) > PAGE_SIZE && <Pagination
        current={page} pageSize={PAGE_SIZE} total={visible?.total} showSizeChanger={false} onChange={setPage}
      />}
    </>
  );
}

function sameOperation(a: ListingOperation, b: ListingOperation | undefined) {
  return b?.skuId === a.skuId && b.shop === a.shop && b.action === a.action && b.product === a.product &&
    JSON.stringify(b.input) === JSON.stringify(a.input);
}

function batchInputs(operations: ListingOperation[]): XgjBatchOperation[] {
  return operations.map((op) => {
    if (op.action === "description") throw new Error("商品图文只支持逐项提交");
    return op.action === "publish"
      ? { sku_id: op.skuId, action: "publish", payload: op.input }
      : { sku_id: op.skuId, action: "delist", payload: op.input };
  });
}

// 后台接收整批，未收到完整、匹配的回执之前只允许按原编号查回。
function batchSubmissions(pending: PendingBatch, receipt: XgjBatch): Submission[] {
  const rows = new Map(receipt?.items?.map((item) => [entryKey(item.sku_id, item.shop), item]));
  const legacyRows = receipt?.items?.every((item) => !item.shop)
    ? new Map(receipt.items.map((item) => [item.sku_id, item]))
    : null;
  if (receipt?.request_id !== pending.id || receipt.items.length !== pending.operations.length) {
    throw new ApiError(0, "批次回执不完整");
  }
  return pending.operations.map((operation) => {
    const row = rows.get(operation.key) ?? legacyRows?.get(operation.skuId);
    if (!row || operation.action !== row.action) throw new ApiError(0, "批次回执不匹配");
    if (row.status === "rejected" || row.status === "failed" || row.status === "needs_review") {
      return { operation, status: "rejected", text: row.error ?? "该项未完成，请查看批次明细" };
    }
    if (!row.job_id || !["queued", "running", "done"].includes(row.status)) throw new ApiError(0, "未收到有效任务回执");
    return { operation, status: "queued", text: "已受理，进度见「我的批次」" };
  });
}

function InventoryListings({ active, mutation }: { active: boolean; mutation: MutableRefObject<AbortController | null> }) {
  const cache = usePageCache();
  const session = useMemo(() => {
    const existing = inventorySessions.get(cache);
    if (existing) return existing;
    const created: InventorySession = { drafts: {}, feedback: {} };
    inventorySessions.set(cache, created);
    return created;
  }, [cache]);
  const [params, setParams] = useSearchParams();
  const [search, setSearch] = useState(() => ({
    q: (params.get("q") ?? "").trim().slice(0, 256),
    page: 1,
    includeZeroStock: false,
  }));
  const [viewMode, setViewMode] = useState<ViewMode>("single");
  const [activeShop, setActiveShop] = useState<string | undefined>(() => params.get("shop") || undefined);
  const [bulkShops, setBulkShops] = useState<string[]>([]);
  const [expandedSkus, setExpandedSkus] = useState<Set<string>>(() => new Set());
  const [drafts, setDrafts] = useState(session.drafts);
  const [selected, setSelected] = useState<Map<string, XgjInventoryItem>>(() => new Map());
  const [loadingSelection, setLoadingSelection] = useState(false);
  const [batchError, setBatchError] = useState<string>();
  const [receipt, setReceipt] = useState<XgjBatch>();
  const [pending, setPending] = useState(session.pending);
  const [canReplay, setCanReplay] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [categoryNotice, setCategoryNotice] = useState<{ ok: boolean; text: string }>();
  const [confirmation, setConfirmation] = useState<ListingConfirmation>();
  const [feedback, setFeedback] = useState(session.feedback);
  const [batchResult, setBatchResult] = useState<Submission[]>();
  const [progress, setProgress] = useState<{ completed: number; total: number }>();
  const writing = useRef<ListingOperation>();
  const mounted = useRef(false);
  const view = useRef({ active, search, activeShop });
  if (view.current.active !== active || view.current.search !== search || view.current.activeShop !== activeShop) {
    view.current = { active, search, activeShop };
  }
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      const operation = writing.current;
      if (operation) {
        session.feedback = {
          ...session.feedback,
          [operation.key]: {
            operation,
            status: "unknown",
            text: "提交结果未知，请刷新核对后再操作",
          },
        };
      }
      mutation.current?.abort();
    };
  }, [mutation, session]);
  useEffect(() => {
    if (!active) {
      setSelected(new Map());
      setConfirmation(undefined);
    }
  }, [active]);

  const queryKey = [...inventoryKey, search, activeShop ?? ""];
  const listing = useQuery({
    queryKey,
    queryFn: ({ signal }) => listXgjInventory(search.q, search.page, PAGE_SIZE, signal, {
      shop: activeShop,
      includeZeroStock: search.includeZeroStock,
    }),
    enabled: active,
    refetchOnMount: "always",
    refetchInterval: (query) => query.state.data?.items.some((item) =>
      item.state === "queued" || item.state === "running" ||
      item.listings?.some((row) => row.state === "queued" || row.state === "running")) ? 3_000 : 15_000,
  }, cache);
  const categories = useQuery({ queryKey: ["xgj-categories"], queryFn: ({ signal }) => listXgjCategories(signal), staleTime: 60_000, enabled: active }, cache);
  const options = useMemo(() => {
    const items = categories.data?.items ?? [];
    const counts = new Map<string, number>();
    for (const { name } of items) counts.set(name, (counts.get(name) ?? 0) + 1);
    return items.map(({ id, name }) => ({
      value: id, label: counts.get(name) === 1 ? name : `${name}（${id}）`,
    }));
  }, [categories.data]);
  const categoryIds = useMemo(() => new Set(options.map(({ value }) => value)), [options]);
  const shops = listing.data?.shops ?? [];
  const autoStockCapEnabled = listing.data?.auto_stock_cap_enabled === true;

  useEffect(() => {
    const items = listing.data?.items;
    if (!listing.isFetchedAfterMount || listing.isError || !items?.length) return;
    const old = session.drafts;
    let next = old;
    const shopList = listing.data?.shops ?? [];
    for (const item of items) {
      const views: XgjInventoryItem[] = [item];
      for (const shopRow of item.listings ?? []) {
        views.push(projectForShop(item, shopRow.shop, shopRow.shop_name));
      }
      for (const shopView of views) {
        const key = entryKey(shopView.sku_id, shopView.shop);
        const draft = old[key];
        if (!draft) continue;
        const meta = shopList.find((s) => s.login === shopView.shop);
        const settled = settleDraft(shopView, draft, feedback[key], meta);
        if (settled === draft) continue;
        if (next === old) next = { ...old };
        if (settled) next[key] = settled;
        else delete next[key];
      }
    }
    if (next !== old) {
      session.drafts = next;
      setDrafts(next);
    }
  }, [listing.data, listing.isError, listing.isFetchedAfterMount, feedback, session]);

  const serverBatches = listing.data?.warehouse_enabled !== undefined;
  const enabled = active && listing.isFetchedAfterMount && listing.data?.enabled === true && !listing.isError;
  const shopLogins = useMemo(() => shops.map((s) => s.login), [shops]);
  useEffect(() => {
    if (!listing.data?.shops) return;
    const validSet = new Set(shopLogins);
    setBulkShops((prev) => {
      const next = prev.filter((login) => validSet.has(login));
      return next.length === prev.length ? prev : next;
    });
  }, [listing.data?.shops, shopLogins]);

  const { quoteFor, refreshPrices, skipPrices } = useListingPrices(
    active && listing.data?.enabled !== false,
    enabled ? listing.data?.items : undefined,
    selected,
    shopLogins.length ? shopLogins : undefined,
  );

  const rowForShop = (base: XgjInventoryItem, targetShop?: string) => {
    const shopLogin = targetShop ?? base.shop;
    const meta = shopLogin ? shops.find((s) => s.login === shopLogin) : undefined;
    const item = shopLogin ? projectForShop(base, shopLogin, meta?.name) : base;
    const key = entryKey(item.sku_id, shopLogin);
    const quote = quoteFor(item);
    const defaults = listingDefaults(
      item,
      quote?.status === "ready" ? quote.yuan * 100 : quote?.status === "loading" ? null : item.price,
      meta,
    );
    const draft = drafts[key];
    // 改数量、店铺或文案不冻结未到达的建议价。手动改价（包括清空）始终保留。
    const form = draft && !draft.priceEdited && quote
      ? { ...draft, price: defaults.price, baseValues: { ...draft.baseValues, price: defaults.price } }
      : draft ?? defaults;
    return {
      key,
      item,
      base,
      form,
      quote,
      row: listingActions(item, form, categoryIds, listing.data?.shops, autoStockCapEnabled),
    };
  };

  const rawItems = listing.data?.items ?? [];
  const rows = rawItems.map((item) => rowForShop(item, activeShop ?? item.shop));
  const allShopsForItem = (base: XgjInventoryItem): string[] => {
    const result: string[] = [];
    const seen = new Set<string>();
    for (const s of shops) {
      result.push(s.login);
      seen.add(s.login);
    }
    for (const existing of base.listings ?? []) {
      if (!seen.has(existing.shop)) {
        result.push(existing.shop);
        seen.add(existing.shop);
      }
    }
    if (!result.length && base.shop) result.push(base.shop);
    return result;
  };

  const visibleEntries = new Map<string, ReturnType<typeof rowForShop>>();
  for (const base of rawItems) {
    for (const shopLogin of allShopsForItem(base)) {
      const entry = rowForShop(base, shopLogin);
      visibleEntries.set(entry.key, entry);
    }
    if (!base.shop && !shops.length) {
      const entry = rowForShop(base);
      visibleEntries.set(entry.key, entry);
    }
  }

  const selectable = rows.filter(({ row }) => !row.locked);
  const thisPageSelected = selectable.filter(({ item }) => selected.has(item.sku_id));
  const checkedRows = serverBatches
    ? Array.from(selected.values(), (base) => {
      const liveBase = rawItems.find((item) => item.sku_id === base.sku_id) ?? base;
      return rowForShop(liveBase, activeShop ?? liveBase.shop);
    })
    : thisPageSelected;

  const targetBulkShops = bulkShops.length ? bulkShops : (activeShop ? [activeShop] : []);
  const bulkPublish: ListingOperation[] = [];
  const bulkDelist: ListingOperation[] = [];
  const waitingPriceMap = new Map<string, XgjInventoryItem>();
  for (const entry of checkedRows) {
    const opShops = targetBulkShops.length ? targetBulkShops : [entry.item.shop];
    for (const targetShop of opShops) {
      const shopEntry = targetShop === entry.item.shop ? entry : rowForShop(entry.base, targetShop);
      if (shopEntry.quote?.status === "loading" && !shopEntry.form.priceEdited) {
        waitingPriceMap.set(shopEntry.item.sku_id, shopEntry.item);
      }
      const fb = feedback[shopEntry.key];
      if (fb?.status === "unknown" || awaitingQueue(fb, shopEntry.item)) continue;
      if (shopEntry.row.actions.publish?.action === "publish" && shopEntry.row.actions.publish.input.mode !== "update") {
        bulkPublish.push(shopEntry.row.actions.publish);
      }
      if (shopEntry.row.actions.delist) {
        bulkDelist.push(shopEntry.row.actions.delist);
      }
    }
  }
  const waitingPrices = Array.from(waitingPriceMap.values()).map((item) => ({ item }));
  const busy = !!progress || loadingSelection;
  const total = listing.data?.total ?? 0;
  const batchChanged = confirmation && (() => {
    if (confirmation.skipped === undefined) {
      const op = confirmation.operations[0];
      return op.action === "publish" && op.input.content_revision !== undefined &&
        !sameOperation(op, visibleEntries.get(op.key)?.row.actions.publish);
    }
    if (!!confirmation.requestId !== serverBatches) return true;
    const latest = (confirmation.operations[0].action === "publish" ? bulkPublish : bulkDelist).slice(0, MAX_BATCH);
    return latest.length !== confirmation.operations.length ||
      confirmation.operations.some((operation) => !sameOperation(operation, latest.find(({ key }) => key === operation.key)));
  })();

  async function refresh() {
    await cache.cancelQueries({ queryKey: inventoryKey });
    await cache.invalidateQueries({ queryKey: inventoryKey });
  }

  async function syncCategories() {
    if (syncing || busy) return;
    setSyncing(true);
    try {
      const { count } = await syncXgjCategories();
      await Promise.all([refresh(), categories.refetch()]);
      setCategoryNotice({ ok: true, text: `已同步 ${count} 项闲鱼类目，自动匹配结果已刷新。` });
    } catch (error) {
      setCategoryNotice({ ok: false, text: error instanceof Error ? error.message : "类目同步失败" });
    } finally {
      setSyncing(false);
    }
  }

  async function reload() {
    const requestedView = view.current;
    const sameView = () => mounted.current && requestedView.active && view.current === requestedView;
    const previous = session.feedback;
    await cache.cancelQueries({ queryKey, exact: true });
    if (!sameView()) return;
    try {
      const [refreshed] = await Promise.all([listing.refetch({ throwOnError: true }), categories.refetch()]);
      if (sameView() && !mutation.current && refreshed.isSuccess && refreshed.data) {
        refreshPrices();
        const refreshedSkuIds = new Set(refreshed.data.items.map(({ sku_id }) => sku_id));
        const refreshedShopMap = new Map(refreshed.data.items.map((row) => [row.sku_id, row.shop]));
        session.feedback = Object.fromEntries(Object.entries(session.feedback).filter(([, result]) => {
          if (result.status !== "unknown" || result !== previous[result.operation.key]) return true;
          if (!refreshedSkuIds.has(result.operation.skuId)) return true;
          const viewedShop = activeShop ?? refreshedShopMap.get(result.operation.skuId);
          return !!result.operation.shop && !!viewedShop && result.operation.shop !== viewedShop;
        }));
        setFeedback(session.feedback);
      }
    } catch {
      // 失败或取消的回读不解除对未知提交的限制。
    }
  }

  function saveDraft(key: string, draft?: ListingDraft) {
    const next = { ...session.drafts };
    if (draft) next[key] = draft;
    else delete next[key];
    session.drafts = next;
    setDrafts(next);
  }

  function switchActiveShop(nextShop: string | undefined) {
    if (busy || pending || mutation.current) return;
    setActiveShop(nextShop);
    setSelected(new Map());
    setConfirmation(undefined);
    const query = new URLSearchParams(params);
    if (nextShop) query.set("shop", nextShop);
    else query.delete("shop");
    setParams(query, { replace: true });
  }

  function toggleExpandedSku(skuId: string) {
    setExpandedSkus((prev) => {
      const next = new Set(prev);
      if (next.has(skuId)) next.delete(skuId);
      else next.add(skuId);
      return next;
    });
  }

  function changeSearch(next: typeof search) {
    if (mutation.current || (next.q === search.q && next.page === search.page && next.includeZeroStock === search.includeZeroStock)) return;
    if (next.q !== search.q) {
      const query = new URLSearchParams(params);
      if (next.q) query.set("q", next.q);
      else query.delete("q");
      setParams(query, { replace: true });
    }
    if (!serverBatches || next.q !== search.q || next.includeZeroStock !== search.includeZeroStock) setSelected(new Map());
    else setSelected((old) => {
      const snapshots = new Map(old);
      for (const item of rawItems) if (old.has(item.sku_id)) snapshots.set(item.sku_id, item);
      return snapshots;
    });
    setBatchError(undefined);
    setConfirmation(undefined);
    setSearch(next);
  }

  function selectItems(items: XgjInventoryItem[], checked: boolean) {
    const next = new Map(selected);
    for (const item of items) {
      if (checked) next.set(item.sku_id, item);
      else next.delete(item.sku_id);
    }
    if (next.size > MAX_BATCH) {
      setBatchError(`一次最多可选 ${MAX_BATCH} 项，请先分批提交或缩小搜索范围`);
      return;
    }
    setBatchError(undefined);
    setSelected(next);
  }

  async function selectMatches() {
    if (busy || mutation.current || total > MAX_BATCH) return;
    const controller = new AbortController();
    mutation.current = controller;
    setLoadingSelection(true);
    setBatchError(undefined);
    try {
      const matches = new Map<string, XgjInventoryItem>();
      for (let page = 1; page <= Math.ceil(total / 50); page++) {
        const data = await listXgjInventory(search.q, page, 50, controller.signal, {
          shop: activeShop,
          includeZeroStock: search.includeZeroStock,
        });
        if (
          data.total !== total ||
          data.warehouse_enabled !== listing.data?.warehouse_enabled ||
          data.auto_stock_cap_enabled !== listing.data?.auto_stock_cap_enabled
        ) {
          throw new Error("库存列表已变化，请刷新后重选");
        }
        for (const item of data.items) matches.set(item.sku_id, item);
      }
      if (matches.size !== total) throw new Error("库存列表已变化，请刷新后重选");
      for (const item of rawItems) {
        if (!matches.has(item.sku_id)) throw new Error("库存列表已变化，请刷新后重选");
        matches.set(item.sku_id, item);
      }
      if (!controller.signal.aborted) setSelected(matches);
    } catch (error) {
      if (!controller.signal.aborted) setBatchError(error instanceof Error ? error.message : "无法读取全部结果");
    } finally {
      if (!controller.signal.aborted) setLoadingSelection(false);
      mutation.current = null;
    }
  }

  function confirmBatch(operations: ListingOperation[], label: string) {
    if (!enabled || busy || pending || !operations.length) return;
    const capped = operations.slice(0, MAX_BATCH);
    const ids = new Set(capped.map((op) => op.key));
    const totalExpected = checkedRows.length * Math.max(1, targetBulkShops.length);
    const skipReasons = checkedRows.flatMap((entry) =>
      (targetBulkShops.length ? targetBulkShops : [entry.item.shop]).map((targetShop) => {
        const shopEntry = targetShop === entry.item.shop ? entry : rowForShop(entry.base, targetShop);
        if (ids.has(shopEntry.key)) return null;
        const waiting = feedback[shopEntry.key]?.status === "unknown" || awaitingQueue(feedback[shopEntry.key], shopEntry.item);
        const reason = label === "下架"
          ? (waiting ? "上次请求仍需核对" : "当前不能下架")
          : (waiting ? "上次请求仍需核对" : shopEntry.item.publish_mode === "update" ? "已建挂牌，请单独更新" : shopEntry.row.reason);
        return `${shopEntry.row.product}${targetShop ? `（${targetShop}）` : ""} · ${reason}`;
      }).filter((text): text is string => Boolean(text)));
    setConfirmation({
      title: `确认批量${label}？`,
      label: `确认批量${label}`,
      operations: capped,
      skipped: Math.max(0, totalExpected - capped.length),
      ...(serverBatches ? { requestId: crypto.randomUUID(), skipReasons } : {}),
    });
  }

  async function runBatch(batch: PendingBatch, lookup = false) {
    if (mutation.current || (!lookup && !enabled)) return;
    const controller = new AbortController();
    mutation.current = controller;
    session.pending = batch;
    setConfirmation(undefined);
    setBatchResult(undefined);
    setCanReplay(false);
    setBatchError(undefined);
    setProgress({ completed: 0, total: batch.operations.length });
    try {
      const result = lookup
        ? await getXgjBatch(batch.id, controller.signal)
        : await submitXgjBatch(batch.id, batchInputs(batch.operations), controller.signal);
      if (controller.signal.aborted) return;
      const submissions = batchSubmissions(batch, result);
      session.pending = undefined;
      setPending(undefined);
      setReceipt(result);
      cache.setQueryData(["xgj-batch", result.request_id], result);
      const next = { ...session.feedback };
      const skuStatuses = new Map<string, boolean>();
      for (const submission of submissions) {
        next[submission.operation.key] = submission;
        const prev = skuStatuses.get(submission.operation.skuId) ?? true;
        skuStatuses.set(submission.operation.skuId, prev && submission.status === "queued");
      }
      session.feedback = next;
      setFeedback(next);
      setSelected((old) => new Map(Array.from(old).filter(([id]) => skuStatuses.get(id) !== true)));
      await refresh();
    } catch (error) {
      if (controller.signal.aborted) return;
      const code = error instanceof ApiError ? error.status : 0;
      if (lookup || !code || code === 408 || code >= 500) {
        setPending(batch);
        setCanReplay(lookup && code === 404);
        if (lookup) setBatchError(code === 404 ? "暂时未查到回执，可稍后再核对或用原批次号重试" : "回查失败，请稍后再核对");
      } else {
        session.pending = undefined;
        setPending(undefined);
        setBatchError(error instanceof Error ? error.message : "批次提交失败");
      }
    } finally {
      if (!controller.signal.aborted) setProgress(undefined);
      mutation.current = null;
    }
  }

  async function submit(approved: ListingConfirmation) {
    if (!enabled || mutation.current || batchChanged) return;
    if (approved.requestId) {
      await runBatch({ id: approved.requestId, operations: approved.operations });
      return;
    }
    const bulk = approved.skipped !== undefined;
    const approvedView = view.current;
    const controller = new AbortController();
    mutation.current = controller;
    setConfirmation(undefined);
    setProgress({ completed: 0, total: approved.operations.length });
    if (bulk) setBatchResult(undefined);
    const results: Submission[] = [];
    function record(result: Submission) {
      results.push(result);
      session.feedback = { ...session.feedback, [result.operation.key]: result };
      setFeedback(session.feedback);
      setProgress({ completed: results.length, total: approved.operations.length });
    }
    let stopped = false;
    try {
      for (const operation of approved.operations) {
        if (controller.signal.aborted) return;
        const current = cache.getQueryData<Awaited<ReturnType<typeof listXgjInventory>>>(queryKey);
        if (stopped || view.current !== approvedView || !current?.enabled || cache.getQueryState(queryKey)?.status === "error") {
          record({ operation, status: "not_sent", text: "未提交，请刷新核对后再操作" });
          continue;
        }
        if (bulk) {
          const base = current.items.find(({ sku_id }) => sku_id === operation.skuId);
          const currentOperation = base && rowForShop(base, operation.shop).row.actions[operation.action];
          if (!sameOperation(operation, currentOperation)) {
            record({ operation, status: "rejected", text: "库存或挂牌信息已变化，请重新确认" });
            continue;
          }
        }
        writing.current = operation;
        try {
          await enqueue(operation, controller.signal);
          if (controller.signal.aborted) return;
          record({ operation, status: "queued", text: "任务已提交" });
        } catch (error) {
          if (controller.signal.aborted) return;
          const code = error instanceof ApiError ? error.status : 0;
          const unknown = code === 0 || code >= 500;
          record({
            operation,
            status: unknown ? "unknown" : "rejected",
            text: unknown ? "提交结果未知，请刷新核对后再操作" : error instanceof Error ? error.message : "操作未完成",
          });
          stopped = unknown || code === 401 || code === 403;
        } finally {
          writing.current = undefined;
        }
      }
      if (bulk) setBatchResult(results);
      const submitted = results.filter(({ status }) => status === "queued").map(({ operation }) => operation.skuId);
      setSelected((old) => {
        const next = new Map(old);
        submitted.forEach((skuId) => next.delete(skuId));
        return next;
      });
      await refresh();
    } finally {
      if (!controller.signal.aborted) setProgress(undefined);
      mutation.current = null;
    }
  }

  const queuedCount = batchResult?.filter(({ status }) => status === "queued").length ?? 0;

  return (
    <>
      <div className="xgj-listing-toolbar">
        <Input.Search
          key={search.q}
          aria-label="搜索库存"
          placeholder="搜索 PN 或描述"
          allowClear
          defaultValue={search.q}
          maxLength={256}
          disabled={busy}
          onSearch={(value) => changeSearch({ ...search, q: value.trim(), page: 1 })}
        />
        <Checkbox
          checked={search.includeZeroStock}
          disabled={busy}
          onChange={(event) => changeSearch({ ...search, includeZeroStock: event.target.checked, page: 1 })}
        >
          含零库存
        </Checkbox>
        {shops.length > 0 && (
          <Segmented
            aria-label="上架视图模式"
            value={viewMode}
            disabled={busy}
            options={[
              { label: "单店视图", value: "single" },
              { label: "多店矩阵", value: "matrix" },
            ]}
            onChange={(value) => setViewMode(value as ViewMode)}
          />
        )}
        {viewMode === "single" && (shops.length > 1 || (!!activeShop && !shops.some((s) => s.login === activeShop))) && (
          <Select
            className="xgj-shop-picker"
            aria-label="当前操作店铺"
            value={activeShop ?? rawItems[0]?.shop ?? shops[0]?.login}
            disabled={busy || !!pending}
            onChange={(shop) => switchActiveShop(shop)}
            options={shops.map(({ login, name, is_pro }) => ({
              value: login,
              label: `${name === login ? name : `${name} · ${login}`}${is_pro === false ? "（普通号限1件）" : is_pro === true ? "（鱼小铺）" : ""}`,
            }))}
          />
        )}
        <Button disabled={busy} onClick={() => { void reload(); }}>刷新</Button>
        {listing.data?.shops && <Button loading={syncing} disabled={busy} onClick={() => void syncCategories()}>同步闲鱼类目</Button>}
      </div>
      {listing.data?.enabled === false && <Alert type="warning" showIcon message="闲管家上架服务尚未启用" />}
      {pending && <Alert type="warning" showIcon message={`批次 ${pending.id} 的受理结果未知`}
        description={<div className="xgj-batch-head">
          <span>请核对这 {pending.operations.length} 项的回执，再继续批量操作。</span>
          <Button disabled={busy} onClick={() => { void runBatch(pending, true); }}>核对批次</Button>
          {canReplay && <Button disabled={busy || !enabled} onClick={() => { void runBatch(pending); }}>按原编号重试</Button>}
        </div>} />}
      {batchError && <Alert type="error" showIcon message={batchError} closable onClose={() => setBatchError(undefined)} />}
      {(serverBatches || receipt) && <XgjBatchHistory key={receipt?.request_id ?? "recent"} receipt={receipt}
        active={active} cache={cache} busy={busy} locate={(pn) => {
          if (search.q === pn && search.page === 1) void reload();
          else changeSearch({ ...search, q: pn, page: 1 });
        }} />}
      {categoryNotice && <Alert type={categoryNotice.ok ? "success" : "error"} closable onClose={() => setCategoryNotice(undefined)} message={categoryNotice.text} />}
      {categories.isError && <Alert type="error" showIcon message="闲鱼类目加载失败，请刷新重试" />}
      {categories.isSuccess && !options.length && <Alert type="warning" showIcon message="暂无可选闲鱼类目" />}
      {listing.isError && <Alert type="error" showIcon message={listing.error.message} />}
      {listing.isPending && <div className="xgj-listing-empty"><Spin aria-label="正在加载库存" /></div>}
      {listing.isSuccess && !rows.length && <Empty description="没有符合条件的库存" />}
      {rows.length > 0 && <div className="xgj-bulk-toolbar">
        <Checkbox
          checked={selectable.length > 0 && thisPageSelected.length === selectable.length}
          indeterminate={thisPageSelected.length > 0 && thisPageSelected.length < selectable.length}
          disabled={busy || !selectable.length}
          onChange={(event) => selectItems((event.target.checked ? selectable : rows).map(({ item }) => item), event.target.checked)}
        >
          全选本页
        </Checkbox>
        {serverBatches && total > PAGE_SIZE && (total <= MAX_BATCH
          ? <Button type="link" size="small" loading={loadingSelection} disabled={busy} onClick={() => { void selectMatches(); }}>
            选择全部 {total} 项
          </Button>
          : <Typography.Text type="secondary">可跨页选择，最多 {MAX_BATCH} 项</Typography.Text>)}
        <Typography.Text type="secondary">{serverBatches ? `共选 ${checkedRows.length} 项` : `本页已选 ${checkedRows.length} 项`}</Typography.Text>
        {shops.length > 1 && checkedRows.length > 0 && (
          <Select<string[]>
            mode="multiple"
            className="xgj-shop-picker"
            aria-label="批量目标店铺"
            placeholder="默认当前店铺（可多选）"
            value={bulkShops}
            disabled={busy || !!pending}
            onChange={(values) => setBulkShops(values)}
            options={shops.map(({ name, login }) => ({ value: login, label: name === login ? name : `${name} · ${login}` }))}
          />
        )}
        {serverBatches && checkedRows.length > 0 && <Button type="link" size="small" disabled={busy} onClick={() => setSelected(new Map())}>清空选择</Button>}
        <div className="xgj-bulk-actions">
          {waitingPrices.length > 0 && <Button size="small" type="link" disabled={busy}
            onClick={() => skipPrices(waitingPrices.map(({ item }) => item))}>
            跳过 {waitingPrices.length} 项查询，沿用成交价或手填
          </Button>}
          <Button type="primary" disabled={busy || !enabled || !!pending || !!waitingPrices.length || !bulkPublish.length}
            onClick={() => confirmBatch(bulkPublish, "上架")}>批量上架</Button>
          <Button danger disabled={busy || !enabled || !!pending || !bulkDelist.length}
            onClick={() => confirmBatch(bulkDelist, "下架")}>批量下架</Button>
        </div>
      </div>}
      {progress && progress.total > 1 && <Typography.Paragraph role="status">
        {session.pending ? `正在核对 ${progress.total} 项批次回执` : `正在提交 ${progress.completed} / ${progress.total} 项`}
      </Typography.Paragraph>}
      {batchResult && <Alert showIcon type={batchResult.length === queuedCount ? "success" : "warning"}
        message={`已提交 ${queuedCount} 项，共 ${batchResult.length} 项`} closable onClose={() => setBatchResult(undefined)}
        description={<ul className="xgj-listing-operation-list">
          {batchResult.map(({ operation, text }) => <li key={operation.key}>{`${operation.product}${operation.shop ? `（${operation.shop}）` : ""} · ${text}`}</li>)}
        </ul>} />}
      <div className="xgj-listing-results">
        {rows.map((primary) => {
          const { base, item, form, quote, row, key } = primary;
          const shopList = allShopsForItem(base);
          const skuExpanded = viewMode === "matrix" || expandedSkus.has(base.sku_id);
          const listedCount = base.listings?.length ?? (base.listing_id ? 1 : 0);
          return (
            <article key={base.sku_id} className={`xgj-listing${skuExpanded ? " is-matrix" : ""}`} aria-label={row.product}>
              <div className="xgj-listing-product">
                <div className="xgj-listing-identity">
                  <Checkbox
                    aria-label={`选择 ${row.product}`}
                    checked={(serverBatches || !row.locked) && selected.has(base.sku_id)}
                    disabled={busy || row.locked}
                    onChange={(event) => selectItems([base], event.target.checked)}
                  />
                  <Link
                    className="xgj-listing-pn"
                    to={`/pn/${encodeURIComponent(base.pn_id)}?grade=${base.quality}`}
                    aria-disabled={busy || undefined}
                    onClick={(event) => { if (mutation.current) event.preventDefault(); }}
                  >
                    {base.pn}
                  </Link>
                  <Tag color={base.stock_known === undefined ? undefined : base.quality === "good" ? "success" : "warning"}>
                    {base.quality === "good" ? "好件" : "坏件"}
                  </Tag>
                  {viewMode === "single" && shopList.length > 1 && (
                    <Button
                      size="small"
                      type="link"
                      className="xgj-expand-shops"
                      aria-expanded={skuExpanded}
                      onClick={() => toggleExpandedSku(base.sku_id)}
                    >
                      {skuExpanded ? "收起多店" : `展开多店（已挂 ${listedCount}/${shopList.length}）`}
                    </Button>
                  )}
                </div>
                {!skuExpanded && form.shop && (
                  <div className="xgj-account-select">
                    <Typography.Text type="secondary">
                      店铺 · {shops.find((s) => s.login === form.shop)?.name ?? item.shop_name ?? form.shop}
                    </Typography.Text>
                    {row.isNonPro && <Tag>普通号限1件</Tag>}
                  </div>
                )}
                {base.listings && base.listings.length > 0 && !skuExpanded && (
                  <ShopStatusSummaryTags
                    listings={base.listings}
                    currentShop={form.shop}
                    shops={shops}
                    onPickShop={shops.length > 1 ? switchActiveShop : undefined}
                  />
                )}
                {!skuExpanded && form.title && <Typography.Paragraph strong>{form.title}</Typography.Paragraph>}
                {base.description && (base.stock_known === undefined || base.description !== item.listing_description) && (
                  <Typography.Paragraph className="xgj-listing-summary" type="secondary">{base.description}</Typography.Paragraph>
                )}
                <ListingPhotos images={skuExpanded ? (base.gallery_images ?? base.images) : row.selectedImages} product={base.pn} size={48} />
                {skuExpanded && (
                  <div className="xgj-stock-info">
                    <strong>{base.stock_known ? `可售 ${base.stock} 件（参考）` : base.stock_known === false ? "可售库存未知（参考）" : `在手 ${base.stock} 件（参考）`}</strong>
                    {base.on_hand != null && <span>在手 {base.on_hand} 件</span>}
                  </div>
                )}
                {base.stock_known !== undefined && <Link className="xgj-warehouse-link" to={`/warehouse?q=${encodeURIComponent(base.pn)}`}
                  aria-disabled={busy || undefined} onClick={(event) => { if (mutation.current) event.preventDefault(); }}>维护库存、图文和默认价</Link>}
              </div>

              {skuExpanded ? (
                <div className="xgj-matrix-rows">
                  {shopList.map((shopLogin) => {
                    const entry = rowForShop(base, shopLogin);
                    return (
                      <ListingFields
                        key={entry.key}
                        compact
                        shopBadge
                        item={entry.item}
                        form={entry.form}
                        row={entry.row}
                        quote={entry.quote}
                        categories={options}
                        shops={shops}
                        enabled={enabled}
                        busy={busy || !!pending?.operations.some((op) => op.key === entry.key)}
                        selected={selected.has(base.sku_id)}
                        feedback={feedback[entry.key]}
                        onSelected={(checked) => selectItems([base], checked)}
                        onEdit={(values) => saveDraft(entry.key, {
                          ...(session.drafts[entry.key] ?? entry.form),
                          ...values,
                          ...("price" in values ? { priceEdited: true } : {}),
                        })}
                        onReset={() => saveDraft(entry.key)}
                        onRebase={() => saveDraft(entry.key, rebaseDraft(entry.item, entry.form, "all", shops.find((s) => s.login === shopLogin)))}
                        onConfirm={(operation) => setConfirmation(singleConfirmation(operation))}
                      />
                    );
                  })}
                </div>
              ) : (
                <ListingFields
                  item={item}
                  form={form}
                  row={row}
                  quote={quote}
                  categories={options}
                  shops={shops}
                  enabled={enabled}
                  busy={busy || !!pending?.operations.some((op) => op.key === key)}
                  selected={(serverBatches || !row.locked) && selected.has(base.sku_id)}
                  feedback={feedback[key]}
                  onSelected={(checked) => selectItems([base], checked)}
                  onEdit={(values) => saveDraft(key, {
                    ...(session.drafts[key] ?? form),
                    ...values,
                    ...("price" in values ? { priceEdited: true } : {}),
                  })}
                  onReset={() => saveDraft(key)}
                  onRebase={() => saveDraft(key, rebaseDraft(item, form, "all", shops.find((s) => s.login === form.shop)))}
                  onConfirm={(operation) => setConfirmation(singleConfirmation(operation))}
                />
              )}
            </article>
          );
        })}
      </div>
      {total > PAGE_SIZE && <Pagination current={search.page} pageSize={PAGE_SIZE} total={total} disabled={busy}
        showSizeChanger={false} onChange={(page) => changeSearch({ ...search, page })} />}
      {confirmation && active && <ConfirmationDialog confirmation={confirmation} enabled={enabled && !busy} changed={!!batchChanged}
        cancel={() => setConfirmation(undefined)} submit={() => { void submit(confirmation); }} />}
    </>
  );
}

export default function XgjInventoryPage({ isAdmin = true }: { isAdmin?: boolean }) {
  const [params, setParams] = useSearchParams();
  const mutation = useRef<AbortController | null>(null);
  const tabName = params.get("tab");
  const allowedTabs = isAdmin ? ["store", "shops", "orders"] : ["store"];
  const active = tabName && allowedTabs.includes(tabName) ? tabName : "inventory";
  return (
    <Card title="库存上架" className="xgj-inventory">
      <Tabs tabBarGutter={14} activeKey={active} onChange={(tab) => {
        if (mutation.current) return;
        const next = new URLSearchParams(params);
        if (tab !== "inventory") next.set("tab", tab);
        else next.delete("tab");
        setParams(next);
      }} items={[
        { key: "inventory", label: "商城库存", children: <InventoryListings active={active === "inventory"} mutation={mutation} /> },
        { key: "store", label: "店铺在售", children: <StoreListings active={active === "store"} /> },
        ...(isAdmin ? [
          { key: "orders", label: "已售订单", children: active === "orders" ? <OrderRecords sales /> : null },
          { key: "shops", label: "店铺账号", children: <ShopAccounts active={active === "shops"} /> },
        ] : []),
      ]} />
    </Card>
  );
}
