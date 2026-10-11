import { useEffect, useMemo, useRef, useState } from "react";
import { Alert, Button, Card, Checkbox, Empty, Form, Input, Modal, Pagination, Radio, Select, Space, Spin, Tag, Typography } from "antd";
import { PlusOutlined, SearchOutlined } from "@ant-design/icons";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { createPn, getPn, listPn, type FillStatus, type PageResult, type Pn, type PnQuery } from "../api";
import ProductSearch from "../components/ProductSearch";
import { categoryLabel, shortSpecs } from "../components/productValues";
import PnStatus, { fillStatusLabels } from "../components/PnStatus";
import RequestError from "../components/RequestError";
import ImageThumbnail from "../components/ImageThumbnail";
import PnDropUpload, { PnUploadStrip, type UploadActions } from "../components/PnDropUpload";
import { isUploading, PnUploadQueue, type PnUploadItem } from "../uploads/PnUploadQueue";

type Filters = { q?: string; category?: string; fill_status?: FillStatus; missing_image?: boolean };

export default function ProductListPage({ mobile = false }: { mobile?: boolean }) {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const grade = params.get("grade") === "bad" ? "bad" : "good";
  const productPath = mobile ? "/m/pn" : "/pn";
  const [form] = Form.useForm<Filters>();
  const [createForm] = Form.useForm<{ pn_display: string }>();
  const [data, setData] = useState<PageResult<Pn> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [creating, setCreating] = useState(false);
  const [saving, setSaving] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [uploads, setUploads] = useState<PnUploadItem[]>([]);
  const [thumbnailWaiting, setThumbnailWaiting] = useState(false);
  const [thumbnailAttempt, setThumbnailAttempt] = useState(0);
  const uploadQueue = useRef<PnUploadQueue | null>(null);
  const hasUnfinishedUploads = uploads.some((item) => isUploading(item) || (item.stage === "failed" && item.retryable));
  const pendingThumbnails = Array.from(new Set(uploads.filter((item) => item.image?.thumbnail_status === "pending").map((item) => item.pn.id))).sort().join(",");
  const uploadActions: UploadActions = {
    retry: (id) => uploadQueue.current?.retry(id), cancel: (id) => uploadQueue.current?.cancel(id),
    remove: (id) => uploadQueue.current?.remove(id), previewLoaded: (id) => uploadQueue.current?.previewLoaded(id),
  };

  useEffect(() => {
    const queue = new PnUploadQueue(setUploads, (pn, result) => {
      setData((previous) => previous && ({ ...previous, items: previous.items.map((item) => item.id === pn.id ? { ...item, has_image: true, main_image: item.main_image || result.image } : item) }));
    });
    uploadQueue.current = queue;
    return () => { queue.dispose(); if (uploadQueue.current === queue) uploadQueue.current = null; };
  }, []);

  useEffect(() => {
    if (!hasUnfinishedUploads) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [hasUnfinishedUploads]);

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
            uploadQueue.current?.refreshImages(id, pn.images || []);
            setData((previous) => previous && ({ ...previous, items: previous.items.map((item) => item.id === id ? pn : item) }));
          }
        } catch { /* 原图已成功归档，查询暂时失败时继续显示本地预览。 */ }
      }
      if (!controller.signal.aborted) {
        if (rounds < 12) timer = setTimeout(() => void refresh(), 5_000);
        else setThumbnailWaiting(true);
      }
    }
    timer = setTimeout(() => void refresh(), 3_000);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [pendingThumbnails, thumbnailAttempt]);

  const query = useMemo<PnQuery>(() => {
    const status = params.get("fill_status");
    return {
      q: params.get("q") || undefined,
      category: params.get("category") || undefined,
      fill_status: status && Object.keys(fillStatusLabels).includes(status) ? status as FillStatus : undefined,
      missing_image: params.get("missing_image") === "true" ? true : undefined,
      page: Math.max(1, Number.parseInt(params.get("page") || "1", 10) || 1),
      page_size: 20,
    };
  }, [params]);

  useEffect(() => {
    const currentQuery = form.getFieldValue("q") as string | undefined;
    form.setFieldsValue({ q: currentQuery?.trim() === (query.q || "") ? currentQuery : query.q || "", category: query.category || "", fill_status: query.fill_status, missing_image: !!query.missing_image });
  }, [form, query.q, query.category, query.fill_status, query.missing_image]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setData(null);
    listPn(query, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setData(result); })
      .catch((reason: unknown) => { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "商品列表加载失败"); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [query, attempt]);

  function search(values: Filters) {
    const next = new URLSearchParams();
    if (mobile) next.set("grade", grade);
    if (values.q?.trim()) next.set("q", values.q.trim());
    if (values.category?.trim()) next.set("category", values.category.trim());
    if (values.fill_status) next.set("fill_status", values.fill_status);
    if (values.missing_image) next.set("missing_image", "true");
    setParams(next);
  }

  async function submitPn(values: { pn_display: string }) {
    setSaving(true);
    setCreateError(null);
    try {
      const pn = await createPn(values.pn_display.trim());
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
    <section aria-labelledby="product-list-heading" className={mobile ? "mobile-catalog" : undefined}>
      <div className="page-header">
        <div>
          <h1 id="product-list-heading">商品列表</h1>
          <p className="sub">{mobile ? "按好件、坏件浏览商品，打开详情保存图片和复制描述。" : "照片拖到对应 PN 即可上传；好件与坏件分别记录库存和描述。"}</p>
        </div>
        <Button type="primary" icon={<PlusOutlined aria-hidden="true" />} onClick={() => { setCreateError(null); setCreating(true); }}>新建 PN</Button>
      </div>
      {mobile && <Radio.Group size="large" aria-label="商品好坏件视图" value={grade} onChange={(event) => { const next = new URLSearchParams(params); next.set("grade", event.target.value); setParams(next); }}><Radio.Button value="good">好件</Radio.Button><Radio.Button value="bad">坏件</Radio.Button></Radio.Group>}
      <Card className="filter-card">
        <Form form={form} layout="vertical" onFinish={search} className="product-filters">
          <Form.Item name="q" label="搜索商品"><ProductSearch onSearch={(q) => search({ ...form.getFieldsValue(), q })} onSelect={(pn) => navigate(`${productPath}/${pn.id}${mobile ? `?grade=${grade}` : ""}`)} /></Form.Item>
          <Form.Item name="category" label="品类"><Input allowClear placeholder="输入大类名称" /></Form.Item>
          <Form.Item name="fill_status" label="补全状态"><Select allowClear placeholder="全部状态" options={Object.entries(fillStatusLabels).map(([value, label]) => ({ value, label }))} /></Form.Item>
          <Form.Item name="missing_image" valuePropName="checked" className="filter-checkbox"><Checkbox>仅看缺图</Checkbox></Form.Item>
          <Form.Item className="filter-actions"><Space><Button htmlType="submit" type="primary" icon={<SearchOutlined aria-hidden="true" />}>查询</Button><Button onClick={() => { form.resetFields(); setParams(mobile ? { grade } : {}); }}>重置</Button></Space></Form.Item>
        </Form>
      </Card>
      <div className="pn-upload-guidance"><span>JPEG、PNG、WebP · 单张不超过 20 MB · 每次最多 10 张，可分次追加</span>{!mobile && <Link to="/upload">混合文件按名称归类</Link>}</div>
      {hasUnfinishedUploads && <Alert className="form-alert" type="info" showIcon message="照片正在本页处理，筛选和翻页不影响上传。离开本页后，未完成的照片需要重新选择。" />}
      {thumbnailWaiting && <Alert className="form-alert" type="info" showIcon message="图片已经归档，部分缩略图仍在处理中。" action={<Button size="small" onClick={() => setThumbnailAttempt((value) => value + 1)}>刷新缩略图状态</Button>} />}
      {error && <RequestError message={error} retry={() => setAttempt((value) => value + 1)} />}
      <div aria-busy={loading} className="product-results">
        {loading && <div className="loading-panel" role="status"><Spin /><span>正在加载商品…</span></div>}
        {!loading && data && (
          <>
            <div className="list-summary"><Typography.Text type="secondary">共 {data.total} 个 PN · 包含零库存商品</Typography.Text></div>
            {data.items.length === 0 ? (
              <Card><Empty description={query.q || query.category || query.fill_status || query.missing_image ? "没有符合筛选条件的商品" : "暂无 PN，点击「新建 PN」开始建档"} /></Card>
            ) : (
              <div className="product-list" aria-label="商品列表结果">
                {!mobile && <div className="product-list-columns" aria-hidden="true"><span>商品 PN / 描述</span><span>品类</span><span>补全状态</span><span>好件库存</span><span>坏件库存</span></div>}
                <ul>
                  {data.items.map((pn) => (
                    <PnDropUpload key={pn.id} pn={pn} enabled={pn.catalog_active !== false} mobile={mobile} items={uploads.filter((item) => item.pn.id === pn.id)} actions={uploadActions} add={(target, files) => uploadQueue.current?.add(target, files)}>
                      <div className="product-row">
                        <div className="product-identity"><div className="product-thumbnail"><ImageThumbnail image={pn.main_image} alt={`${pn.pn_display} 通用主图`} emptyLabel={pn.has_image ? "暂无通用图" : "暂无图片"} /></div><div className="product-identity-text"><Link to={`${productPath}/${pn.id}${mobile ? `?grade=${grade}` : ""}`} className="pn-text" aria-label={`查看 ${pn.pn_display}`} draggable={false}><strong>{pn.pn_display}</strong></Link><span className="product-summary">{pn.display_summary || pn.summary || "描述待补充"}</span><span>{[pn.brand || "品牌待填", shortSpecs(pn.specs)].filter(Boolean).join(" · ")}</span>{!!pn.ordered_pns?.length && <span className="product-ordered-pns">下单 PN：{pn.ordered_pns.join("、")}</span>}{!!pn.matched_ordered_pns?.length && <span>匹配下单 PN：{pn.matched_ordered_pns.join("、")}</span>}</div></div>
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
      {uploads.some((item) => !data?.items.some((pn) => pn.id === item.pn.id)) && <Card className="pn-offscreen-uploads" title="其他 PN 的本次上传"><p className="sub">筛选或翻页后，上传仍继续进行。</p>{Array.from(new Map(uploads.filter((item) => !data?.items.some((pn) => pn.id === item.pn.id)).map((item) => [item.pn.id, item.pn])).values()).map((pn) => <section key={pn.id} aria-label={`${pn.pn_display} 上传进度`}><h3 className="pn-text">{pn.pn_display}</h3><PnUploadStrip items={uploads.filter((item) => item.pn.id === pn.id)} actions={uploadActions} /></section>)}</Card>}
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
