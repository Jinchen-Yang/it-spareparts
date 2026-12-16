import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { Alert, Button, Card, Empty, Input, Pagination, Spin, Tag } from "antd";
import { listWarehouse, type WarehousePn, type WarehouseSku } from "../api";
import { usePageCache } from "../cache/PageCache";
import { BindWarehouse, StockMovement } from "./warehouse/StockForms";
import { OfferEditor } from "./warehouse/OfferEditor";
import { HistoryDrawer, OrderDrawer } from "./warehouse/Records";
import { copyStatus, gradeLabel, message, money, type WarehouseSelection } from "./warehouse/stock";
import "./WarehousePage.css";

type Overlay = { kind: "bind"; item: WarehousePn } | { kind: "orders" }
  | (WarehouseSelection & { kind: "move" | "history" | "edit" });

function SkuRow({ item, sku, open }: WarehouseSelection & { open: (selection: Overlay) => void }) {
  const bound = item.tracked !== null;
  const { balance } = sku;
  const grade = gradeLabel[sku.grade];
  return <section className="wh-row" aria-label={item.pn + " " + grade}>
    <div className="wh-name">
      <Tag color={sku.grade === "good" ? "success" : "warning"}>{grade}</Tag>
      <div>
        <div>{sku.title || "待补标题"}</div>
        <div className="wh-description">{sku.description || "待补描述"}</div>
        <span className="wh-note">{copyStatus(sku.desc_status)} · {sku.image_ids.length ? `选图 ${sku.image_ids.length} 张` : "自动选图"}</span>
      </div>
    </div>
    {bound ? <dl className="wh-numbers">
      <div><dt>在手</dt><dd>{balance?.on_hand ?? "未知"}</dd></div>
      <div><dt>占用</dt><dd>{balance?.reserved ?? "未知"}</dd></div>
      <div><dt>可售</dt><dd>{balance?.available ?? "未知"}</dd></div>
    </dl> : <div className="wh-original">原库存 <strong>{sku.qty_on_hand}</strong> 件</div>}
    <div className="wh-price">{sku.price_cents === null ? "未定价" : "¥" + money(sku.price_cents)}</div>
    <div className="wh-actions">
      <Button onClick={() => open({ kind: "edit", item, sku })}>资料与售价</Button>
      <Button disabled={!bound} onClick={() => open({ kind: "history", item, sku })}>库存流水</Button>
      <Button disabled={!bound || !balance} type="primary" onClick={() => open({ kind: "move", item, sku })}>库存操作</Button>
    </div>
  </section>;
}

export default function WarehousePage() {
  const [params, setParams] = useSearchParams();
  const search = (params.get("q") ?? "").slice(0, 256);
  const rawPage = Number(params.get("page"));
  const page = Number.isInteger(rawPage) && rawPage > 0 && rawPage <= 10_000_000 ? rawPage : 1;
  const [dialog, setDialog] = useState<Overlay | null>(null);
  const [receipt, setReceipt] = useState("");
  const list = useQuery({
    queryKey: ["warehouse", search, page],
    queryFn: ({ signal }) => listWarehouse(search, page, signal),
    gcTime: 0, refetchOnMount: "always", refetchInterval: 30_000,
  }, usePageCache());
  const data = list.isError ? undefined : list.data;
  const unknown = data?.items.some((item) => item.tracked !== null && item.skus.some((sku) => !sku.balance));
  const close = () => setDialog(null);
  const success = (result: string) => { setReceipt(result); close(); };

  async function reload(sku: WarehouseSku) {
    const fresh = await list.refetch({ throwOnError: true });
    const found = fresh.data?.items.flatMap((pn) => pn.skus).find((s) => s.sku_id === sku.sku_id);
    if (!found || !fresh.data?.enabled) throw new Error("当前列表找不到此商品，请关闭后重新搜索。");
    return found;
  }

  return <Card title="库房管理" className="wh-page">
    <div className="wh-toolbar">
      <Input.Search key={search} aria-label="搜索 PN" allowClear defaultValue={search} maxLength={256}
        placeholder="搜索 PN、品牌或描述" enterButton="搜索" onSearch={(value) => {
          if (value.trim() === search && page === 1) void list.refetch();
          else setParams(value.trim() ? { q: value.trim() } : {});
        }} />
      <div className="wh-actions">
        <Button loading={list.isFetching} onClick={() => void list.refetch()}>刷新</Button>
        {data?.enabled && <Button onClick={() => setDialog({ kind: "orders" })}>订单核对</Button>}
        <Link to={search ? "/xgj-inventory?q=" + encodeURIComponent(search) : "/xgj-inventory"}>库存上架 →</Link>
      </div>
    </div>
    {receipt && <Alert type="success" message={receipt} showIcon closable onClose={() => setReceipt("")} />}
    {list.isError && <Alert showIcon type="error" message={message(list.error)} />}
    {list.isPending && <div className="wh-loading"><Spin /></div>}
    {data && !data.enabled && <Alert type="info" showIcon message="库房管理未启用"
      description={<>当前沿用原库存流程。可前往 <Link to="/imports">导入入库</Link> 或 <Link to="/pn">商品列表</Link>。</>} />}
    {data?.enabled && <>
      {unknown && <Alert showIcon type="warning" message="部分库存暂时未知。请检查库房连接并刷新，核实后再操作。" />}
      <div className="wh-toolbar wh-note">
        <span>共 {data.total} 个 PN · 含零库存</span>
        <span>可售数量已扣除订单占用和 HOLD 待检件</span>
      </div>
      {data.items.map((item) => <article className="wh-item" key={item.pn_id}>
        <header className="wh-toolbar">
          <div className="wh-actions">
            <Link to={`/pn/${item.pn_id}`}>{item.pn}</Link>
            {item.binding_pending ? <Tag color="warning">期初待核对</Tag>
              : <Tag>{item.tracked === null ? "未绑定" : item.tracked ? "逐件追踪 SN" : "按数量"}</Tag>}
          </div>
          {item.tracked === null && <Button type="primary" onClick={() => setDialog({ kind: "bind", item })}>
            {item.binding_pending ? "按原单重试" : "绑定库存"}
          </Button>}
        </header>
        {item.binding_pending && <Alert type="warning" showIcon
          message="可等后台自动核对，或使用与原单相同的管理方式、库位和 SN 重试。请勿另填期初。" />}
        {(["good", "bad"] as const).map((grade) => {
          const sku = item.skus.find((s) => s.grade === grade);
          return sku ? <SkuRow key={sku.sku_id} item={item} sku={sku} open={setDialog} />
            : <Alert key={grade} type="warning" message={gradeLabel[grade] + "资料缺失，请核查 PN。"} />;
        })}
      </article>)}
      {!data.items.length && <Empty description="没有找到匹配的 PN" />}
      {(page > 1 || data.total > data.page_size) && <Pagination current={page} total={data.total} pageSize={data.page_size}
        showSizeChanger={false} responsive onChange={(next) => setParams({ q: search, page: String(next) })} />}
    </>}
    {dialog?.kind === "bind" && <BindWarehouse item={dialog.item} onClose={close} onSuccess={success} />}
    {dialog?.kind === "move" && <StockMovement {...dialog} onClose={close} onSuccess={success} reload={() => reload(dialog.sku)} />}
    {dialog?.kind === "edit" && <OfferEditor {...dialog} onClose={close} reload={() => reload(dialog.sku)} />}
    {dialog?.kind === "history" && <HistoryDrawer {...dialog} onClose={close} />}
    {dialog?.kind === "orders" && <OrderDrawer onClose={close} />}
  </Card>;
}
