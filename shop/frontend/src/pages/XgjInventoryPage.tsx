import { useRef } from "react";
import { Card, Tabs } from "antd";
import { useSearchParams } from "react-router-dom";
import ShopAccounts from "./XgjShopAccounts";
import { OrderRecords } from "./warehouse/Records";
import { InventoryListings } from "./xgjInventory/InventoryListings";
import { StoreListings } from "./xgjInventory/StoreListings";
import "./WarehousePage.css";
import "./XgjInventoryPage.css";

export default function XgjInventoryPage({ isAdmin = true }: { isAdmin?: boolean }) {
  const [params, setParams] = useSearchParams();
  const mutation = useRef<AbortController | null>(null);
  const tabName = params.get("tab");
  const allowedTabs = isAdmin ? ["store", "shops", "orders"] : ["store"];
  const active = tabName && allowedTabs.includes(tabName) ? tabName : "inventory";
  return (
    <Card title="库存上架" className="xgj-inventory">
      <Tabs tabBarGutter={14} activeKey={active} onChange={(tab) => {
        if (mutation.current) return;
        const next = new URLSearchParams(params);
        if (tab !== "inventory") next.set("tab", tab);
        else next.delete("tab");
        setParams(next);
      }} items={[
        { key: "inventory", label: "商城库存", children: <InventoryListings isAdmin={isAdmin} active={active === "inventory"} mutation={mutation} /> },
        { key: "store", label: "店铺在售", children: <StoreListings isAdmin={isAdmin} active={active === "store"} /> },
        ...(isAdmin ? [
          { key: "orders", label: "已售订单", children: active === "orders" ? <OrderRecords sales /> : null },
          { key: "shops", label: "店铺账号", children: <ShopAccounts active={active === "shops"} /> },
        ] : []),
      ]} />
    </Card>
  );
}
