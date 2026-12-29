import { useState } from "react";
import { Button, Checkbox, Tag, Typography } from "antd";
import { Link } from "react-router-dom";
import type { ShopOption, XgjShopListing } from "../../api/xgj-listings";
import { shopLoginsForItem } from "./batchPlan";
import { rebaseDraft } from "./drafts";
import { singleConfirmation } from "./listingActions";
import { ListingFields } from "./ListingFields";
import { ListingPhotos } from "./ListingPhotos";
import { status, type PendingBatch, type ViewMode } from "./model";
import type { InventoryQuery } from "./useInventoryQuery";
import type { InventorySelection } from "./useInventorySelection";
import type { ListingSession, ListingEntry } from "./useListingSession";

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

export function InventoryResults({
  rows, viewMode, query, selection, state, busy, pending,
}: {
  rows: ListingEntry[];
  viewMode: ViewMode;
  query: Pick<InventoryQuery, "mutation" | "options" | "shops" | "serverBatches" | "enabled">;
  selection: Pick<InventorySelection, "selectItems" | "selected" | "switchActiveShop" | "setConfirmation">;
  state: Pick<ListingSession, "rowForShop" | "feedback" | "saveDraft" | "editDraft">;
  busy: boolean;
  pending?: PendingBatch;
}) {
  const { mutation, options, shops, serverBatches, enabled } = query;
  const { selected, selectItems, setConfirmation } = selection;
  const { rowForShop, feedback, saveDraft, editDraft } = state;
  const [expandedSkus, setExpandedSkus] = useState<Set<string>>(() => new Set());

  function toggleExpandedSku(skuId: string) {
    setExpandedSkus((prev) => {
      const next = new Set(prev);
      if (next.has(skuId)) next.delete(skuId);
      else next.add(skuId);
      return next;
    });
  }

  function switchActiveShop(shop: string) {
    if (!busy && !pending) selection.switchActiveShop(shop);
  }

  function renderFields(entry: ListingEntry, compact: boolean) {
    const shop = compact ? entry.item.shop : entry.form.shop;
    const meta = shops.find((option) => option.login === shop);
    return (
      <ListingFields
        key={compact ? entry.key : undefined}
        compact={compact}
        entry={entry}
        categories={options}
        shops={shops}
        enabled={enabled}
        busy={busy || !!pending?.operations.some((op) => op.key === entry.key)}
        selected={(compact || serverBatches || !entry.row.locked) && selected.has(entry.base.sku_id)}
        feedback={feedback[entry.key]}
        onSelected={(checked) => selectItems([entry.base], checked)}
        onEdit={(values) => editDraft(entry, values)}
        onReset={() => saveDraft(entry.key)}
        onRebase={() => saveDraft(entry.key, rebaseDraft(entry.item, entry.form, "all", meta))}
        onConfirm={(operation) => setConfirmation(singleConfirmation(operation))}
      />
    );
  }

  return (
    <div className="xgj-listing-results">
      {rows.map((primary) => {
        const { base, item, form, row } = primary;
        const shopList = shopLoginsForItem(base, shops);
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
                {shopList.map((login) => renderFields(rowForShop(base, login), true))}
              </div>
            ) : renderFields(primary, false)}
          </article>
        );
      })}
    </div>
  );
}
