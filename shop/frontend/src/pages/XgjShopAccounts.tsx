import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Empty, Spin, Tag, Typography } from "antd";
import { enableXgjShop, listXgjShops, syncXgjShops } from "../api/xgj-listings";
import { usePageCache } from "../cache/PageCache";

export function useShops(active: boolean) {
  return useQuery({
    queryKey: ["xgj-shops"], enabled: active, retry: false,
    queryFn: ({ signal }) => listXgjShops(signal),
  }, usePageCache());
}

export default function ShopAccounts({ active }: { active: boolean }) {
  const cache = usePageCache();
  const shops = useShops(active);
  const writable = active && shops.isSuccess && !shops.isFetching && shops.data.read_enabled;
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState<{ ok: boolean; text: string }>();
  async function update(id?: string) {
    if (busy || !writable) return;
    setBusy(id ?? "sync");
    setMessage(undefined);
    try {
      await cache.cancelQueries({ queryKey: ["xgj-shops"] });
      const data = await (id ? enableXgjShop(id) : syncXgjShops());
      cache.setQueryData(["xgj-shops"], data);
      await Promise.all(["xgj-inventory", "xgj-store-listings"].map(key => cache.invalidateQueries({ queryKey: [key] })));
      setMessage({ ok: true, text: id ? "店铺已添加，可在商城库存选择该店上架。" : "已同步店铺授权，请添加需要管理的店铺。" });
    } catch (error) {
      setMessage({ ok: false, text: error instanceof Error ? error.message : "请刷新并核对店铺状态" });
    } finally {
      setBusy("");
    }
  }

  return <>
    <Typography.Paragraph>先在闲管家「销售管理 → 店铺」授权闲鱼账号并开通 ERP 权益，再同步到这里。新增店铺需单独添加，已有挂牌保留原店铺。</Typography.Paragraph>
    <div className="xgj-listing-toolbar">
      <Button type="primary" loading={busy === "sync"} disabled={!!busy || !writable}
        onClick={() => void update()}>同步授权店铺</Button>
    </div>
    {shops.isPending && <Spin />}
    {shops.isError && <Alert type="error" message={shops.error.message} action={
      <Button loading={shops.isFetching} onClick={() => { setMessage(undefined); void shops.refetch(); }}>重新读取店铺</Button>
    } />}
    {shops.data && !shops.data.read_enabled && <Alert type="warning" message="当前环境未启用闲管家读取，请联系管理员。" />}
    {!shops.isError && message && <Alert type={message.ok ? "success" : "error"} showIcon message={message.text} />}
    {shops.data?.items.length === 0 && <Empty description="尚未同步店铺" />}
    {shops.data?.items.map(row => <article className="xgj-account" key={row.login}>
      <div>
        <Typography.Text strong>{row.name}</Typography.Text> {row.default && <Tag>默认店铺</Tag>}
        {row.is_pro === true && <Tag color="blue">鱼小铺</Tag>}
        {row.is_pro === false && <Tag>普通号（限1件）</Tag>}
        <div><Typography.Text type="secondary">{row.login} · {row.checked_at
          ? row.valid && row.valid_until ? "有效至 " + new Date(row.valid_until * 1000).toLocaleString("zh-CN") : "请在闲管家核对授权和 ERP 权益"
          : "沿用原配置，待同步核实"}</Typography.Text></div>
      </div>
      {!row.valid ? <Tag color="warning">授权不可用</Tag> : row.enabled ? <Tag color="success">已添加</Tag> :
        <Button disabled={!!busy || !row.authorize_id || !writable} loading={busy === row.authorize_id}
          onClick={() => row.authorize_id && void update(row.authorize_id)}>添加店铺</Button>}
    </article>)}
  </>;
}
