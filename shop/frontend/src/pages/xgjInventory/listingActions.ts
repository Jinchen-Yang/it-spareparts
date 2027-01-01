import { shopName } from "./shopName";
import type { ShopOption, XgjImageRef, XgjInventoryItem } from "../../api/xgj-listings";
import {
  canChooseCategory, descriptionLength, entryKey, normalizedDescription, pnDescription, sameIds, weightedLength,
} from "./drafts";
import {
  descriptionMin, descriptionMax, titleMax, MAX_QUANTITY, MAX_PRICE_CENTS, status,
  type ListingConfirmation, type ListingDraft, type ListingOperation, type Submission,
} from "./model";

function resolveSelectedImages(item: XgjInventoryItem, imageIds?: string[]): XgjImageRef[] {
  const pool = item.gallery_images?.length ? item.gallery_images : item.images;
  if (!imageIds) return item.images;
  const byId = new Map(pool.map((img) => [img.id, img]));
  return imageIds.map((id) => byId.get(id)).filter((img): img is XgjImageRef => Boolean(img));
}

export function shopAvailable(shop: string | undefined, shops: ShopOption[] | undefined) {
  return shops === undefined || shops.some(option => option.login === shop);
}

function validateDraft(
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
  const textChanged = titleChanged || description !== normalizedDescription(form.baseValues.description);
  const contentChanged = textChanged || imagesChanged;
  const length = pnFallback ? descriptionLength(pnFallback) : enteredLength;
  const validDescription = length >= descriptionMin && length <= descriptionMax && !invalidControl;
  const canEditDescription = !item.legacy_conflict && (mode === "create" || item.category_locked);
  const shopUnavailable = !shopAvailable(form.shop, shops);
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
  const hasImages = (item.category_locked && !imagesChanged) || selectedImages.length > 0;

  function publishReason() {
    if (block) return block;
    if (item.legacy_conflict) return "请核对历史挂牌";
    if (locked) return status[item.state].label;
    if (conflict) return "库存或商品资料已变化";
    if (isNonPro && quantity != null && quantity > 1) return "普通号单件商品只能挂 1 件";
    if (!validQuantity) return "请核对上架数量";
    if (!hasImages) return "请补充商品图片";
    if (!validPrice) return "请填写单价";
    if (!validCategory) return categoryIds.size ? "请选择闲鱼类目" : "请先同步闲鱼类目";
    if (invalidTitle) return `标题须为 1–${titleMax} 字符`;
    if (needsDescription && !validDescription) return "请核对商品简介";
    return null;
  }

  return {
    fields: {
      conflict, locked, isNonPro, maxQuantity, reason: publishReason(), block,
      invalidTitle, length, invalidControl, imagesChanged, selectedImages, canEditDescription, pnFallback,
      invalidDescription: (textChanged || needsDescription) && !validDescription,
    },
    offer: { listingConflict, cents, priceOnly, shopUnavailable },
    copy: { titleTrimmed, titleChanged, textChanged, validDescription, description, contentChanged },
  };
}

export function listingActions(
  item: XgjInventoryItem,
  form: ListingDraft,
  categoryIds: Set<string>,
  shops: ShopOption[] | undefined,
  autoStockCapEnabled: boolean,
) {
  const { baseMode: mode, quantity, categoryId } = form;
  const { fields, offer, copy } = validateDraft(item, form, categoryIds, shops, autoStockCapEnabled);
  const { locked, conflict, imagesChanged, selectedImages, invalidTitle } = fields;
  const { cents, priceOnly, listingConflict, shopUnavailable } = offer;
  const { titleTrimmed, titleChanged, description } = copy;
  const shop = form.shop ? { shop: form.shop } : {};
  const product = `${item.pn} ${item.quality === "good" ? "好件" : "坏件"}`;
  const key = entryKey(item.sku_id, form.shop);
  const shopLabel = form.shop ? shopName(shops, form.shop, item) : undefined;
  const operationBase = { skuId: item.sku_id, shop: form.shop, shopLabel, key, product };
  const writable = !locked && !conflict && !shopUnavailable;
  const actions: { publish?: ListingOperation; delist?: ListingOperation; description?: ListingOperation } = {};
  if (!fields.reason && quantity != null && categoryId) {
    const publishedTitle = mode === "create" && titleChanged && !invalidTitle ? titleTrimmed : undefined;
    const publishedDescription = mode === "create" && copy.textChanged ? description : undefined;
    const publishedImageIds =
      mode === "create" &&
      (imagesChanged || Boolean(item.explicit_images_on_create)) &&
      selectedImages.length > 0
        ? selectedImages.map((img) => img.id)
        : undefined;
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
  if (!locked && !shopUnavailable && !listingConflict && item.state === "published" && item.listing_revision) {
    actions.delist = { ...operationBase, action: "delist", input: { ...shop, expected_revision: item.listing_revision } };
  }
  if (
    writable &&
    fields.canEditDescription &&
    item.category_locked &&
    item.listing_revision &&
    copy.contentChanged &&
    copy.validDescription &&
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
  return { ...fields, product, shopLabel, actions };
}

export function singleConfirmation(operation: ListingOperation): ListingConfirmation {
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

export function awaitingQueue(submission: Submission | undefined, item: XgjInventoryItem) {
  return submission?.status === "queued" && submission.operation.input.expected_revision === item.listing_revision;
}

export function sameOperation(a: ListingOperation, b: ListingOperation | undefined) {
  return b?.skuId === a.skuId && b.shop === a.shop && b.action === a.action && b.product === a.product &&
    JSON.stringify(b.input) === JSON.stringify(a.input);
}
