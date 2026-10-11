import { useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Empty, Input, Space, Typography } from "antd";
import { listPn, type Pn } from "../api";

export default function PnMergePicker({ label, value, excludeId, disabled, onChange }: { label: string; value: Pn | null; excludeId?: string; disabled: boolean; onChange: (pn: Pn | null) => void }) {
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<Pn[]>([]);
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [searching, setSearching] = useState(false);
  const [searched, setSearched] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  async function search(nextPage = 1) {
    controller.current?.abort(); const request = new AbortController(); controller.current = request;
    setSearching(true); setError(null); setSearched(false); setItems([]);
    try {
      const result = await listPn({ q: query.trim(), page: nextPage, page_size: 10 }, request.signal);
      if (!request.signal.aborted) { setItems(result.items); setPage(nextPage); setTotal(result.total); setSearched(true); }
    } catch (reason) { if (!request.signal.aborted) setError(reason instanceof Error ? reason.message : "搜索失败，请重试。"); }
    finally { if (!request.signal.aborted) setSearching(false); }
  }
  return <Card title={label} className="merge-picker">
    {value ? <><Typography.Title level={3} className="section-title pn-text">{value.pn_display}</Typography.Title><p>{value.brand || "品牌待填"}</p><p>好件 {value.skus.find((sku) => sku.grade === "good")?.qty_on_hand ?? 0} 件 · 坏件 {value.skus.find((sku) => sku.grade === "bad")?.qty_on_hand ?? 0} 件</p><Button disabled={disabled} onClick={() => { controller.current?.abort(); setSearching(false); setItems([]); setSearched(false); onChange(null); }}>重新选择{label}</Button></> : <>
      <form onSubmit={(event) => { event.preventDefault(); if (!disabled && !searching) void search(); }} className="merge-search"><Input aria-label={`搜索${label}`} value={query} disabled={disabled || searching} onChange={(event) => { controller.current?.abort(); setQuery(event.target.value); setItems([]); setSearched(false); setPage(1); setTotal(0); }} placeholder="输入 PN 或品牌" /><Button htmlType="submit" loading={searching} disabled={disabled}>搜索</Button></form>
      {error && <Alert className="form-alert" type="error" message={error} />}
      {items.length > 0 && <ul className="merge-pn-results">{items.map((pn) => <li key={pn.id}><div><strong className="pn-text">{pn.pn_display}</strong><span>{pn.brand || "品牌待填"}</span></div><Button disabled={disabled || pn.id === excludeId} onClick={() => { controller.current?.abort(); onChange(pn); }}>{pn.id === excludeId ? "已在另一侧选择" : `选择 ${pn.pn_display}`}</Button></li>)}</ul>}
      {searched && !items.length && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有找到 PN，请换个关键词" />}
      {searched && total > 10 && <Space><Button disabled={disabled || searching || page === 1} onClick={() => void search(page - 1)}>上一页</Button><span>第 {page} 页，共 {total} 个 PN</span><Button disabled={disabled || searching || page * 10 >= total} onClick={() => void search(page + 1)}>下一页</Button></Space>}
    </>}
  </Card>;
}
