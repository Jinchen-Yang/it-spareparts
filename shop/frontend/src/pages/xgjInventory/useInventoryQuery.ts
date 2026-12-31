import { useLayoutEffect, useMemo, useRef, useState, type MutableRefObject } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { listXgjCategories, listXgjInventory, syncXgjCategories } from "../../api/xgj-listings";
import { usePageCache } from "../../cache/PageCache";
import { PAGE_SIZE } from "./model";

const inventoryKey = ["xgj-inventory"];

export type InventoryQuery = ReturnType<typeof useInventoryQuery>;

export function useInventoryQuery(active: boolean, mutation: MutableRefObject<AbortController | null>) {
  const cache = usePageCache();
  const [params, setParams] = useSearchParams();
  const [search, setSearch] = useState(() => ({
    q: (params.get("q") ?? "").trim().slice(0, 256),
    page: 1,
    includeZeroStock: false,
  }));
  const [activeShop, setActiveShop] = useState<string | undefined>(() => params.get("shop") || undefined);
  const [syncing, setSyncing] = useState(false);
  const [categoryNotice, setCategoryNotice] = useState<{ ok: boolean; text: string }>();

  // 只有已提交的视图才能解除未知请求的锁定。切换后又返回时也必须使用新的标识。
  const view = useRef({ active, search, activeShop });
  useLayoutEffect(() => {
    view.current = { active, search, activeShop };
  }, [active, search, activeShop]);

  const queryKey = [...inventoryKey, search, activeShop ?? ""];
  const listing = useQuery({
    queryKey,
    queryFn: ({ signal }) => listXgjInventory(search.q, search.page, PAGE_SIZE, signal, {
      shop: activeShop,
      includeZeroStock: search.includeZeroStock,
    }),
    enabled: active,
    // 切回缓存中的店铺也要拿到新回执，才能恢复本次视图的操作。
    staleTime: 0,
    refetchOnMount: "always",
    refetchInterval: (query) => query.state.data?.items.some((item) =>
      item.state === "queued" || item.state === "running" ||
      item.listings?.some((row) => row.state === "queued" || row.state === "running")) ? 3_000 : 15_000,
  }, cache);
  const categories = useQuery({
    queryKey: ["xgj-categories"],
    queryFn: ({ signal }) => listXgjCategories(signal),
    staleTime: 60_000,
    enabled: active,
  }, cache);
  const options = useMemo(() => {
    const items = categories.data?.items ?? [];
    const counts = new Map<string, number>();
    for (const { name } of items) counts.set(name, (counts.get(name) ?? 0) + 1);
    return items.map(({ id, name }) => ({
      value: id, label: counts.get(name) === 1 ? name : `${name}（${id}）`,
    }));
  }, [categories.data]);
  const categoryIds = useMemo(() => new Set(options.map(({ value }) => value)), [options]);
  const shops = useMemo(() => listing.data?.shops ?? [], [listing.data?.shops]);
  // 无 shop 参数时，兼容接口可按 SKU 返回各自的旧挂牌店。首次读到可用店铺后
  // 固定服务端首选店并按店回查，后续翻页、轮询和重试都沿用它，失效也不自动换店。
  const firstShop = shops[0]?.login;
  const choosingShop = !activeShop && !!firstShop;
  useLayoutEffect(() => {
    if (active && choosingShop && listing.isFetchedAfterMount && listing.isSuccess) setActiveShop(firstShop);
  }, [active, choosingShop, firstShop, listing.isFetchedAfterMount, listing.isSuccess]);

  const autoStockCapEnabled = listing.data?.auto_stock_cap_enabled === true;
  const serverBatches = listing.data?.warehouse_enabled !== undefined;
  // 旧接口省略 shops，只有显式空列表代表所有店铺均不可用。
  const noShop = listing.data?.shops?.length === 0;
  const enabled = active && !noShop && !choosingShop && listing.isFetchedAfterMount && listing.data?.enabled === true && !listing.isError;
  const shopLogins = useMemo(() => shops.map((s) => s.login), [shops]);
  const rawItems = choosingShop ? [] : listing.data?.items ?? [];
  const total = listing.data?.total ?? 0;

  async function refresh() {
    await cache.cancelQueries({ queryKey: inventoryKey });
    await cache.invalidateQueries({ queryKey: inventoryKey });
  }

  async function syncCategories() {
    if (syncing || mutation.current) return;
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

  function updateShop(nextShop: string | undefined) {
    setActiveShop(nextShop);
    const query = new URLSearchParams(params);
    if (nextShop) query.set("shop", nextShop);
    else query.delete("shop");
    setParams(query, { replace: true });
  }

  function updateSearch(next: typeof search) {
    if (next.q !== search.q) {
      const query = new URLSearchParams(params);
      if (next.q) query.set("q", next.q);
      else query.delete("q");
      setParams(query, { replace: true });
    }
    setSearch(next);
  }

  return {
    active, cache, queryKey, mutation, view, listing, shops, shopLogins, rawItems, total,
    activeShop, updateShop, search, updateSearch, serverBatches, autoStockCapEnabled, enabled, noShop,
    categories, options, categoryIds, syncing, categoryNotice, setCategoryNotice, syncCategories, refresh,
  };
}
