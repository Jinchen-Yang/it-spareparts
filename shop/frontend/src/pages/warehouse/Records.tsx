import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Checkbox, Drawer, Empty, Pagination, Spin, Tag } from "antd";
import { listWarehouseOrders, retryWarehouseOrder, warehouseHistory, type StockHistory } from "../../api";
import { usePageCache } from "../../cache/PageCache";
import { dateLabel, gradeLabel, historyLabels, message, type WarehouseSelection } from "./stock";

function actionLabel(row: StockHistory) {
  if (row.action === "regrade") return row.from_sku_id ? "改判转入" : "改判转出";
  if (row.action === "count") return "库位实盘";
  return historyLabels[row.action] ?? row.action;
}

export function HistoryDrawer({ item, sku, onClose }: WarehouseSelection & { onClose: () => void }) {
  const history = useQuery({
    queryKey: ["warehouse", "history", sku.sku_id],
    queryFn: ({ signal }) => warehouseHistory(sku.sku_id, signal), gcTime: 0,
  }, usePageCache());

  return <Drawer title={`${item.pn} · ${gradeLabel[sku.grade]}流水`} width={512} open onClose={onClose}>
    <div className="wh-form">
      <div className="wh-toolbar">
        <span className="wh-note">最近 50 笔 · 北京时间</span>
        <Button loading={history.isFetching} onClick={() => void history.refetch()}>刷新流水</Button>
      </div>
      {history.isPending && <Spin />}
      {history.isError && <Alert type="error" message={message(history.error)} />}
      {history.data?.items.length === 0 && <Empty description="暂无库存流水" />}
      {history.data?.items.map((row, index) => <article className="wh-block" key={row.movement_id ?? row.request_id + "/" + index}>
        <div className="wh-toolbar">
          <strong>{actionLabel(row)} {row.quantity} 件</strong>
          <span>在手 {row.before ?? "未知"} → {row.after ?? "未知"} 件</span>
        </div>
        {row.location && <div>库位 {row.location}{row.destination && " → " + row.destination}</div>}
        <div>{row.notes}</div>
        {row.reservation_id && <div>占用编号 {row.reservation_id}</div>}
        {row.serials.length > 0 && <details><summary>查看 {row.serials.length} 个 SN</summary>{row.serials.join("、")}</details>}
        <div className="wh-note">{dateLabel(row.created_at)} · {row.actor}<br />单号 {row.request_id}</div>
      </article>)}
    </div>
  </Drawer>;
}

const syncLabels = { pending: "处理中", done: "已同步", review: "需核对", ignored: "已忽略" };
const stockLabels = { none: "未占用", reserved: "已占用", shipped: "已出库", cancelled: "已取消" };
const orderLabels: Record<number, string> = {
  11: "待付款", 12: "待发货", 21: "已发货", 22: "已完成", 23: "已退款", 24: "已关闭",
};

const refundLabels: Record<number, string> = {
  1: "退款待商家处理", 2: "待买家退货", 3: "待商家收货", 4: "退款关闭",
  5: "退款成功", 6: "已拒绝退款", 8: "待确认退货地址",
};

function money(cents?: number | null) {
  return cents == null ? "未提供" : "¥" + (cents / 100).toFixed(2);
}

export function OrderDrawer({ onClose }: { onClose: () => void }) {
  return <Drawer open title="闲管家订单核对" onClose={onClose} width={520}>
    <OrderRecords />
  </Drawer>;
}

export function OrderRecords({ sales = false }: { sales?: boolean }) {
  const [sold, setSold] = useState(sales);
  const [page, setPage] = useState(1);
  const [review, setReview] = useState(false);
  const [busy, setBusy] = useState("");
  const [status, setStatus] = useState({ error: false, text: "" });
  const orders = useQuery({
    queryKey: ["warehouse-orders", page, review, sold],
    queryFn: ({ signal }) => listWarehouseOrders(page, review, signal, sold),
    refetchInterval: 30_000, gcTime: 0,
  }, usePageCache());
  const data = orders.data;

  async function retry(order: string, shop?: string) {
    if (busy) return;
    setBusy(order);
    try {
      await retryWarehouseOrder(order, shop);
      setStatus({ error: false, text: order + " 已提交重新同步，请稍后刷新核实处理结果。" });
    } catch (e) { setStatus({ error: true, text: message(e) }); }
    finally { setBusy(""); }
  }

  return <div className="wh-form">
      <div className="wh-toolbar">
        <Checkbox checked={sold} onChange={(e) => { setPage(1); setSold(e.target.checked); }}>仅看已售订单</Checkbox>
        <Checkbox checked={review} onChange={(e) => { setPage(1); setReview(e.target.checked); }}>仅显示需核对的订单</Checkbox>
        <Button loading={orders.isFetching} onClick={() => void orders.refetch()}>刷新订单</Button>
      </div>
      {orders.isError && <Alert type="error" message={message(orders.error)} />}
      {orders.isPending && <Spin />}
      {status.text && <Alert type={status.error ? "error" : "success"} message={status.text} />}
      {data && !data.enabled && <Alert type="info" message="闲管家订单同步未启用。" />}
      {data?.enabled && <>
        <div className="wh-note">库存不足时请先核实实物和订单，再重试。退款不会自动补库存，退回实物请先登记到 HOLD 待检库位。</div>
        <div className="wh-note">共 {data.total} 单 · {data.cursor ? "已查询至 " + dateLabel(data.cursor * 1000) : "暂无查询进度"}</div>
        {data.items.length === 0 && <Empty description={review ? "暂无需核对的订单" : "暂无订单"} />}
        {data.items.map((row) => <article className="wh-block" key={row.shop + "/" + row.order_no}>
          <div className="wh-toolbar">
            {row.pn && <strong>{row.pn}</strong>}
            {row.grade && <Tag>{gradeLabel[row.grade]}</Tag>}
            {row.shop && <span>{row.shop}</span>}
            <strong>{row.order_no}</strong>
            <Tag color={row.sync_status === "review" ? "warning" : "default"}>{syncLabels[row.sync_status]}</Tag>
          </div>
          <div>{row.order_status === null ? "订单状态未知" : orderLabels[row.order_status] ?? "订单状态 " + row.order_status}
            {row.refund_status != null && row.refund_status > 0 && " · " + (refundLabels[row.refund_status] ?? "退款状态码 " + row.refund_status)}
            {" · "}{stockLabels[row.stock_status]}{row.quantity !== null && ` · ${row.quantity} 件`}</div>
          <div className="wh-toolbar">
            <strong>成交单价 {money(row.unit_price_cents)}</strong>
            <span>实付 {money(row.paid_cents)}</span>
            <span>运费 {money(row.express_cents)}</span>
            {row.total_cents != null && <span>订单总额 {money(row.total_cents)}</span>}
            {!!row.refund_cents && <span>已退 {money(row.refund_cents)}</span>}
          </div>
          {!!row.paid_at && <div className="wh-note">支付时间 {dateLabel(row.paid_at * 1000)}</div>}
          {row.sku_id && <div className="wh-note">SKU {row.sku_id}</div>}
          {row.reason && <div>{row.reason}</div>}
          <div className="wh-toolbar">
            <span className="wh-note">{dateLabel(row.updated_at)}</span>
            {row.sync_status === "review" && <Button disabled={!!busy || orders.isError} loading={busy === row.order_no}
              onClick={() => void retry(row.order_no, row.shop)}>重新同步</Button>}
          </div>
        </article>)}
        {(data.total > data.page_size || page > 1) && <Pagination size="small" showSizeChanger={false}
          current={page} total={data.total} onChange={setPage} pageSize={data.page_size} />}
      </>}
    </div>;
}
