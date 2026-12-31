import { useEffect, useRef, useState } from "react";
import { getPriceReference, type PriceReference } from "../api/inventory";
import type { XgjInventoryItem } from "../api/xgj-listings";
import { warehousePrice } from "./xgjInventory/drafts";

export type ListingQuote = { status: "ready"; yuan: number } | { status: "missing" | "unavailable" | "loading" | "skipped" };
const MAX_CONCURRENT = 3;

function normalizePn(pn: string) {
  return pn.trim().replace(/[‐‑‒–—―−﹘﹣－]/g, "-").replace(/\s+/g, " ").toUpperCase();
}

export function suggestedYuan(pn: string, reference: PriceReference): number | null {
  if (reference.purchase_restricted !== false || reference.reference_only !== true ||
      reference.pn !== normalizePn(pn)) return null;
  const prices = reference.prices.filter(row => row.kind === "purchase" && row.tax_basis === "ex_tax");
  if (prices.length !== 1) return null;
  const { amount, currency, sample_count: samples } = prices[0];
  if (currency !== "CNY" || samples === 0 || typeof amount !== "string" || !/^\d+(?:\.\d{1,4})?$/.test(amount)) return null;
  // 金额最多四位小数。先转为万分之一元的整数，乘 3/5 后仅在整元处四舍五入。
  const [whole, fraction = ""] = amount.split(".");
  const units = Number(whole + fraction.padEnd(4, "0"));
  const yuan = Math.floor((units * 3 + 25_000) / 50_000);
  return yuan >= 1 && yuan <= 1_000_000 ? yuan : null;
}

function needsPrice(item: XgjInventoryItem) {
  return (item.price == null || item.price_source === "last_sale") &&
    ((item.publish_mode === "create" && item.state === "unlisted") ||
     (item.publish_mode === "relist" && item.state === "offline")) &&
    !item.legacy_conflict && !item.publish_blocked;
}

function needsPriceAnyShop(item: XgjInventoryItem, shopLogins?: string[]) {
  if (needsPrice(item)) return true;
  if (item.legacy_conflict) return false;
  if (item.listings?.some((entry) =>
    (entry.price == null || entry.price_source === "last_sale") &&
    ((entry.publish_mode === "create" && entry.state === "unlisted") ||
     (entry.publish_mode === "relist" && entry.state === "offline")) &&
    !entry.publish_blocked
  )) {
    return true;
  }
  if (shopLogins && shopLogins.some((login) => !item.listings?.some((l) => l.shop === login))) {
    // 尚有未挂牌店铺。若未挂牌时需按建议价预填（无手填价且无库房价，或需对比同档成交价）则预先查询。
    return warehousePrice(item) == null;
  }
  return false;
}

function keyFor(item: XgjInventoryItem) {
  return JSON.stringify([item.pn_id, item.pn]);
}

async function fetchQuote(item: XgjInventoryItem, signal: AbortSignal): Promise<ListingQuote> {
  try {
    const yuan = suggestedYuan(item.pn, await getPriceReference(item.pn_id, signal));
    return yuan === null ? { status: "missing" } : { status: "ready", yuan };
  } catch {
    return { status: "unavailable" };
  }
}

// 只保留当前页和跨页勾选项的建议价。库存轮询不重新请求，也不缓存采购原价。
export function useListingPrices(
  active: boolean,
  items: XgjInventoryItem[] | undefined,
  selected: Map<string, XgjInventoryItem>,
  shopLogins?: string[],
) {
  const [quotes, setQuotes] = useState(() => new Map<string, ListingQuote>());
  const requests = useRef(new Map<string, AbortController>());
  const shopKey = shopLogins ? shopLogins.join("\0") : "";

  const needed = new Map<string, XgjInventoryItem>();
  if (active) {
    const current = new Map((items ?? []).map(item => [item.sku_id, item]));
    for (const [id, item] of selected) if (!current.has(id)) current.set(id, item);
    for (const item of current.values()) {
      if (needsPriceAnyShop(item, shopLogins)) needed.set(keyFor(item), item);
    }
  }
  const neededKeys = new Set(needed.keys());

  useEffect(() => {
    const pending = requests.current;
    return () => {
      for (const request of pending.values()) request.abort();
      pending.clear();
    };
  }, []);

  useEffect(() => {
    const activeNeeded = new Map<string, XgjInventoryItem>();
    if (active) {
      const current = new Map((items ?? []).map(item => [item.sku_id, item]));
      for (const [id, item] of selected) if (!current.has(id)) current.set(id, item);
      for (const item of current.values()) {
        if (needsPriceAnyShop(item, shopLogins)) activeNeeded.set(keyFor(item), item);
      }
    }
    const pending = requests.current;
    for (const [key, request] of pending) {
      if (!activeNeeded.has(key)) request.abort();
      if (!activeNeeded.has(key) || quotes.has(key)) pending.delete(key);
    }
    if (Array.from(quotes.keys()).some(key => !activeNeeded.has(key))) {
      setQuotes(old => new Map(Array.from(old).filter(([key]) => activeNeeded.has(key))));
    }
    for (const [key, item] of activeNeeded) {
      if (pending.size >= MAX_CONCURRENT) break;
      if (quotes.has(key) || pending.has(key)) continue;
      const controller = new AbortController();
      pending.set(key, controller);
      void fetchQuote(item, controller.signal).then(quote => {
        if (!controller.signal.aborted) setQuotes(old => new Map(old).set(key, quote));
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, items, selected, quotes, shopKey]);

  function quoteFor(item: XgjInventoryItem): ListingQuote | undefined {
    const key = keyFor(item);
    if (!active || !needsPrice(item)) return undefined;
    return quotes.get(key) ?? (neededKeys.has(key) ? { status: "loading" } : undefined);
  }
  function refreshPrices() {
    for (const request of requests.current.values()) request.abort();
    requests.current.clear();
    setQuotes(new Map());
  }
  function skipPrices(waiting: XgjInventoryItem[]) {
    const keys = waiting.map(keyFor);
    for (const key of keys) requests.current.get(key)?.abort();
    setQuotes(old => {
      const next = new Map(old);
      for (const key of keys) if (!next.has(key)) next.set(key, { status: "skipped" });
      return next;
    });
  }
  return { quoteFor, refreshPrices, skipPrices };
}
