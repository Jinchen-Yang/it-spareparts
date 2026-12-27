import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { QueryClient, QueryClientProvider, queryOptions } from "@tanstack/react-query";
import { onApiMutation, onApiSessionExpired, type ApiMutation } from "../api/client";
import { getPn, type PageResult, type Pn, type Sku } from "../api";

/** 仅缓存页面展示数据，认证边界销毁；上传凭证和人工草稿不进入此缓存。 */
export function createPageCache() {
  return new QueryClient({ defaultOptions: { queries: {
    staleTime: 15_000, gcTime: 5 * 60_000, retry: false,
    refetchOnWindowFocus: "always", refetchOnReconnect: "always",
  } } });
}
const CacheContext = createContext<QueryClient | null>(null);

export function affectedPageKeys({ path }: ApiMutation): string[] {
  if (path.startsWith("/api/warehouse/") || path.startsWith("/api/return-handoffs/")) return ["warehouse", "xgj-inventory", "products", "pn", "catalog-tasks"];
  if (path.startsWith("/api/xgj/orders/")) return ["warehouse-orders"];
  if (/^\/api\/pn(?:\/|$)/.test(path)) return ["products", "pn", "catalog-tasks"];
  if (/^\/api\/(?:sku|imports|alias-merges)(?:\/|$)/.test(path)) return ["products", "pn", "catalog-tasks"];
  if (/^\/api\/images(?:\/|$)/.test(path)) return ["products", "pn"];
  if (/^\/api\/inbox(?:\/|$)/.test(path)) return ["inbox", "products", "pn", "catalog-tasks"];
  if (/^\/api\/users(?:\/|$)/.test(path)) return ["catalog-assignees", "catalog-tasks"];
  return [];
}
export async function invalidatePageMutation(client: QueryClient, event: ApiMutation) {
  const roots = affectedPageKeys(event);
  if (!roots.length) return;
  const predicate = (query: { queryKey: readonly unknown[] }) => roots.includes(String(query.queryKey[0]));
  // 写入前已在途的GET不能迟到后把旧版本重新标为新鲜。
  await client.cancelQueries({ predicate });
  await client.invalidateQueries({ predicate });
}
function connect(client: QueryClient, expired?: () => void) {
  const unsubscribe = onApiMutation((event) => { void invalidatePageMutation(client, event); });
  const clear = () => { void client.cancelQueries(); client.clear(); };
  const unexpire = onApiSessionExpired(() => { clear(); expired?.(); });
  return () => { unsubscribe(); unexpire(); clear(); };
}
export function PageCacheProvider({ children }: { children: ReactNode }) {
  const [client] = useState(createPageCache);
  const [expired, setExpired] = useState(false);
  useEffect(() => connect(client, () => setExpired(true)), [client]);
  return <CacheContext.Provider value={client}><QueryClientProvider client={client}>{expired ? null : children}</QueryClientProvider></CacheContext.Provider>;
}
/** 独立组件测试/预览拥有自己的缓存，避免全局单例跨账号或跨测试残留。 */
export function usePageCache() {
  const shared = useContext(CacheContext);
  const [local] = useState(createPageCache);
  useEffect(() => {
    if (shared) return;
    local.mount(); const disconnect = connect(local);
    return () => { disconnect(); local.unmount(); };
  }, [shared, local]);
  return shared || local;
}
export const productOptions = (id: string) => queryOptions({
  queryKey: ["pn", id], queryFn: ({ signal }) => getPn(id, signal),
  refetchOnMount: "always", refetchInterval: 15_000,
});
/** 资料、图库和每个SKU的库存独立版本化，较迟到达不代表较新。 */
export function mergeProductSnapshot(current: Pn | null | undefined, incoming: Pn): Pn {
  if (!current || current.id !== incoming.id) return incoming;
  const catalog = (incoming.catalog_revision ?? 0) >= (current.catalog_revision ?? 0) ? incoming : current;
  const gallery = incoming.gallery_revision >= current.gallery_revision ? incoming : current;
  return {
    ...catalog,
    images: gallery.images, candidates: gallery.candidates, main_image: gallery.main_image,
    has_image: gallery.has_image, gallery_revision: gallery.gallery_revision,
    skus: catalog.skus.map((sku) => {
      const a = current.skus.find((item) => item.id === sku.id), b = incoming.skus.find((item) => item.id === sku.id);
      const stock = a && b ? (b.stock_revision >= a.stock_revision ? b : a) : a || b || sku;
      return { ...sku, qty_on_hand: stock.qty_on_hand, stock_revision: stock.stock_revision };
    }),
  };
}
export function rememberProduct(client: QueryClient, pn: Pn) {
  void client.cancelQueries({ queryKey: ["pn", pn.id], exact: true });
  client.setQueryData<Pn>(["pn", pn.id], (current) => mergeProductSnapshot(current, pn));
  client.setQueriesData<PageResult<Pn>>({ queryKey: ["products"] }, (page) => page ? { ...page, items: page.items.map((current) => current.id === pn.id ? mergeProductSnapshot(current, pn) : current) } : page);
}
export function rememberStock(client: QueryClient, stock: Sku) {
  const update = (pn: Pn): Pn => pn.id !== stock.pn_id ? pn : { ...pn, skus: pn.skus.map((sku) =>
    sku.id === stock.id && stock.stock_revision >= sku.stock_revision ? { ...sku, qty_on_hand: stock.qty_on_hand, stock_revision: stock.stock_revision } : sku) };
  client.setQueryData<Pn>(["pn", stock.pn_id], (pn) => pn ? update(pn) : pn);
  client.setQueriesData<PageResult<Pn>>({ queryKey: ["products"] }, (page) => page ? { ...page, items: page.items.map(update) } : page);
}
export const preloadProductPage = () => import("../pages/ProductDetailPage");
export function prefetchProduct(client: QueryClient, id: string) {
  void preloadProductPage();
  void client.prefetchQuery({ ...productOptions(id), staleTime: 15_000 });
}
