import { useEffect, useMemo, useRef, useState } from "react";
import type { QueryClient } from "@tanstack/react-query";
import type { XgjInventoryItem } from "../../api/xgj-listings";
import { useListingPrices } from "../xgjListingPrices";
import { entryKey, listingDefaults, projectForShop, settleDraft } from "./drafts";
import { listingActions } from "./listingActions";
import type { InventorySession, ListingDraft, ListingOperation, ListingValues } from "./model";
import type { InventoryQuery } from "./useInventoryQuery";

// 草稿跟随登录会话的页面缓存实例，仅保存在内存里。
const inventorySessions = new WeakMap<QueryClient, InventorySession>();

export type ListingSession = ReturnType<typeof useListingSession>;
export type ListingEntry = ReturnType<ListingSession["rowForShop"]>;

export function useListingSession(query: Pick<InventoryQuery,
  "active" | "cache" | "queryKey" | "mutation" | "view" | "listing" | "categories" | "categoryIds" |
  "activeShop" | "shops" | "shopLogins" | "enabled" | "autoStockCapEnabled"
>, selected: Map<string, XgjInventoryItem>) {
  const {
    active, cache, queryKey, mutation, view, listing, categories, categoryIds,
    activeShop, shops, shopLogins, enabled, autoStockCapEnabled,
  } = query;
  const session = useMemo(() => {
    const existing = inventorySessions.get(cache);
    if (existing) return existing;
    const created: InventorySession = { drafts: {}, feedback: {} };
    inventorySessions.set(cache, created);
    return created;
  }, [cache]);
  const [drafts, setDrafts] = useState(session.drafts);
  const [feedback, setFeedback] = useState(session.feedback);
  const writing = useRef<ListingOperation>();
  const mounted = useRef(false);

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
        const refreshedShopMap = new Map(refreshed.data.items.map((row) => [row.sku_id, row.shop]));
        session.feedback = Object.fromEntries(Object.entries(session.feedback).filter(([, result]) => {
          if (result.status !== "unknown" || result !== previous[result.operation.key]) return true;
          if (!refreshedShopMap.has(result.operation.skuId)) return true;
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

  function editDraft(entry: ReturnType<typeof rowForShop>, values: Partial<ListingValues>) {
    saveDraft(entry.key, {
      ...(session.drafts[entry.key] ?? entry.form),
      ...values,
      ...("price" in values ? { priceEdited: true } : {}),
    });
  }

  return { session, writing, feedback, setFeedback, skipPrices, rowForShop, reload, saveDraft, editDraft };
}
