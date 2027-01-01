import type { ShopOption, XgjInventoryItem } from "../../api/xgj-listings";
import { awaitingQueue, sameOperation } from "./listingActions";
import { MAX_BATCH, type ListingConfirmation, type ListingOperation } from "./model";
import type { InventoryQuery } from "./useInventoryQuery";
import type { InventorySelection } from "./useInventorySelection";
import type { ListingSession } from "./useListingSession";

export function shopLoginsForItem(base: XgjInventoryItem, shops: ShopOption[]) {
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
}

export function planBatch(
  query: Pick<InventoryQuery, "rawItems" | "shops" | "activeShop" | "serverBatches">,
  selection: Pick<InventorySelection, "selected" | "bulkShops" | "confirmation">,
  state: Pick<ListingSession, "rowForShop" | "feedback">,
) {
  const { rawItems, shops, activeShop, serverBatches } = query;
  const { selected, bulkShops, confirmation } = selection;
  const { rowForShop, feedback } = state;
  const rows = rawItems.map((item) => {
    const entry = rowForShop(item, activeShop ?? item.shop);
    // 勾选面向 SKU，当前店有排队任务时仍可显式选择其他店铺。
    const canSelect = !entry.row.locked || shops.some(({ login }) =>
      login !== entry.item.shop && !rowForShop(item, login).row.locked);
    return { ...entry, canSelect };
  });
  const selectable = rows.filter(entry => entry.canSelect);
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
  const waitingPrices = Array.from(waitingPriceMap.values());

  function hasChanged(approved: ListingConfirmation) {
    if (approved.skipped === undefined) {
      const op = approved.operations[0];
      if (!shops.length && (op.action !== "publish" || op.input.content_revision === undefined)) return false;
      const base = rawItems.find((item) => item.sku_id === op.skuId);
      if (!base) return true;
      const visible = op.shop ? shopLoginsForItem(base, shops).includes(op.shop) : !base.shop && !shops.length;
      if (!visible) return true;
      const entry = rowForShop(base, op.shop);
      return entry.key !== op.key || !sameOperation(op, entry.row.actions[op.action]);
    }
    if (!!approved.requestId !== serverBatches) return true;
    const latest = (approved.operations[0].action === "publish" ? bulkPublish : bulkDelist).slice(0, MAX_BATCH);
    return latest.length !== approved.operations.length ||
      approved.operations.some((operation) => !sameOperation(operation, latest.find(({ key }) => key === operation.key)));
  }

  function previewBatch(operations: ListingOperation[], label: string): ListingConfirmation {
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
        return `${shopEntry.row.product}${shopEntry.row.shopLabel ? `（${shopEntry.row.shopLabel}）` : ""} · ${reason}`;
      }).filter((text): text is string => Boolean(text)));
    return {
      title: `确认批量${label}？`,
      label: `确认批量${label}`,
      operations: capped,
      skipped: Math.max(0, totalExpected - capped.length),
      ...(serverBatches ? { requestId: crypto.randomUUID(), skipReasons } : {}),
    };
  }

  return {
    rows, selectable, thisPageSelected, checkedRows, waitingPrices, bulkPublish, bulkDelist, previewBatch,
    batchChanged: confirmation ? hasChanged(confirmation) : false,
  };
}
