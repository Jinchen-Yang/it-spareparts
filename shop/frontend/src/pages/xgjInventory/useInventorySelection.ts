import { useEffect, useState } from "react";
import { listXgjInventory, type XgjInventoryItem } from "../../api/xgj-listings";
import { MAX_BATCH, type ListingConfirmation } from "./model";
import type { InventoryQuery } from "./useInventoryQuery";

export type InventorySelection = ReturnType<typeof useInventorySelection>;

export function useInventorySelection(query: Pick<InventoryQuery,
  "active" | "activeShop" | "search" | "listing" | "rawItems" | "shopLogins" | "serverBatches" |
  "mutation" | "total" | "updateShop" | "updateSearch"
>) {
  const {
    active, activeShop, search, listing, rawItems, shopLogins, serverBatches,
    mutation, total, updateShop, updateSearch,
  } = query;
  const [bulkShops, setBulkShops] = useState<string[]>([]);
  const [selected, setSelected] = useState<Map<string, XgjInventoryItem>>(() => new Map());
  const [loadingSelection, setLoadingSelection] = useState(false);
  const [batchError, setBatchError] = useState<string>();
  const [confirmation, setConfirmation] = useState<ListingConfirmation>();

  useEffect(() => {
    if (!active) {
      setSelected(new Map());
      setConfirmation(undefined);
    }
  }, [active]);

  useEffect(() => {
    if (!listing.data?.shops) return;
    const validSet = new Set(shopLogins);
    setBulkShops((prev) => {
      const next = prev.filter((login) => validSet.has(login));
      return next.length === prev.length ? prev : next;
    });
  }, [listing.data?.shops, shopLogins]);

  function switchActiveShop(nextShop: string | undefined) {
    if (mutation.current) return;
    setSelected(new Map());
    setConfirmation(undefined);
    updateShop(nextShop);
  }

  function changeSearch(next: typeof search) {
    if (mutation.current || (next.q === search.q && next.page === search.page && next.includeZeroStock === search.includeZeroStock)) return;
    if (!serverBatches || next.q !== search.q || next.includeZeroStock !== search.includeZeroStock) setSelected(new Map());
    else setSelected((old) => {
      const snapshots = new Map(old);
      for (const item of rawItems) if (old.has(item.sku_id)) snapshots.set(item.sku_id, item);
      return snapshots;
    });
    setBatchError(undefined);
    setConfirmation(undefined);
    updateSearch(next);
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
    if (loadingSelection || mutation.current || total > MAX_BATCH) return;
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

  return {
    selected, setSelected, loadingSelection, selectItems, selectMatches, changeSearch, switchActiveShop,
    bulkShops, setBulkShops, batchError, setBatchError, confirmation, setConfirmation,
  };
}
