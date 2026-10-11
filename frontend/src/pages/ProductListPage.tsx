import { useEffect, useMemo, useState } from "react";
import { Alert, Button, Card, Checkbox, Empty, Form, Input, Modal, Pagination, Select, Space, Spin, Tag, Typography } from "antd";
import { PlusOutlined, SearchOutlined } from "@ant-design/icons";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { createPn, listPn, type FillStatus, type PageResult, type Pn, type PnQuery } from "../api";
import PnStatus, { fillStatusLabels } from "../components/PnStatus";
import RequestError from "../components/RequestError";
import ImageThumbnail from "../components/ImageThumbnail";

type Filters = { q?: string; category?: string; fill_status?: FillStatus; missing_image?: boolean };

export default function ProductListPage() {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const [form] = Form.useForm<Filters>();
  const [createForm] = Form.useForm<{ pn_display: string }>();
  const [data, setData] = useState<PageResult<Pn> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [creating, setCreating] = useState(false);
  const [saving, setSaving] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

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
    form.setFieldsValue({ q: query.q || "", category: query.category || "", fill_status: query.fill_status, missing_image: !!query.missing_image });
  }, [form, query]);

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
      navigate(`/pn/${pn.id}`);
    } catch (reason) {
      setCreateError(reason instanceof Error ? reason.message : "新建失败，请重试");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-labelledby="product-list-heading">
      <div className="page-header">
        <div>
          <h1 id="product-list-heading">商品列表</h1>
          <p className="sub">一行一个 PN，好件与坏件分别记录库存和描述。</p>
        </div>
        <Button type="primary" icon={<PlusOutlined aria-hidden="true" />} onClick={() => { setCreateError(null); setCreating(true); }}>新建 PN</Button>
      </div>
      <Card className="filter-card">
        <Form form={form} layout="vertical" onFinish={search} className="product-filters">
          <Form.Item name="q" label="搜索商品"><Input allowClear placeholder="PN、品牌或商品简介" /></Form.Item>
          <Form.Item name="category" label="品类"><Input allowClear placeholder="输入大类名称" /></Form.Item>
          <Form.Item name="fill_status" label="补全状态"><Select allowClear placeholder="全部状态" options={Object.entries(fillStatusLabels).map(([value, label]) => ({ value, label }))} /></Form.Item>
          <Form.Item name="missing_image" valuePropName="checked" className="filter-checkbox"><Checkbox>仅看缺图</Checkbox></Form.Item>
          <Form.Item className="filter-actions"><Space><Button htmlType="submit" type="primary" icon={<SearchOutlined aria-hidden="true" />}>查询</Button><Button onClick={() => { form.resetFields(); setParams({}); }}>重置</Button></Space></Form.Item>
        </Form>
      </Card>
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
                <div className="product-list-columns" aria-hidden="true"><span>PN / 品牌</span><span>品类</span><span>补全状态</span><span>好件库存</span><span>坏件库存</span></div>
                <ul>
                  {data.items.map((pn) => (
                    <li key={pn.id}>
                      <Link to={`/pn/${pn.id}`} className="product-row" aria-label={`查看 ${pn.pn_display}`}>
                        <div className="product-identity"><div className="product-thumbnail"><ImageThumbnail image={pn.main_image} alt={`${pn.pn_display} 通用主图`} emptyLabel={pn.has_image ? "暂无通用图" : "暂无图片"} /></div><div className="product-identity-text"><strong className="pn-text">{pn.pn_display}</strong><span>{pn.brand || "品牌待填"}</span></div></div>
                        <span className="product-category">{[pn.category_major, pn.category_minor].filter(Boolean).join(" / ") || "品类待填"}</span>
                        <div className="product-tags"><PnStatus status={pn.fill_status} />{!pn.has_image && <Tag>缺图</Tag>}</div>
                        <div className="product-quantity"><span className="mobile-label">好件库存</span><strong>{pn.skus.find((sku) => sku.grade === "good")?.qty_on_hand ?? 0}</strong></div>
                        <div className="product-quantity"><span className="mobile-label">坏件库存</span><strong>{pn.skus.find((sku) => sku.grade === "bad")?.qty_on_hand ?? 0}</strong></div>
                      </Link>
                    </li>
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
