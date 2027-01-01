import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Empty, Image, Pagination, Select, Spin, Typography } from "antd";
import { listXgjStoreListings } from "../../api/xgj-listings";
import { usePageCache } from "../../cache/PageCache";
import { shopUrl } from "../../deployment";
import { useShops } from "../XgjShopAccounts";
import { shopName } from "./shopName";
import { PAGE_SIZE } from "./model";

export function StoreListings({ active, isAdmin }: { active: boolean; isAdmin: boolean }) {
  const cache = usePageCache();
  const [page, setPage] = useState(1);
  const [shop, setShop] = useState<string>();
  const registry = useShops(active);
  const shops = registry.data?.items.filter((row) => row.enabled && row.valid) ?? [];
  const lostAccess = !!shop && !!registry.data && !shops.some((row) => row.login === shop);
  const noShop = !!registry.data && !shops.length;
  const currentShop = (!lostAccess && shop) || (shops.some((row) => row.default) ? undefined : shops[0]?.login);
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

  const selectedShop = currentShop ?? shops.find(row => row.default)?.login;
  const visible = noShop || lostAccess || listings.isError ? undefined : listings.data;
  return (
    <>
      <div className="xgj-listing-toolbar xgj-store-toolbar">
        {(shops.length > 1 || shops.some((row) => !row.default)) && <Select className="xgj-shop-picker" aria-label="查看店铺"
          virtual={false}
          value={selectedShop}
          onChange={(value) => { setShop(value); setPage(1); }}
          options={shops.map((row) => ({ value: row.login, label: shopName(shops, row.login) }))} />}
        {visible && <Typography.Text strong>
          {selectedShop && `${shopName(shops, selectedShop)} · `}在售 {visible.total} 件商品
        </Typography.Text>}
        <Button disabled={noShop} loading={listings.isFetching} onClick={() => { void listings.refetch(); }}>刷新在售</Button>
      </div>
      {noShop && <Alert type="warning" message={isAdmin ? "暂无可用店铺，请到店铺账号同步授权" : "暂无可用店铺，请联系商城管理员同步授权"} />}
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
