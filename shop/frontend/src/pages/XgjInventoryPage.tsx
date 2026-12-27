import { useEffect, useMemo, useRef, useState, type MutableRefObject } from "react";
import { useQuery, type QueryClient } from "@tanstack/react-query";
import { Alert, Button, Card, Checkbox, Empty, Image, Input, InputNumber, Modal, Pagination, Select, Spin, Tabs, Tag, Typography } from "antd";
import { Link, useSearchParams } from "react-router-dom";
import {
  delistXgjInventory, getXgjBatch, listXgjCategories, listXgjInventory, listXgjStoreListings,
  publishXgjInventory, syncXgjCategories, submitXgjBatch, updateXgjDescription, type XgjBatch, type XgjBatchOperation,
  type ShopOption, type XgjDelistInput, type XgjDescriptionInput, type XgjInventoryItem, type XgjListingInput,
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

type ListingValues = {
  shop?: string;
  title?: string;
  quantity: number | null;
  price: number | null;
  categoryId: string | null;
  description: string;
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
  product: string;
  detail?: string;
  preview?: { title?: string; description: string; images: XgjInventoryItem["images"] };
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

const descriptionMin = 5;
const descriptionMax = 5000;

function normalizedDescription(value: string) {
  return value.replace(/\r\n?/g, "\n").trim();
}

function descriptionLength(value: string) {
  return Array.from(normalizedDescription(value)).reduce((total, char) => total + (char.charCodeAt(0) < 128 ? 1 : 2), 0);
}

function pnDescription(pn: string) {
  const number = pn.trim();
  return descriptionLength(number) < descriptionMin ? `PN：${number}` : number;
}

function canChooseCategory(item: XgjInventoryItem) {
  return !item.category_locked && (!item.category_source || item.category_source === "missing");
}

function listingDefaults(item: XgjInventoryItem, priceCents = item.price): ListingDraft {
  const description = item.listing_description ?? item.description ?? "";
  const initial = item.stock_known === false ? null : Math.min(item.stock_known ? MAX_QUANTITY : 1, item.stock);
  // 售罄下架的历史挂量为 0，补货重上时按新可售量预填，仍须确认。
  const restocked = item.stock_known === true && item.publish_mode === "relist" && item.quantity === 0;
  const baseValues = {
    shop: item.shop,
    title: item.title,
    quantity: restocked ? initial : item.quantity ?? initial,
    price: priceCents == null ? null : priceCents / 100,
    categoryId: item.category_id,
    description,
  };
  return { ...baseValues, baseValues, baseRevision: item.listing_revision, contentRevision: item.content_revision,
    baseMode: item.publish_mode, baseQuantity: item.quantity };
}

function rebaseDraft(item: XgjInventoryItem, draft: ListingDraft, keep: "all" | "publish" | "description") {
  const defaults = listingDefaults(item);
  const keepPriceAndQuantity = keep !== "description";
  return {
    ...defaults,
    shop: keepPriceAndQuantity && !item.shop_locked && draft.shop !== draft.baseValues.shop ? draft.shop : defaults.shop,
    title: keep !== "publish" && item.category_locked && draft.title !== draft.baseValues.title ? draft.title : defaults.title,
    quantity: keepPriceAndQuantity && draft.quantity !== draft.baseValues.quantity ? draft.quantity : defaults.quantity,
    priceEdited: keepPriceAndQuantity && draft.priceEdited,
    price: keepPriceAndQuantity && draft.priceEdited ? draft.price : defaults.price,
    categoryId: keepPriceAndQuantity && canChooseCategory(item) && draft.categoryId !== draft.baseValues.categoryId ? draft.categoryId : defaults.categoryId,
    description: keep !== "publish" && draft.description !== draft.baseValues.description ? draft.description : defaults.description,
  };
}

function keepEdited(draft: ListingDraft) {
  const { baseValues } = draft;
  if (draft.priceEdited || draft.title !== baseValues.title || draft.shop !== baseValues.shop || draft.quantity !== baseValues.quantity || draft.price !== baseValues.price || draft.categoryId !== baseValues.categoryId ||
      draft.description !== baseValues.description) return draft;
}

function settleDraft(item: XgjInventoryItem, draft: ListingDraft, submission: Submission | undefined) {
  if (submission?.status !== "queued" || item.listing_revision === draft.baseRevision ||
      item.error || item.state !== "published" && item.state !== "offline" && item.state !== "unlisted") return draft;
  const operation = submission.operation;
  if (operation.input.expected_revision !== draft.baseRevision) return draft;
  if (operation.input.shop && operation.input.shop !== item.shop) return draft;
  if (operation.action === "description" && item.listing_description === operation.input.description &&
      (!operation.input.title || item.title === operation.input.title)) {
    return keepEdited(rebaseDraft(item, draft, "publish"));
  }
  if (operation.action === "publish" && item.state === "published" && item.price === operation.input.price &&
      item.category_id === operation.input.category_id &&
      (item.quantity === operation.input.quantity || operation.input.mode === "update" && operation.input.quantity === draft.baseQuantity) &&
      (operation.input.description === undefined || item.listing_description === operation.input.description)) {
    return operation.input.mode === "create" ? undefined : keepEdited(rebaseDraft(item, draft, "description"));
  }
  return draft;
}

function listingActions(item: XgjInventoryItem, form: ListingDraft, categoryIds: Set<string>, shops?: ShopOption[]) {
  const listingConflict = form.baseRevision !== item.listing_revision || form.baseMode !== item.publish_mode;
  const conflict = listingConflict || form.contentRevision !== item.content_revision ||
    (item.shop_locked && form.shop !== item.shop) || (!!item.category_source && form.baseValues.categoryId !== item.category_id);
  const locked = ["queued", "running", "legacy", "needs_review"].includes(item.state);
  const { baseMode: mode, quantity, price, categoryId } = form;
  const cents = price == null ? 0 : Math.round(price * 100);
  const maxQuantity = Math.min(item.stock, MAX_QUANTITY);
  const baseCents = form.baseValues.price == null ? null : Math.round(form.baseValues.price * 100);
  const priceOnly = mode === "update" && quantity === form.baseQuantity && cents !== baseCents;
  const validQuantity = quantity != null && Number.isSafeInteger(quantity) && quantity >= 1 &&
    (quantity <= maxQuantity || priceOnly && item.stock_known === undefined);
  const validPrice = Number.isSafeInteger(cents) && cents >= 1 && cents <= MAX_PRICE_CENTS;
  const validCategory = !!categoryId && (canChooseCategory(item) ? categoryIds.has(categoryId) : categoryId === item.category_id);
  const entered = normalizedDescription(form.description);
  const invalidControl = /[\p{Cc}\p{Cf}\p{Surrogate}]/u.test(entered.replace(/[\n\t]/g, ""));
  const enteredLength = descriptionLength(entered);
  const pnFallback = mode === "create" && !invalidControl && enteredLength < descriptionMin ? pnDescription(item.pn) : undefined;
  const description = pnFallback ?? entered;
  const titleChanged = form.title !== form.baseValues.title;
  const shop = form.shop ? { shop: form.shop } : {};
  const textChanged = titleChanged || description !== normalizedDescription(form.baseValues.description);
  const length = pnFallback ? descriptionLength(pnFallback) : enteredLength;
  const validDescription = length >= descriptionMin && length <= descriptionMax && !invalidControl;
  const publishedDescription = mode === "create" && textChanged ? description : undefined;
  const canEditDescription = !item.legacy_conflict && (mode === "create" || item.category_locked);
  const product = `${item.pn} ${item.quality === "good" ? "好件" : "坏件"}`;
  const operationBase = { skuId: item.sku_id, product };
  const writable = !locked && !conflict;
  const shopUnavailable = shops !== undefined && !shops.some(option => option.login === form.shop);
  const shopWarning = shopUnavailable && (shops?.length && !item.shop_locked
    ? "所选店铺已不可用，请重新选择上架店铺" : "所属店铺不可用，请同步授权和 ERP 权益");
  const block = item.publish_blocked || shopWarning || (item.stock_known === false ? "可售库存未知，请核对仓库" :
    item.stock_known === true && !item.content_revision ? "缺少商品版本，请刷新核对" : null);
  const needsDescription = mode === "create" && (textChanged || item.stock_known !== undefined);
  const reason = block || (item.legacy_conflict ? "请核对历史挂牌" : locked ? status[item.state].label :
    conflict ? "库存或商品资料已变化" : !validQuantity ? "请核对上架数量" :
    !item.category_locked && !item.images.length ? "请补充商品图片" : !validPrice ? "请填写单价" :
    !validCategory ? (categoryIds.size ? "请选择闲鱼类目" : "请先同步闲鱼类目") :
    needsDescription && !validDescription ? "请核对商品简介" : null);
  const actions: { publish?: ListingOperation; delist?: ListingOperation; description?: ListingOperation } = {};
  if (!reason && quantity != null && categoryId) {
    const money = `¥ ${(cents / 100).toFixed(2)} / 件`;
    actions.publish = {
      ...operationBase,
      action: "publish",
      detail: priceOnly ? `新单价 ${money}` : `${quantity} 件 · ${money}`,
      preview: (item.title || item.stock_known !== undefined) && mode !== "update" ? {
        title: item.title, description: mode === "create" ? description : item.listing_description, images: item.images,
      } : undefined,
      input: {
        ...shop, quantity, price: cents, category_id: categoryId, mode, expected_revision: form.baseRevision,
        ...(form.contentRevision === undefined ? {} : { content_revision: form.contentRevision }),
        ...(publishedDescription === undefined ? {} : { description: publishedDescription }),
      },
    };
  }
  if (!locked && !listingConflict && item.state === "published" && item.listing_revision) {
    actions.delist = { ...operationBase, action: "delist", input: { ...shop, expected_revision: item.listing_revision } };
  }
  if (writable && canEditDescription && item.category_locked && item.listing_revision && textChanged && validDescription) {
    actions.description = {
      ...operationBase, action: "description",
      preview: form.title ? { title: form.title, description, images: item.images } : undefined,
      input: { ...shop, ...(titleChanged ? { title: form.title } : {}), description, expected_revision: form.baseRevision ?? item.listing_revision },
    };
  }
  return { actions, canEditDescription, conflict, invalidControl, length, locked, maxQuantity, product, reason, block,
    pnFallback, shopUnavailable,
    invalidDescription: (textChanged || needsDescription) && !validDescription };
}

function singleConfirmation(operation: ListingOperation): ListingConfirmation {
  if (operation.action === "description") {
    return { title: "确认提交商品简介？", label: "确认提交简介", operations: [operation] };
  }
  if (operation.action === "delist") {
    return { title: "确认从闲鱼下架？", label: "确认下架", operations: [operation] };
  }
  const mode = operation.input.mode;
  const label = mode === "update" ? "更新挂牌" : mode === "relist" ? "重新上架" : "上架";
  return {
    title: mode === "update" ? "确认更新闲鱼挂牌？" : `确认将该商品${label}到闲鱼？`,
    label: `确认${label}`, operations: [operation],
  };
}

function awaitingQueue(submission: Submission | undefined, item: XgjInventoryItem) {
  return submission?.status === "queued" && submission.operation.input.expected_revision === item.listing_revision;
}

function ListingPhotos({ images, product, size }: { images: XgjInventoryItem["images"]; product: string; size: number }) {
  if (!images.length) return <Typography.Text type="secondary">暂无商品图片</Typography.Text>;
  return <Image.PreviewGroup items={images.map(({ url }) => shopUrl(url))}>
    <div className="xgj-listing-photos">
      {images.slice(0, 4).map((photo, index) =>
        <Image key={photo.id} src={shopUrl(photo.url)} alt={`${product} 商品图 ${index + 1}`} width={size} height={size} loading="lazy" />)}
      {images.length > 4 && <Typography.Text type="secondary">共 {images.length} 张</Typography.Text>}
    </div>
  </Image.PreviewGroup>;
}

function ListingRow({ item, form, row, quote, shops, categories, enabled, busy, isSubmitting, selected, onSelected, onEdit, onReset, onRebase, onConfirm, feedback }: {
  item: XgjInventoryItem;
  form: ListingDraft;
  row: ReturnType<typeof listingActions>;
  quote?: ListingQuote;
  categories: CategoryOption[];
  shops: ShopOption[];
  enabled: boolean;
  busy: boolean;
  isSubmitting: () => boolean;
  selected: boolean;
  onSelected: (checked: boolean) => void;
  onEdit: (values: Partial<ListingValues>) => void;
  onReset: () => void;
  onRebase: () => void;
  onConfirm: (operation: ListingOperation) => void;
  feedback?: Submission;
}) {
  const { actions, canEditDescription, conflict, invalidControl, invalidDescription, length, locked, maxQuantity, product } = row;
  const awaiting = awaitingQueue(feedback, item);
  const fieldsLocked = locked || busy || conflict || awaiting;
  const { quantity, price, categoryId, description } = form;
  const lastPrice = item.last_sale_price_cents ?? (item.price_source === "last_sale" ? item.price : null);
  const publishLabel = form.baseMode === "update" ? "更新挂牌" : form.baseMode === "relist" ? "重新上架" : "上架";
  const currentStatus = status[item.state];
  const descriptionError = invalidControl ? "商品简介含有不支持的字符" :
    `商品简介须为 ${descriptionMin}–${descriptionMax} 字符，中文等字符按 2 个计`;
  const canSubmit = enabled && !busy && !awaiting && feedback?.status !== "unknown";
  return (
    <article className="xgj-listing" aria-label={product}>
      <div className="xgj-listing-product">
        <div className="xgj-listing-identity">
          <Checkbox aria-label={`选择 ${product}`} checked={selected} disabled={busy || locked} onChange={(event) => onSelected(event.target.checked)} />
          <Link className="xgj-listing-pn" to={`/pn/${encodeURIComponent(item.pn_id)}?grade=${item.quality}`}
            aria-disabled={busy || undefined} onClick={(event) => { if (isSubmitting()) event.preventDefault(); }}>{item.pn}</Link>
          <Tag color={item.stock_known === undefined ? undefined : item.quality === "good" ? "success" : "warning"}>
            {item.quality === "good" ? "好件" : "坏件"}
          </Tag>
        </div>
        {(form.shop || shops.length > 0) && <div className="xgj-account-select">
          {item.shop_locked || !shops.length || (shops.length === 1 && !row.shopUnavailable)
            ? <Typography.Text type="secondary">店铺 · {shops.find(shop => shop.login === form.shop)?.name ?? form.shop}</Typography.Text>
            : <Select aria-label="上架店铺" placeholder="重新选择店铺" value={row.shopUnavailable ? undefined : form.shop} disabled={fieldsLocked}
                options={shops.map(({ login, name }) => ({ value: login, label: name === login ? name : name + " · " + login }))}
                onChange={(shop) => onEdit({ shop })} />}
        </div>}
        {form.title && <Typography.Paragraph strong>{form.title}</Typography.Paragraph>}
        {item.description && (item.stock_known === undefined || item.description !== item.listing_description) &&
          <Typography.Paragraph className="xgj-listing-summary" type="secondary">{item.description}</Typography.Paragraph>}
        <ListingPhotos images={item.images} product={item.pn} size={48} />
        {item.stock_known !== undefined && <Link className="xgj-warehouse-link" to={`/warehouse?q=${encodeURIComponent(item.pn)}`}
          aria-disabled={busy || undefined} onClick={(event) => { if (isSubmitting()) event.preventDefault(); }}>维护库存、图文和默认价</Link>}
      </div>
      <div className="xgj-listing-fields">
        {item.stock_known !== undefined && <div className="xgj-stock-info">
          <strong>{item.stock_known ? `可售 ${item.stock} 件` : "可售库存未知"}</strong>
          <span>{item.on_hand == null ? "在手数量未知" : `在手 ${item.on_hand} 件`}</span>
          {item.quantity != null && item.state === "published" && <span>上次挂量 {item.quantity} 件</span>}
        </div>}
        <label className="xgj-listing-quantity">
          <span>上架数量 {item.stock_known === undefined && <Typography.Text type="secondary">在手 {item.stock} 件</Typography.Text>}</span>
          <InputNumber aria-label="上架数量" min={1} max={Math.max(1, maxQuantity)} precision={0} value={quantity}
            disabled={fieldsLocked || item.stock_known === false || item.stock === 0} onChange={(value) => onEdit({ quantity: value })} />
        </label>
        <label className="xgj-listing-price">
          <span>单价（元）</span>
          {item.previous_price_cents != null && <Typography.Text type="secondary"> · 原价 ¥{(item.previous_price_cents / 100).toFixed(2)}</Typography.Text>}
          <InputNumber aria-label="单价（元）" min={0.01} max={MAX_PRICE_CENTS / 100} precision={2} value={price} placeholder="填写单价"
            disabled={fieldsLocked} onChange={(value) => onEdit({ price: value })} />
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
          {canChooseCategory(item) ?
            <Select aria-label="闲鱼类目" showSearch optionFilterProp="label" options={categories} value={categoryId ?? undefined}
              placeholder="选择类目" disabled={fieldsLocked || !categories.length} onChange={(value) => onEdit({ categoryId: value })} /> :
            <Typography.Text strong>{item.category_name || categoryId}</Typography.Text>}
          {item.category_source === "rule" && <Typography.Text type="secondary" className="xgj-category-hint"> · 自动匹配</Typography.Text>}
        </div>
        {canEditDescription && <div className="xgj-listing-description">
          <label htmlFor={`xgj-description-${item.sku_id}`}>商品简介</label>
          {item.suggested_description && <Button size="small" type="link" disabled={fieldsLocked}
            onClick={() => onEdit({ description: item.suggested_description!, ...(item.category_locked && item.suggested_title ? { title: item.suggested_title } : {}) })}>
            {item.category_locked ? "套用标准标题和简介" : "套用标准简介"}</Button>}
          <Input.TextArea id={`xgj-description-${item.sku_id}`} autoSize={{ minRows: 2, maxRows: 5 }} value={description}
            disabled={fieldsLocked} status={invalidDescription ? "error" : undefined}
            aria-invalid={invalidDescription || undefined} aria-describedby={`xgj-description-count-${item.sku_id}`}
            onChange={(event) => onEdit({ description: event.target.value })} />
          <Typography.Text id={`xgj-description-count-${item.sku_id}`} type={invalidDescription ? "danger" : "secondary"}>
            {invalidDescription ? descriptionError : row.pnFallback ? `简介不足，上架时使用 ${row.pnFallback}` : `${length} / ${descriptionMax}`}
          </Typography.Text>
        </div>}
      </div>
      <div className="xgj-listing-actions">
        <Tag color={currentStatus.color}>{currentStatus.label}</Tag>
        {!locked && <div className="xgj-listing-buttons">
          <Button type="primary" disabled={!canSubmit || !actions.publish} onClick={() => actions.publish && onConfirm(actions.publish)}>{publishLabel}</Button>
          {item.state === "published" && <Button danger disabled={!canSubmit || !actions.delist} onClick={() => actions.delist && onConfirm(actions.delist)}>下架</Button>}
          {canEditDescription && item.category_locked && <Button disabled={!canSubmit || !actions.description}
            onClick={() => actions.description && onConfirm(actions.description)}>保存简介</Button>}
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
    </article>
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
        {confirmation.operations.map((operation) => <li key={operation.skuId}>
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
  const shops = registry.data?.items.filter(row => row.enabled && row.valid) ?? [];
  const lostAccess = !!shop && !!registry.data && !shops.some(row => row.login === shop);
  const noShop = !!registry.data && !shops.length;
  const currentShop = (!lostAccess && shop) || (shops.some(row => row.default) ? undefined : shops[0]?.login);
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
        {(shops.length > 1 || shops.some(row => !row.default)) && <Select className="xgj-shop-picker" aria-label="查看店铺"
          value={currentShop ?? shops.find(row => row.default)?.login}
          onChange={value => { setShop(value); setPage(1); }}
          options={shops.map(row => ({ value: row.login, label: row.name === row.login ? row.name : row.name + " · " + row.login }))} />}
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
  return b?.skuId === a.skuId && b.action === a.action && b.product === a.product &&
    JSON.stringify(b.input) === JSON.stringify(a.input);
}

function batchInputs(operations: ListingOperation[]): XgjBatchOperation[] {
  return operations.map((op) => {
    if (op.action === "description") throw new Error("商品简介只支持逐项提交");
    return op.action === "publish"
      ? { sku_id: op.skuId, action: "publish", payload: op.input }
      : { sku_id: op.skuId, action: "delist", payload: op.input };
  });
}

// 后台接收整批，未收到完整、匹配的回执之前只允许按原编号查回。
function batchSubmissions(pending: PendingBatch, receipt: XgjBatch): Submission[] {
  const rows = new Map(receipt?.items?.map((item) => [item.sku_id, item]));
  if (receipt?.request_id !== pending.id || rows.size !== pending.operations.length || rows.size !== receipt.items.length) {
    throw new ApiError(0, "批次回执不完整");
  }
  return pending.operations.map((operation) => {
    const row = rows.get(operation.skuId);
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
  const [search, setSearch] = useState(() => ({ q: (params.get("q") ?? "").trim().slice(0, 256), page: 1 }));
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
  const view = useRef({ active, search });
  if (view.current.active !== active || view.current.search !== search) view.current = { active, search };
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      const operation = writing.current;
      if (operation) {
        session.feedback = { ...session.feedback, [operation.skuId]: {
          operation, status: "unknown", text: "提交结果未知，请刷新核对后再操作",
        } };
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

  const queryKey = [...inventoryKey, search];
  const listing = useQuery({
    queryKey,
    queryFn: ({ signal }) => listXgjInventory(search.q, search.page, PAGE_SIZE, signal),
    enabled: active,
    refetchOnMount: "always",
    refetchInterval: (query) => query.state.data?.items.some(({ state }) => state === "queued" || state === "running") ? 3_000 : 15_000,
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
  useEffect(() => {
    const items = listing.data?.items;
    if (!listing.isFetchedAfterMount || listing.isError || !items?.length) return;
    const old = session.drafts;
    let next = old;
    for (const item of items) {
      const draft = old[item.sku_id];
      if (!draft) continue;
      const settled = settleDraft(item, draft, feedback[item.sku_id]);
      if (settled === draft) continue;
      if (next === old) next = { ...old };
      if (settled) next[item.sku_id] = settled;
      else delete next[item.sku_id];
    }
    if (next !== old) {
      session.drafts = next;
      setDrafts(next);
    }
  }, [listing.data, listing.isError, listing.isFetchedAfterMount, feedback, session]);
  // 旧服务没有 warehouse_enabled 字段，仅兼容本页逐项提交。新版两种库存来源都支持持久批次。
  const serverBatches = listing.data?.warehouse_enabled !== undefined;
  const enabled = active && listing.isFetchedAfterMount && listing.data?.enabled === true && !listing.isError;
  const { quoteFor, refreshPrices, skipPrices } = useListingPrices(
    active && listing.data?.enabled !== false, enabled ? listing.data?.items : undefined, selected,
  );
  const rowOf = (item: XgjInventoryItem) => {
    const quote = quoteFor(item);
    const defaults = listingDefaults(item, quote?.status === "ready" ? quote.yuan * 100 :
      quote?.status === "loading" ? null : item.price);
    const draft = drafts[item.sku_id];
    // 改数量、店铺或文案不冻结未到达的建议价。手动改价（包括清空）始终保留。
    const form = draft && !draft.priceEdited && quote
      ? { ...draft, price: defaults.price, baseValues: { ...draft.baseValues, price: defaults.price } }
      : draft ?? defaults;
    return { item, form, quote, row: listingActions(item, form, categoryIds, listing.data?.shops) };
  };
  const rows = (listing.data?.items ?? []).map(rowOf);
  const visible = new Map(rows.map((row) => [row.item.sku_id, row]));
  const selectable = rows.filter(({ row }) => !row.locked);
  const thisPageSelected = selectable.filter(({ item }) => selected.has(item.sku_id));
  const checkedRows = serverBatches ? Array.from(selected.values(), (item) => visible.get(item.sku_id) ?? rowOf(item)) : thisPageSelected;
  const bulkPublish: ListingOperation[] = [];
  const bulkDelist: ListingOperation[] = [];
  for (const { item, row: { actions } } of checkedRows) {
    if (feedback[item.sku_id]?.status === "unknown" || awaitingQueue(feedback[item.sku_id], item)) continue;
    if (actions.publish?.action === "publish" && actions.publish.input.mode !== "update") bulkPublish.push(actions.publish);
    if (actions.delist) bulkDelist.push(actions.delist);
  }
  const waitingPrices = checkedRows.filter(({ form, quote }) => quote?.status === "loading" && !form.priceEdited);
  const busy = !!progress || loadingSelection;
  const total = listing.data?.total ?? 0;
  const batchChanged = confirmation && (() => {
    if (confirmation.skipped === undefined) {
      const op = confirmation.operations[0];
      return op.action === "publish" && op.input.content_revision !== undefined &&
        !sameOperation(op, visible.get(op.skuId)?.row.actions.publish);
    }
    if (!!confirmation.requestId !== serverBatches) return true;
    const latest = confirmation.operations[0].action === "publish" ? bulkPublish : bulkDelist;
    return latest.length !== confirmation.operations.length || checkedRows.length - latest.length !== confirmation.skipped ||
      confirmation.operations.some((operation) => !sameOperation(operation, latest.find(({ skuId }) => skuId === operation.skuId)));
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
        const refreshedIds = new Set(refreshed.data.items.map(({ sku_id }) => sku_id));
        session.feedback = Object.fromEntries(Object.entries(session.feedback).filter(([id, result]) =>
          result.status !== "unknown" || result !== previous[id] || !refreshedIds.has(id)));
        setFeedback(session.feedback);
      }
    } catch {
      // 失败或取消的回读不解除对未知提交的限制。
    }
  }

  function saveDraft(id: string, draft?: ListingDraft) {
    const next = { ...session.drafts };
    if (draft) next[id] = draft;
    else delete next[id];
    session.drafts = next;
    setDrafts(next);
  }

  const shops = listing.data?.shops ?? [];
  const canChooseShop = checkedRows.filter(({ item, row }) => !item.shop_locked && !row.locked && !row.conflict);
  function selectShop(shop: string) {
    if (busy || pending) return;
    const next = { ...session.drafts };
    for (const { item, form } of canChooseShop) next[item.sku_id] = { ...form, shop };
    session.drafts = next;
    setDrafts(next);
  }

  function changeSearch(next: typeof search) {
    if (mutation.current || (next.q === search.q && next.page === search.page)) return;
    if (next.q !== search.q) {
      const query = new URLSearchParams(params);
      if (next.q) query.set("q", next.q);
      else query.delete("q");
      setParams(query, { replace: true });
    }
    if (!serverBatches || next.q !== search.q) setSelected(new Map());
    else setSelected((old) => {
      const snapshots = new Map(old);
      for (const { item } of rows) if (old.has(item.sku_id)) snapshots.set(item.sku_id, item);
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
        const data = await listXgjInventory(search.q, page, 50, controller.signal);
        if (data.total !== total || data.warehouse_enabled !== listing.data?.warehouse_enabled) {
          throw new Error("库存列表已变化，请刷新后重选");
        }
        for (const item of data.items) matches.set(item.sku_id, item);
      }
      if (matches.size !== total) throw new Error("库存列表已变化，请刷新后重选");
      // 预览仍使用页面上员工看到的这版，提交时由后台逐条验证版本。
      for (const { item } of rows) {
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
    const ids = new Set(operations.map((op) => op.skuId));
    const skipReasons = checkedRows.filter(({ item }) => !ids.has(item.sku_id)).map(({ row, item }) => {
      const waiting = feedback[item.sku_id]?.status === "unknown" || awaitingQueue(feedback[item.sku_id], item);
      const reason = waiting ? "上次请求仍需核对" : label === "下架" ? "当前不能下架" :
        item.publish_mode === "update" ? "已建挂牌，请单独更新" : row.reason;
      return `${row.product} · ${reason}`;
    });
    setConfirmation({
      title: `确认批量${label}？`, label: `确认批量${label}`, operations,
      skipped: checkedRows.length - operations.length,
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
      const acceptedIds = new Set<string>();
      for (const submission of submissions) {
        const { skuId } = submission.operation;
        next[skuId] = submission;
        if (submission.status === "queued") acceptedIds.add(skuId);
      }
      session.feedback = next;
      setFeedback(next);
      setSelected((old) => new Map(Array.from(old).filter(([id]) => !acceptedIds.has(id))));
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
      session.feedback = { ...session.feedback, [result.operation.skuId]: result };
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
          const item = current.items.find(({ sku_id }) => sku_id === operation.skuId);
          const currentOperation = item && rowOf(item).row.actions[operation.action];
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
          const status = error instanceof ApiError ? error.status : 0;
          const unknown = status === 0 || status >= 500;
          record({
            operation,
            status: unknown ? "unknown" : "rejected",
            text: unknown ? "提交结果未知，请刷新核对后再操作" : error instanceof Error ? error.message : "操作未完成",
          });
          stopped = unknown || status === 401 || status === 403;
        } finally {
          writing.current = undefined;
        }
      }
      if (bulk) setBatchResult(results);
      const submitted = results.filter(({ status }) => status === "queued").map(({ operation }) => operation);
      setSelected((old) => {
        const next = new Map(old);
        submitted.forEach(({ skuId }) => next.delete(skuId));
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
        <Input.Search key={search.q} aria-label="搜索库存" placeholder="搜索 PN 或描述" allowClear defaultValue={search.q} maxLength={256} disabled={busy}
          onSearch={(value) => changeSearch({ q: value.trim(), page: 1 })} />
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
          else changeSearch({ q: pn, page: 1 });
        }} />}
      {categoryNotice && <Alert type={categoryNotice.ok ? "success" : "error"} closable onClose={() => setCategoryNotice(undefined)} message={categoryNotice.text} />}
      {categories.isError && <Alert type="error" showIcon message="闲鱼类目加载失败，请刷新重试" />}
      {categories.isSuccess && !options.length && <Alert type="warning" showIcon message="暂无可选闲鱼类目" />}
      {listing.isError && <Alert type="error" showIcon message={listing.error.message} />}
      {listing.isPending && <div className="xgj-listing-empty"><Spin aria-label="正在加载库存" /></div>}
      {listing.isSuccess && !rows.length && <Empty description="没有符合条件的库存" />}
      {rows.length > 0 && <div className="xgj-bulk-toolbar">
        <Checkbox checked={selectable.length > 0 && thisPageSelected.length === selectable.length}
          indeterminate={thisPageSelected.length > 0 && thisPageSelected.length < selectable.length} disabled={busy || !selectable.length}
          onChange={(event) => selectItems((event.target.checked ? selectable : rows).map(({ item }) => item), event.target.checked)}>全选本页</Checkbox>
        {serverBatches && total > PAGE_SIZE && (total <= MAX_BATCH
          ? <Button type="link" size="small" loading={loadingSelection} disabled={busy} onClick={() => { void selectMatches(); }}>
              选择全部 {total} 项
            </Button>
          : <Typography.Text type="secondary">可跨页选择，最多 {MAX_BATCH} 项</Typography.Text>)}
        <Typography.Text type="secondary">{serverBatches ? `共选 ${checkedRows.length} 项` : `本页已选 ${checkedRows.length} 项`}</Typography.Text>
        {shops.length > 1 && canChooseShop.length > 0 && <Select<string | null> className="xgj-shop-picker" aria-label="批量选择店铺"
          placeholder={`为 ${canChooseShop.length} 项选择店铺`} value={null} disabled={busy || !!pending}
          onSelect={value => { if (value) selectShop(value); }} options={shops.map(({ name, login }) => ({ value: login, label: name === login ? name : name + " · " + login }))} />}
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
          {batchResult.map(({ operation, text }) => <li key={operation.skuId}>{`${operation.product} · ${text}`}</li>)}
        </ul>} />}
      <div className="xgj-listing-results">
        {rows.map(({ item, row, form, quote }) => <ListingRow quote={quote} key={item.sku_id} item={item} form={form} row={row} categories={options} shops={shops}
          enabled={enabled} busy={busy || !!pending?.operations.some((op) => op.skuId === item.sku_id)} isSubmitting={() => mutation.current !== null}
          selected={(serverBatches || !row.locked) && selected.has(item.sku_id)} feedback={feedback[item.sku_id]}
          onSelected={(checked) => selectItems([item], checked)}
          onEdit={(values) => saveDraft(item.sku_id, { ...(session.drafts[item.sku_id] ?? form), ...values,
            ...("price" in values ? { priceEdited: true } : {}) })}
          onReset={() => saveDraft(item.sku_id)}
          onRebase={() => saveDraft(item.sku_id, rebaseDraft(item, form, "all"))}
          onConfirm={(operation) => setConfirmation(singleConfirmation(operation))} />)}
      </div>
      {total > PAGE_SIZE && <Pagination current={search.page} pageSize={PAGE_SIZE} total={total} disabled={busy}
        showSizeChanger={false} onChange={(page) => changeSearch({ ...search, page })} />}
      {confirmation && active && <ConfirmationDialog confirmation={confirmation} enabled={enabled && !busy} changed={!!batchChanged}
        cancel={() => setConfirmation(undefined)} submit={() => { void submit(confirmation); }} />}
    </>
  );
}

export default function XgjInventoryPage() {
  const [params, setParams] = useSearchParams();
  const mutation = useRef<AbortController | null>(null);
  const tabName = params.get("tab");
  const active = tabName && ["store", "shops", "orders"].includes(tabName) ? tabName : "inventory";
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
        { key: "orders", label: "已售订单", children: active === "orders" ? <OrderRecords sales /> : null },
        { key: "shops", label: "店铺账号", children: <ShopAccounts active={active === "shops"} /> },
      ]} />
    </Card>
  );
}
