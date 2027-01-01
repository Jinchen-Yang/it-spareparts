import { useState } from "react";
import { useQuery, type QueryClient } from "@tanstack/react-query";
import { Alert, Button, Checkbox, Select, Tag, Typography } from "antd";
import { getXgjBatch, listXgjBatches, type ShopOption, type XgjBatch } from "../api/xgj-listings";
import { shopName } from "./xgjInventory/shopName";

type BatchRow = XgjBatch["items"][number];
const status = {
  queued: { label: "已排队", color: "blue" },
  running: { label: "执行中", color: "processing" },
  done: { label: "已完成", color: "green" },
  failed: { label: "执行失败", color: "red" },
  rejected: { label: "未提交", color: "red" },
  needs_review: { label: "待核对", color: "orange" },
};

function needsAttention(row: BatchRow) {
  return row.status === "failed" || row.status === "rejected" || row.status === "needs_review";
}

function label(batch: XgjBatch) {
  const date = new Date(batch.created_at).toLocaleString("zh-CN", {
    timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
  });
  return `${date} · ${batch.items.length} 项 · ${batch.request_id.slice(0, 8)}`;
}

export default function XgjBatchHistory({ active, cache, receipt, shops, busy, locate }: {
  shops: ShopOption[];
  active: boolean;
  cache: QueryClient;
  receipt?: XgjBatch;
  busy: boolean;
  locate: (pn: string) => void;
}) {
  const [requestId, setRequestId] = useState(receipt?.request_id);
  const [exceptionOnly, setExceptionOnly] = useState(false);
  const [expanded, setExpanded] = useState(!!receipt);
  const history = useQuery({
    queryKey: ["xgj-batches"],
    queryFn: ({ signal }) => listXgjBatches(signal),
    enabled: active,
    refetchOnMount: "always",
    retry: false,
  }, cache);
  const latest = history.data?.items ?? [];
  const batches = receipt && !latest.some((batch) => batch.request_id === receipt.request_id)
    ? [receipt, ...latest] : latest;
  const fallback = batches.find((batch) => batch.request_id === requestId) ?? batches[0];
  const id = fallback?.request_id;
  const detail = useQuery({
    queryKey: ["xgj-batch", id],
    queryFn: ({ signal }) => getXgjBatch(id!, signal),
    enabled: active && !!id,
    refetchOnMount: "always",
    refetchInterval: (query) => (query.state.data ?? fallback)?.items.some((row) =>
      row.status === "queued" || row.status === "running") ? 4_000 : false,
    retry: false,
  }, cache);
  const batch = detail.data ?? fallback;
  if (!batch) return history.isError ? <Alert showIcon type="warning" message="未能读取最近批次"
    action={<Button size="small" onClick={() => { void history.refetch(); }}>重试</Button>} /> : null;

  const exceptions = batch.items.filter(needsAttention);
  const finished = batch.items.filter((row) => row.status === "done").length;
  const pending = batch.items.length - finished - exceptions.length;
  const showOnlyExceptions = exceptionOnly && exceptions.length > 0;
  return (
    <section className="xgj-batch-history" aria-label="最近批次">
      <div className="xgj-batch-head">
        <strong>我的批次</strong>
        <Select aria-label="选择上架批次" value={batch.request_id}
          options={batches.map((item) => ({ value: item.request_id, label: label(item) }))}
          onChange={(key) => { setRequestId(key); setExpanded(true); setExceptionOnly(false); }} />
        <Button size="small" loading={detail.isFetching || history.isFetching}
          onClick={() => { void detail.refetch(); void history.refetch(); }}>刷新结果</Button>
      </div>
      <div className="xgj-batch-summary" role="status">
        <span>已完成 <strong>{finished}</strong></span>
        <span>处理中 <strong>{pending}</strong></span>
        <span className={exceptions.length ? "xgj-batch-warning" : undefined}>需处理 <strong>{exceptions.length}</strong></span>
        <Button type="link" size="small" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          {expanded ? "收起明细" : "查看明细"}
        </Button>
      </div>
      {(detail.isError || history.isError) && <Typography.Text type="warning">批次更新失败，当前显示上次结果。请刷新核对。</Typography.Text>}
      {expanded && <>
        <div className="xgj-batch-head">
          <Typography.Text type="secondary" copyable={{ text: batch.request_id }}>批次号 {batch.request_id}</Typography.Text>
          {exceptions.length > 0 && <Checkbox checked={showOnlyExceptions}
            onChange={(event) => setExceptionOnly(event.target.checked)}>仅看需处理</Checkbox>}
        </div>
        <ul className="xgj-batch-items">
          {(showOnlyExceptions ? exceptions : batch.items).map((row, index) => {
            const name = row.action === "publish" ? "上架" : "下架";
            const result = row.status === "done" ? (row.action === "publish" ? "已在售" : "已下架") :
              row.status === "running" && row.awaiting_readback ? "待回读" : status[row.status].label;
            return <li key={`${row.sku_id}:${row.shop ?? ""}:${index}`}>
              <div>
                {row.pn ?? row.sku_id} {row.quality === "good" ? "好件" : row.quality === "bad" ? "坏件" : ""}
                {row.shop && <Tag>{shopName(shops, row.shop)}</Tag>}
                {row.pn && needsAttention(row) && <Button type="link" size="small" disabled={busy}
                  onClick={() => { setExpanded(false); locate(row.pn!); }}>查找商品</Button>}
              </div>
              <span>{name}</span>
              <Tag color={status[row.status].color}>{result}</Tag>
              {row.error && <Typography.Text type="danger">{row.error}</Typography.Text>}
            </li>;
          })}
        </ul>
        {batch.items.some((row) => row.status === "needs_review") &&
          <Typography.Text type="warning">请先在店铺核实待核对的商品，避免重复发布。</Typography.Text>}
      </>}
    </section>
  );
}
