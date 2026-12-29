import { Button, Checkbox, Input, InputNumber, Select, Tag, Typography } from "antd";
import type { ShopOption } from "../../api/xgj-listings";
import { canChooseCategory, entryKey } from "./drafts";
import { awaitingQueue } from "./listingActions";
import { ShopImagePicker } from "./ListingPhotos";
import {
  MAX_PRICE_CENTS, descriptionMin, descriptionMax, titleMax, status,
  type CategoryOption, type ListingOperation, type ListingValues, type Submission,
} from "./model";
import type { ListingEntry } from "./useListingSession";

type FieldEditor = {
  entry: ListingEntry;
  fieldsLocked: boolean;
  onEdit: (values: Partial<ListingValues>) => void;
};

function OfferFields({ entry, fieldsLocked, onEdit, categories, compact }: FieldEditor & {
  compact: boolean;
  categories: CategoryOption[];
}) {
  const { item, form, quote, row } = entry;
  const { isNonPro, maxQuantity } = row;
  const { quantity, price, categoryId } = form;
  const lastPrice = item.last_sale_price_cents ?? (item.price_source === "last_sale" ? item.price : null);
  return (
    <>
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
    </>
  );
}

function CopyFields({ entry, fieldsLocked, onEdit }: FieldEditor) {
  const { item, form, row } = entry;
  const { canEditDescription, invalidControl, invalidDescription, invalidTitle, length, product } = row;
  const { description } = form;
  const suggestedDescription = item.suggested_description;
  const descriptionError = invalidControl
    ? "商品简介含有不支持的字符"
    : `商品简介须为 ${descriptionMin}–${descriptionMax} 字符，中文等字符按 2 个计`;
  const pool = item.gallery_images?.length ? item.gallery_images : item.images;
  const currentImageIds = form.imageIds ?? item.image_ids ?? item.images.map((img) => img.id);
  const canEditTitle = canEditDescription && (form.baseMode === "create" || item.category_locked);
  return (
    <>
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
        {suggestedDescription && <Button size="small" type="link" disabled={fieldsLocked}
          onClick={() => onEdit({
            description: suggestedDescription,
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
    </>
  );
}

export function ListingFields({
  entry, categories, shops, enabled, busy, selected, feedback, compact,
  onSelected, onEdit, onReset, onRebase, onConfirm,
}: {
  entry: ListingEntry;
  compact: boolean;
  categories: CategoryOption[];
  shops: ShopOption[];
  enabled: boolean;
  busy: boolean;
  selected: boolean;
  onSelected: (checked: boolean) => void;
  onEdit: FieldEditor["onEdit"];
  onReset: () => void;
  onRebase: () => void;
  onConfirm: (operation: ListingOperation) => void;
  feedback?: Submission;
}) {
  const { item, form, row } = entry;
  const { actions, canEditDescription, conflict, imagesChanged, isNonPro, locked, product } = row;
  const awaiting = awaitingQueue(feedback, item);
  const fieldsLocked = locked || busy || conflict || awaiting;
  const publishLabel = form.baseMode === "update" ? "更新挂牌" : form.baseMode === "relist" ? "重新上架" : "上架";
  const currentStatus = status[item.state];
  const canSubmit = enabled && !busy && !awaiting && feedback?.status !== "unknown";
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
          {isNonPro && <Tag>普通号限1件</Tag>}
          {!isNonPro && shops.find((s) => s.login === form.shop)?.is_pro === true && <Tag color="blue">鱼小铺</Tag>}
          <Tag color={currentStatus.color}>{currentStatus.label}</Tag>
          {item.item_id && <Typography.Text type="secondary">闲鱼 ID {item.item_id}</Typography.Text>}
        </div>
      )}
      <div className="xgj-listing-fields">
        <OfferFields entry={entry} onEdit={onEdit} fieldsLocked={fieldsLocked} categories={categories} compact={compact} />
        <CopyFields entry={entry} onEdit={onEdit} fieldsLocked={fieldsLocked} />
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
