import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { Alert, Button, Empty, Image, Input, Pagination, Spin, Tag } from "antd";
import { listWarehouse, updateWarehouseOffer, type WarehousePn, type WarehouseSku } from "../api";
import { useAuth } from "../auth/AuthContext";
import { usePageCache } from "../cache/PageCache";
import { shopUrl, unifiedMode } from "../deployment";
import { ReturnHandoffs } from "./warehouse/ReturnHandoffs";
import { BindWarehouse, StockMovement } from "./warehouse/StockForms";
import { InlinePrice } from "./warehouse/InlinePrice";
import { OfferEditor } from "./warehouse/OfferEditor";
import { forgetPendingReceipt, readPendingReceipt, ReceiptImport } from "./warehouse/ReceiptImport";
import { HistoryDrawer, OrderDrawer } from "./warehouse/Records";
import { copyStatus, gradeLabel, message, type WarehouseSelection } from "./warehouse/stock";
import "./WarehousePage.css";

type Overlay = { kind: "bind"; item: WarehousePn } | { kind: "orders" | "receipt" | "handoffs" }
  | (WarehouseSelection & { kind: "move" | "history" | "edit" });

function Cover({ sku, label }: { sku: WarehouseSku; label: string }) {
  const [preview, setPreview] = useState(false);
  const [failed, setFailed] = useState(false);
  const images = sku.preview_images ?? [];
  const invalid = sku.preview_images && sku.image_ids.length > 0 && !images.length;
  if (!images.length || failed) {
    return <span className="wh-cover wh-note">{failed ? "加载失败" : invalid ? "选图失效" : "暂无图"}</span>;
  }
  return <>
    <button type="button" className="wh-cover" aria-label={`查看 ${label} 商品图，共 ${images.length} 张`}
      onClick={() => setPreview(true)}>
      <img src={shopUrl(images[0].url)} alt={label + " 封面"} loading="lazy" referrerPolicy="no-referrer"
        onError={() => setFailed(true)} />
    </button>
    {preview && <Image.PreviewGroup items={images.map(({ url }, index) => ({ src: shopUrl(url), alt: `${label} 图 ${index + 1}` }))}
      preview={{ visible: true, onVisibleChange: setPreview }} />}
  </>;
}

function SkuRow({ item, sku, open }: WarehouseSelection & { open: (selection: Overlay) => void }) {
  const bound = item.tracked !== null;
  const { balance } = sku;
  const grade = gradeLabel[sku.grade];
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState<WarehouseSku | null>(null);
  // PUT 的回执可能先于列表刷新到达。只合并报价，库存和文案仍由列表提供。
  const offer = saved && saved.offer_version > sku.offer_version ? {
    ...sku, price_cents: saved.price_cents, image_ids: saved.image_ids, offer_version: saved.offer_version,
  } : sku;

  async function savePrice(base: WarehouseSku, cents: number) {
    setSaving(true);
    try {
      setSaved(await updateWarehouseOffer(base.sku_id, {
        expected_version: base.offer_version, price_cents: cents, image_ids: base.image_ids,
      }));
    } finally {
      setSaving(false);
    }
  }

  const held = balance?.locations.find((l) => l.location === "HOLD")?.quantity ?? 0;
  return <section className="wh-row" aria-label={item.pn + " " + grade}>
    <div className="wh-name">
      <Cover key={sku.preview_images?.[0]?.url} sku={sku} label={item.pn + " " + grade} />
      <div>
        <div className="wh-title" title={sku.title}>
          <Tag color={sku.grade === "good" ? "success" : "warning"}>{grade}</Tag>
          {sku.title || "待补标题"}
        </div>
        <div className="wh-meta wh-note">
          <span>{copyStatus(sku.desc_status)} · {offer.image_ids.length ? `选图 ${offer.image_ids.length} 张` : "自动选图"}</span>
          <span className="wh-description" title={sku.description}>{sku.description || "待补描述"}</span>
        </div>
      </div>
    </div>
    {bound ? <dl className="wh-numbers">
      <div><dt>在手</dt><dd>{balance?.on_hand ?? "未知"}</dd></div>
      <div><dt>占用</dt><dd>{balance?.reserved ?? "未知"}</dd></div>
      <div><dt>待检</dt><dd>{balance ? held : "未知"}</dd></div>
      <div><dt>可售</dt><dd>{balance?.available ?? "未知"}</dd></div>
    </dl> : <div className="wh-original">原库存 <strong>{sku.qty_on_hand}</strong> 件</div>}
    <InlinePrice pn={item.pn} sku={offer} saving={saving} save={savePrice} />
    <div className="wh-actions">
      <Button type="text" disabled={saving} onClick={() => open({ kind: "edit", item, sku: offer })}>资料与售价</Button>
      <Button type="text" disabled={!bound} onClick={() => open({ kind: "history", item, sku })}>库存流水</Button>
      <Button disabled={!bound || !balance} onClick={() => open({ kind: "move", item, sku })}>库存操作</Button>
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
  const { user } = useAuth();
  const adminId = user?.role === "admin" ? user.id : "";
  const handoffsEnabled = unifiedMode && import.meta.env.VITE_RETURN_HANDOFFS_ENABLED === "true" && !!adminId;
  const [pendingImport, setPendingImport] = useState(() => readPendingReceipt(adminId));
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

  return <div className="wh-page">
    <div className="wh-toolbar wh-heading">
      <div className="wh-heading-left">
        <h1>库房管理</h1>
        {data?.enabled && <span className="wh-note">共 {data.total} 个 PN · 含零库存</span>}
      </div>
      <Input.Search key={search} aria-label="搜索 PN" allowClear defaultValue={search} maxLength={256}
        placeholder="搜索 PN、品牌或描述" enterButton="搜索" onSearch={(value) => {
          if (value.trim() === search && page === 1) void list.refetch();
          else setParams(value.trim() ? { q: value.trim() } : {});
        }} />
      <div className="wh-actions">
        <Button loading={list.isFetching} onClick={() => void list.refetch()}>刷新</Button>
        {handoffsEnabled && <Button onClick={() => setDialog({ kind: "handoffs" })}>维保返件</Button>}
        {adminId && data?.enabled && data.backend === "shop" && <Button type="primary" onClick={() => setDialog({ kind: "receipt" })}>
          {pendingImport ? "继续核对入库" : "批量入库"}
        </Button>}
        {data?.enabled && <Button onClick={() => setDialog({ kind: "orders" })}>订单核对</Button>}
        <Link className="wh-publish" to={search ? "/xgj-inventory?q=" + encodeURIComponent(search) : "/xgj-inventory"}>库存上架 →</Link>
      </div>
    </div>
    {receipt && <Alert type="success" message={receipt} showIcon closable onClose={() => setReceipt("")} />}
    {pendingImport && <Alert type="warning" showIcon message={"批量入库待核对 · 单号 " + pendingImport.request_id}
      description={pendingImport.draft
        ? "可在当前页重试原请求。离开前请记下单号，刷新后需重填原明细和备注。"
        : "先核对库存流水。重试时点击「继续核对入库」，重填原明细和备注。"}
      action={<Button onClick={() => {
        forgetPendingReceipt(adminId, pendingImport.request_id);
        setPendingImport(null);
      }}>已核对流水，结束本单</Button>} />}
    {list.isError && <Alert showIcon type="error" message={message(list.error)} />}
    {list.isPending && <div className="wh-loading"><Spin /></div>}
    {data && !data.enabled && <Alert type="info" showIcon message="库房管理未启用"
      description={<>当前沿用原库存流程。可前往 <Link to="/imports">导入入库</Link> 或 <Link to="/pn">商品列表</Link>。</>} />}
    {data?.enabled && <>
      {unknown && <Alert showIcon type="warning" message="部分库存暂时未知。请检查库房连接并刷新，核实后再操作。" />}
      <div className="wh-note wh-hint">移开焦点保存默认价，回车保存并跳到下一行，Esc 取消。已上架商品需另行调价。</div>
      <div className="wh-list">
        <div className="wh-columns" aria-hidden="true">
          <span>PN / 追踪方式</span>
          <div>
            <span>商品资料</span>
            <div className="wh-numbers"><span>在手</span><span>占用</span><span>待检</span><span>可售</span></div>
            <span>默认售价（元）</span>
            <span>操作</span>
          </div>
        </div>
        {data.items.map((item) => <article className="wh-item" key={item.pn_id}>
          <header>
            <Link to={`/pn/${item.pn_id}`}>{item.pn}</Link>
            {item.binding_pending ? <Tag color="warning">期初待核对</Tag>
              : <span className="wh-note">{item.tracked === null ? "未绑定" : item.tracked ? "逐件追踪 SN" : "按数量"}</span>}
            {item.tracked === null && <Button type="primary" size="small" onClick={() => setDialog({ kind: "bind", item })}>
              {item.binding_pending ? "按原单重试" : "绑定库存"}
            </Button>}
          </header>
          <div>
            {item.binding_pending && <Alert type="warning" showIcon
              message="可等后台自动核对，或使用与原单相同的管理方式、库位和 SN 重试。请勿另填期初。" />}
            {(["good", "bad"] as const).map((grade) => {
              const sku = item.skus.find((s) => s.grade === grade);
              return sku ? <SkuRow key={sku.sku_id} item={item} sku={sku} open={setDialog} />
                : <Alert key={grade} type="warning" message={gradeLabel[grade] + "资料缺失，请核查 PN。"} />;
            })}
          </div>
        </article>)}
        {!data.items.length && <Empty description="没有找到匹配的 PN" />}
      </div>
      {(page > 1 || data.total > data.page_size) && <Pagination current={page} total={data.total} pageSize={data.page_size}
        showSizeChanger={false} responsive onChange={(next) => setParams({ q: search, page: String(next) })} />}
    </>}
    {dialog?.kind === "bind" && <BindWarehouse item={dialog.item} onClose={close} onSuccess={success} />}
    {dialog?.kind === "move" && <StockMovement {...dialog} onClose={close} onSuccess={success} reload={() => reload(dialog.sku)} />}
    {dialog?.kind === "edit" && <OfferEditor {...dialog} onClose={close} reload={() => reload(dialog.sku)} />}
    {dialog?.kind === "history" && <HistoryDrawer {...dialog} onClose={close} />}
    {dialog?.kind === "orders" && <OrderDrawer onClose={close} />}
    {handoffsEnabled && <ReturnHandoffs key={adminId} open={dialog?.kind === "handoffs"} onClose={close}
      localStock={!!data?.enabled && data.backend === "shop"} />}
    {dialog?.kind === "receipt" && <ReceiptImport adminId={adminId} pending={pendingImport}
      onClose={(pending) => { setPendingImport(pending); close(); }}
      onSuccess={(result) => { setPendingImport(null); success(result); }} />}
  </div>;
}
