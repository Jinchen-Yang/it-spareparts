import { useEffect, useMemo, useState } from "react";
import { Alert, Button, Card, Checkbox, Drawer, Empty, Form, Input, Modal, Pagination, Radio, Select, Space, Spin, Tag, Typography } from "antd";
import { CloseOutlined, FilterOutlined, PlusOutlined, SearchOutlined } from "@ant-design/icons";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { createPn, getPn, listPn, type FillStatus, type PageResult, type Pn, type PnQuery } from "../api";
import ProductSearch from "../components/ProductSearch";
import { categoryLabel, shortSpecs } from "../components/productValues";
import PnStatus, { fillStatusLabels } from "../components/PnStatus";
import RequestError from "../components/RequestError";
import ImageThumbnail from "../components/ImageThumbnail";
import PnDropUpload, { type UploadActions } from "../components/PnDropUpload";
import { UploadBoundary, useUploads } from "../uploads/GlobalUploadProvider";
import { useQuery } from "@tanstack/react-query";
import { mergeProductSnapshot, prefetchProduct, rememberProduct, usePageCache } from "../cache/PageCache";
import BackgroundRefreshIndicator from "../components/BackgroundRefreshIndicator";
import { useWarehouseRole } from "../auth/AuthContext";
import "./ProductListPage.css";

type Filters = { q?: string; category?: string; fill_status?: FillStatus; missing_image?: boolean };
type DrawerFilters = Filters & { stock: "in_stock" | "all" };

export default function ProductListPage(props: { mobile?: boolean }) { return <UploadBoundary><ProductListContent {...props} /></UploadBoundary>; }

function ProductListContent({ mobile = false }: { mobile?: boolean }) {
  const warehouse = useWarehouseRole();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const grade = params.get("grade") === "bad" ? "bad" : "good";
  const stock = params.get("stock") === "all" ? "all" as const : "in_stock" as const;
  const productPath = mobile ? "/m/pn" : "/pn";
  const [form] = Form.useForm<Filters>();
  const [filterForm] = Form.useForm<DrawerFilters>();
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [createForm] = Form.useForm<{ pn_display: string }>();
  const query = useMemo<PnQuery>(() => {
    const status = params.get("fill_status");
    return {
      q: params.get("q") || undefined,
      category: params.get("category") || undefined,
      fill_status: status && Object.keys(fillStatusLabels).includes(status) ? status as FillStatus : undefined,
      missing_image: params.get("missing_image") === "true" ? true : undefined,
      stock,
      page: Math.max(1, Number.parseInt(params.get("page") || "1", 10) || 1),
      page_size: 20,
    };
  }, [params, stock]);
  const cache = usePageCache();
  const listing = useQuery({ queryKey: ["products", query], queryFn: ({ signal }) => listPn(query, signal), refetchOnMount: "always", refetchInterval: 15_000 }, cache);
  const data = listing.data, loading = listing.isPending;
  const error = listing.error?.message;
  const [creating, setCreating] = useState(false);
  const [saving, setSaving] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const { queue: uploadQueue, items: uploads } = useUploads();
  const [thumbnailWaiting, setThumbnailWaiting] = useState(false);
  const [thumbnailAttempt, setThumbnailAttempt] = useState(0);
  const pendingThumbnails = Array.from(new Set(uploads.filter((item) => item.image?.thumbnail_status === "pending" && data?.items.some((pn) => pn.id === item.pn?.id)).map((item) => item.pn?.id))).sort().join(",");
  const uploadActions: UploadActions = {
    pause: (id) => uploadQueue?.pause(id), resume: (id) => uploadQueue?.resume(id),
    retry: (id) => uploadQueue?.retry(id), cancel: (id) => uploadQueue?.cancel(id),
    remove: (id) => uploadQueue?.remove(id), previewLoaded: (id) => uploadQueue?.previewLoaded(id),
  };

  useEffect(() => uploadQueue?.subscribeRegistered((pn, result) => {
    cache.setQueriesData<PageResult<Pn>>({ queryKey: ["products"] }, (previous) => previous && ({ ...previous, items: previous.items.map((item) => item.id === pn.id ? { ...item, has_image: true, main_image: item.main_image || result.image } : item) }));
  }), [uploadQueue, cache]);

  useEffect(() => {
    setThumbnailWaiting(false);
    if (!pendingThumbnails) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let rounds = 0;
    async function refresh() {
      if (document.hidden) { timer = setTimeout(() => void refresh(), 5_000); return; }
      rounds += 1;
      for (const id of pendingThumbnails.split(",")) {
        if (controller.signal.aborted) return;
        try {
          const pn = await getPn(id, controller.signal);
          if (!controller.signal.aborted) {
            uploadQueue?.refreshImages(id, pn.images || []);
            cache.setQueriesData<PageResult<Pn>>({ queryKey: ["products"] }, (previous) => previous && ({ ...previous, items: previous.items.map((item) => item.id === id ? mergeProductSnapshot(item, pn) : item) }));
          }
        } catch { /* 原图已成功归档，查询暂时失败时等待缩略图，不重新读取原图。 */ }
      }
      if (!controller.signal.aborted) {
        if (rounds < 12) timer = setTimeout(() => void refresh(), 5_000);
        else setThumbnailWaiting(true);
      }
    }
    timer = setTimeout(() => void refresh(), 3_000);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [pendingThumbnails, thumbnailAttempt, uploadQueue, cache]);

  useEffect(() => {
    const currentQuery = form.getFieldValue("q") as string | undefined;
    form.setFieldsValue({ q: currentQuery?.trim() === (query.q || "") ? currentQuery : query.q || "", category: query.category || "", fill_status: query.fill_status, missing_image: !!query.missing_image });
  }, [form, query.q, query.category, query.fill_status, query.missing_image]);


  function search(values: Filters, selectedStock = stock) {
    const next = new URLSearchParams();
    if (mobile) next.set("grade", grade);
    if (values.q?.trim()) next.set("q", values.q.trim());
    if (values.category?.trim()) next.set("category", values.category.trim());
    if (values.fill_status) next.set("fill_status", values.fill_status);
    if (values.missing_image) next.set("missing_image", "true");
    if (selectedStock === "all") next.set("stock", "all");
    setParams(next);
  }

  function resetFilters() {
    form.resetFields();
    if (mobile) filterForm.resetFields();
    setParams(mobile ? { grade } : {});
    setFiltersOpen(false);
  }

  const activeFilters = [
    { key: "category", label: `品类：${query.category}`, active: !!query.category },
    { key: "fill_status", label: `补全状态：${query.fill_status ? fillStatusLabels[query.fill_status] : ""}`, active: !!query.fill_status },
    { key: "missing_image", label: "仅看缺图", active: !!query.missing_image },
    { key: "stock", label: "库存：全部", active: stock === "all" },
  ].filter((filter) => filter.active);

  function removeFilter(key: string) {
    const next = new URLSearchParams(params);
    next.delete(key);
    next.delete("page");
    setParams(next);
  }

  async function submitPn(values: { pn_display: string }) {
    setSaving(true);
    setCreateError(null);
    try {
      const pn = await createPn(values.pn_display.trim());
      rememberProduct(cache, pn);
      setCreating(false);
      createForm.resetFields();
      navigate(`${productPath}/${pn.id}${mobile ? `?grade=${grade}` : ""}`);
    } catch (reason) {
      setCreateError(reason instanceof Error ? reason.message : "新建失败，请重试");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-labelledby="product-list-heading" className={`product-catalog${mobile ? " mobile-catalog" : ""}`}>
      <div className="page-header">
        <div>
          <h1 id="product-list-heading">商品列表</h1>
          <p className="sub">{warehouse ? <>库存显示上次同步的在手数，含待检和占用。{warehouse === "admin" && <Link to="/warehouse">查看实时库存</Link>}</> : mobile ? "按好件、坏件浏览商品，打开详情保存图片和复制描述。" : "照片拖到对应 PN 即可上传；好件与坏件分别记录库存和描述。"}</p>
        </div>
        <Button type="primary" icon={<PlusOutlined aria-hidden="true" />} onClick={() => { setCreateError(null); setCreating(true); }}>新建 PN</Button>
      </div>
      {mobile ? <div className="mobile-product-search">
        <Form form={form} onFinish={(values) => search({ ...query, ...values })}>
          <Form.Item name="q" noStyle><ProductSearch label="搜索商品" onSearch={(q) => search({ ...query, q })} onSelect={(pn) => navigate(`${productPath}/${pn.id}?grade=${grade}`)} /></Form.Item>
        </Form>
        <Button icon={<FilterOutlined aria-hidden="true" />} onClick={() => { filterForm.setFieldsValue({ category: query.category || "", fill_status: query.fill_status, missing_image: !!query.missing_image, stock }); setFiltersOpen(true); }} aria-label={`筛选（已选 ${activeFilters.length} 项）`} className="mobile-filter-button">筛选{activeFilters.length > 0 && <span className="mobile-filter-count">{activeFilters.length}</span>}</Button>
      </div> : <Card className="filter-card">
        <Form form={form} layout="vertical" onFinish={search} className="product-filters">
          <Form.Item name="q" label="搜索商品"><ProductSearch onSearch={(q) => search({ ...form.getFieldsValue(), q })} onSelect={(pn) => navigate(`${productPath}/${pn.id}${mobile ? `?grade=${grade}` : ""}`)} /></Form.Item>
          <Form.Item name="category" label="品类"><Input allowClear placeholder="输入大类名称" /></Form.Item>
          <Form.Item name="fill_status" label="补全状态"><Select allowClear placeholder="全部状态" options={Object.entries(fillStatusLabels).map(([value, label]) => ({ value, label }))} /></Form.Item>
          <Form.Item name="missing_image" valuePropName="checked" className="filter-checkbox"><Checkbox>仅看缺图</Checkbox></Form.Item>
          <Form.Item label="库存范围" className="filter-stock-scope"><Radio.Group value={stock} onChange={(event) => { const next = new URLSearchParams(params); next.delete("page"); if (event.target.value === "all") next.set("stock", "all"); else next.delete("stock"); setParams(next); }}><Radio.Button value="in_stock">有库存</Radio.Button><Radio.Button value="all">全部</Radio.Button></Radio.Group></Form.Item>
          <Form.Item className="filter-actions"><Space><Button htmlType="submit" type="primary" icon={<SearchOutlined aria-hidden="true" />}>查询</Button><Button onClick={resetFilters}>重置</Button></Space></Form.Item>
        </Form>
      </Card>}
      {mobile && <Drawer title="筛选商品" placement="bottom" height="auto" open={filtersOpen} onClose={() => setFiltersOpen(false)} forceRender rootClassName="mobile-product-filter-drawer" styles={{ body: { maxHeight: "min(65dvh, calc(100dvh - 160px))", overflowY: "auto" } }}
        footer={<div className="mobile-product-filter-actions"><Button onClick={resetFilters}>重置</Button><Button type="primary" htmlType="submit" form="mobile-product-filters">应用筛选</Button></div>}>
        <Form form={filterForm} name="mobile-product-filters" layout="vertical" onFinish={(values) => { search({ ...values, q: query.q }, values.stock); setFiltersOpen(false); }}>
          <Form.Item name="category" label="品类"><Input allowClear placeholder="输入大类名称" /></Form.Item>
          <Form.Item name="fill_status" label="补全状态"><Select allowClear placeholder="全部状态" options={Object.entries(fillStatusLabels).map(([value, label]) => ({ value, label }))} /></Form.Item>
          <Form.Item name="missing_image" valuePropName="checked"><Checkbox>仅看缺图</Checkbox></Form.Item>
          <Form.Item name="stock" label="库存范围"><Radio.Group><Radio.Button value="in_stock">有库存</Radio.Button><Radio.Button value="all">全部</Radio.Button></Radio.Group></Form.Item>
        </Form>
      </Drawer>}
      {mobile && activeFilters.length > 0 && <div className="mobile-active-filters" role="group" aria-label="已选筛选条件">
        {activeFilters.map(({ key, label }) => <Tag key={key} closable closeIcon={<button type="button" aria-label={`移除${label}`}><CloseOutlined aria-hidden="true" /></button>} onClose={(event) => { event.preventDefault(); removeFilter(key); }}><span>{label}</span></Tag>)}
      </div>}
      <div className="pn-upload-guidance"><span>JPEG、PNG、WebP · 单张不超过 20 MB · 每次最多 10 张，可分次追加</span>{!mobile && <Link to="/upload">混合文件按名称归类</Link>}</div>
      {thumbnailWaiting && <Alert className="form-alert" type="info" showIcon message="图片已经归档，部分缩略图仍在处理中。" action={<Button size="small" onClick={() => setThumbnailAttempt((value) => value + 1)}>刷新缩略图状态</Button>} />}
      {error && <RequestError message={error} onRetry={() => void listing.refetch()} />}
      <div aria-busy={loading} className="product-results">
        {(mobile || (!loading && data)) && <div className="list-summary"><Typography.Text type="secondary" className="list-summary-count">{!loading && data ? stock === "all" ? <>共 {data.total} 个 PN · 含零库存</> : <>共 {data.total} 个有库存 PN</> : null}</Typography.Text>{!loading && data && <BackgroundRefreshIndicator active={listing.isFetching} />}{mobile && <Radio.Group size="small" aria-label="商品好坏件视图" value={grade} onChange={(event) => { const next = new URLSearchParams(params); next.set("grade", event.target.value); setParams(next); }}><Radio.Button value="good">好件</Radio.Button><Radio.Button value="bad">坏件</Radio.Button></Radio.Group>}</div>}
        {loading && <div className="loading-panel" role="status"><Spin /><span>正在加载商品…</span></div>}
        {!loading && data && (
          <>
            {data.items.length === 0 ? (
              <Card><Empty description={query.q || query.category || query.fill_status || query.missing_image
                ? (stock === "in_stock" ? "没有符合筛选条件的商品；当前仅看有库存，可切换「全部」查找零库存商品" : "没有符合筛选条件的商品")
                : stock === "all" ? "暂无 PN，点击「新建 PN」开始建档" : "暂无有库存 PN，可切换「全部」查看零库存商品"} /></Card>
            ) : (
              <div className="product-list" aria-label="商品列表结果">
                {!mobile && <div className="product-list-columns" aria-hidden="true"><span>商品 PN / 描述</span><span>品类</span><span>补全状态</span><span>好件库存</span><span>坏件库存</span></div>}
                <ul>
                  {data.items.map((pn) => (
                    <PnDropUpload key={pn.id} pn={pn} enabled={pn.catalog_active !== false} mobile={mobile} items={uploads.filter((item) => item.pn?.id === pn.id).slice(-10)} actions={uploadActions} add={(target, files) => uploadQueue?.add(target, files)}>
                      <div className="product-row">
                        <div className="product-identity"><div className="product-thumbnail"><ImageThumbnail image={pn.main_image} alt={`${pn.pn_display} 通用主图`} emptyLabel={pn.has_image ? "暂无通用图" : "暂无图片"} /></div><div className="product-identity-text"><Link to={`${productPath}/${pn.id}${mobile ? `?grade=${grade}` : ""}`} className="pn-text" onMouseEnter={() => prefetchProduct(cache, pn.id)} onFocus={() => prefetchProduct(cache, pn.id)} aria-label={`查看 ${pn.pn_display}`} draggable={false}><strong>{pn.pn_display}</strong></Link><span className="product-summary">{pn.display_summary || pn.summary || "描述待补充"}</span><span>{[pn.brand || "品牌待填", shortSpecs(pn.specs)].filter(Boolean).join(" · ")}</span>{!!pn.ordered_pns?.length && <span className="product-ordered-pns">下单 PN：{pn.ordered_pns.join("、")}</span>}{!!pn.matched_ordered_pns?.length && <span>匹配下单 PN：{pn.matched_ordered_pns.join("、")}</span>}</div></div>
                        <span className="product-category">{[pn.category_major, pn.category_minor].map(categoryLabel).filter(Boolean).join(" / ") || "品类待填"}</span>
                        <div className="product-tags"><PnStatus status={pn.fill_status} />{!pn.has_image && <Tag>缺图</Tag>}</div>
                        {(!mobile || grade === "good") && <div className="product-quantity"><span className="mobile-label">好件库存</span><strong>{pn.skus.find((sku) => sku.grade === "good")?.qty_on_hand ?? 0}</strong></div>}
                        {(!mobile || grade === "bad") && <div className="product-quantity"><span className="mobile-label">坏件库存</span><strong>{pn.skus.find((sku) => sku.grade === "bad")?.qty_on_hand ?? 0}</strong></div>}
                      </div>
                    </PnDropUpload>
                  ))}
                </ul>
              </div>
            )}
            {data.total > 0 && <Pagination className="list-pagination" current={query.page} pageSize={20} total={data.total} showSizeChanger={false} onChange={(page) => { const next = new URLSearchParams(params); next.set("page", String(page)); setParams(next); }} />}
          </>
        )}
      </div>
      <Modal title="新建 PN" open={creating} onCancel={() => { setCreating(false); createForm.resetFields(); }} footer={null} destroyOnHidden closable={!saving} maskClosable={!saving}>
        <Typography.Paragraph type="secondary">请确认 PN 编号。新建后标记为「待填」，好件与坏件的初始库存均为 0。</Typography.Paragraph>
        {createError && <Alert type="error" showIcon message={createError} className="form-alert" />}
        <Form form={createForm} preserve={false} layout="vertical" onFinish={submitPn}>
          <Form.Item name="pn_display" label="PN 编号" rules={[{ required: true, whitespace: true, message: "请输入 PN 编号" }, { max: 256, message: "PN 最多 256 个字符" }]}><Input autoFocus maxLength={256} placeholder="按标签输入完整 PN" /></Form.Item>
          <div className="modal-actions"><Button disabled={saving} onClick={() => { setCreating(false); createForm.resetFields(); }}>取消</Button><Button type="primary" htmlType="submit" loading={saving}>确认新建</Button></div>
        </Form>
      </Modal>
    </section>
  );
}
