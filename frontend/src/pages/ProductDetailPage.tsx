import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Descriptions, Form, Input, Modal, Radio, Space, Spin, Tabs, Typography } from "antd";
import { ArrowLeftOutlined, DeleteOutlined, EditOutlined, PlusOutlined } from "@ant-design/icons";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { getPn, updatePn, type Grade, type Pn } from "../api";
import PnStatus from "../components/PnStatus";
import RequestError from "../components/RequestError";
import ProductProvenance from "../components/ProductProvenance";
import { categoryLabel, parameterLabel, parameterValue } from "../components/productValues";
import { changedProductFields, changedSkuDescriptions, parameterInputValue, parameterStorageKey } from "./productDetailForm";
import PnGallery from "../components/PnGallery";
import MobileCopyText from "../components/MobileCopyText";
import ImageBundleDownload from "../components/ImageBundleDownload";
import PnAiPanel from "../components/PnAiPanel";
import StockPanel from "../components/StockPanel";
import PriceReference from "../components/PriceReference";

interface EditValues {
  brand: string;
  manufacturer: string;
  category_major: string;
  category_minor: string;
  summary: string;
  parameters: { name: string; value: string; originalKey?: string }[];
  good_title: string;
  good_description: string;
  bad_title: string;
  bad_description: string;
}

function keepOriginalValue(value: unknown): boolean {
  return value !== null && (typeof value === "object" || typeof value === "boolean");
}

function editValues(pn: Pn): EditValues {
  const good = pn.skus.find((sku) => sku.grade === "good");
  const bad = pn.skus.find((sku) => sku.grade === "bad");
  return {
    brand: pn.brand || "", manufacturer: pn.manufacturer || "", category_major: categoryLabel(pn.category_major), category_minor: categoryLabel(pn.category_minor), summary: pn.summary || "",
    parameters: Object.entries(pn.specs).map(([name, value]) => ({ name: parameterLabel(name), value: parameterInputValue(name, value), originalKey: name })),
    good_title: good?.title || "", good_description: good?.description || "",
    bad_title: bad?.title || "", bad_description: bad?.description || "",
  };
}

export default function ProductDetailPage({ mobile = false }: { mobile?: boolean }) {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const canonicalQuery = useRef(params.toString()); canonicalQuery.current = params.toString();
  const grade: Grade = params.get("grade") === "bad" ? "bad" : "good";
  const [pn, setPn] = useState<Pn | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [form] = Form.useForm<EditValues>();
  const updateAiResult = useCallback((updated: Pn) => {
    if (editing || saving || updated.id !== id) return false;
    setPn((current) => current?.id === updated.id ? updated : current);
    return true;
  }, [editing, saving, id]);
  const updateGallery = useCallback((updated: Pn) => {
    setPn((current) => current?.id === updated.id ? {
      ...current,
      images: updated.images,
      candidates: updated.candidates,
      main_image: updated.main_image,
      has_image: updated.has_image,
      gallery_revision: updated.gallery_revision,
    } : current);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setPn(null);
    setSaved(false);
    getPn(id, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        if (result.id !== id) {
          navigate(`${mobile ? "/m" : ""}/pn/${encodeURIComponent(result.id)}${canonicalQuery.current ? `?${canonicalQuery.current}` : ""}`, { replace: true });
          return;
        }
        setPn(result);
      })
      .catch((reason: unknown) => { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "商品详情加载失败"); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [id, attempt, mobile, navigate]);

  async function submit(values: EditValues) {
    if (!pn) return;
    const names = (values.parameters || []).map(parameterStorageKey);
    if (new Set(names).size !== names.length) { setSaveError("参数名不能重复，请检查后保存。"); return; }
    for (const row of values.parameters || []) {
      const original = row.originalKey === undefined ? undefined : pn.specs[row.originalKey];
      if (typeof original === "number" && (!row.value?.trim() || !Number.isFinite(Number(row.value)))) {
        setSaveError(`参数「${row.name}」需要填写数字。`);
        return;
      }
    }
    const specs = Object.fromEntries((values.parameters || []).map((row) => {
      const original = row.originalKey === undefined ? undefined : pn.specs[row.originalKey];
      const value = keepOriginalValue(original) || (row.originalKey !== undefined && row.value === parameterInputValue(row.originalKey, original)) ? original : typeof original === "number" ? Number(row.value) : row.value ?? "";
      return [parameterStorageKey(row), value];
    }));
    setSaving(true);
    setSaveError(null);
    try {
      const skus = changedSkuDescriptions(pn.skus, values);
      const changes = { ...changedProductFields(pn, {
        ...values, specs,
        category_major: values.category_major === categoryLabel(pn.category_major) ? pn.category_major || "" : values.category_major,
        category_minor: values.category_minor === categoryLabel(pn.category_minor) ? pn.category_minor || "" : values.category_minor,
      }), ...(skus.length ? { skus } : {}) };
      if (!Object.keys(changes).length) { setEditing(false); return; }
      const updated = await updatePn(pn.id, changes);
      setPn(updated);
      setEditing(false);
      form.resetFields();
      setSaved(true);
    } catch (reason) {
      setSaveError(reason instanceof Error ? reason.message : "保存失败，请重试");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-labelledby="product-detail-heading">
      <Link to={mobile ? `/m/pn?grade=${grade}` : "/pn"} className="back-link"><ArrowLeftOutlined aria-hidden="true" /> 商品列表</Link>
      {loading && <div className="loading-panel" role="status"><Spin /><span>正在加载商品…</span></div>}
      {error && <RequestError message={error} retry={() => setAttempt((value) => value + 1)} />}
      {pn && pn.catalog_active === false && <>
        <h1 id="product-detail-heading" className="pn-text">{pn.pn_display}</h1>
        <Alert type="info" showIcon message="此编号作为下单 PN 使用" description="对应实物已按实收 PN 归档。请查看关联的实收商品及其库存。" />
        <Typography.Paragraph style={{ marginTop: 16 }}><Link to={`${mobile ? "/m/pn" : "/pn"}?q=${encodeURIComponent(pn.pn_display)}${mobile ? `&grade=${grade}` : ""}`}>查看关联的实收商品</Link></Typography.Paragraph>
      </>}
      {pn && pn.catalog_active !== false && (
        <>
          <div className="page-header">
            <div><h1 id="product-detail-heading" className="pn-text">{pn.pn_display}</h1><p className="sub">{pn.brand || "品牌待填"}{pn.category_major ? ` · ${categoryLabel(pn.category_major)}` : ""}{pn.category_minor ? ` / ${categoryLabel(pn.category_minor)}` : ""}</p></div>
            <Space wrap><PnStatus status={pn.fill_status} />{!mobile && <Link to={`/aliases?source=${encodeURIComponent(pn.id)}`}>合并 PN 别名</Link>}<Button type="primary" icon={<EditOutlined aria-hidden="true" />} onClick={() => { setSaveError(null); setEditing(true); }}>编辑商品资料</Button></Space>
          </div>
          {saved && <Alert type="success" showIcon message="商品资料已保存，状态为已确认。" className="form-alert" closable onClose={() => setSaved(false)} />}
          {mobile && <Radio.Group size="large" aria-label="商品好坏件视图" value={grade} onChange={(event) => { const next = new URLSearchParams(params); next.set("grade", event.target.value); setParams(next); }}><Radio.Button value="good">好件</Radio.Button><Radio.Button value="bad">坏件</Radio.Button></Radio.Group>}
          {mobile && <Card title={`保存${grade === "good" ? "好件" : "坏件"}资料`} className="mobile-product-actions"><MobileCopyText key={`${pn.id}:${grade}`} title={pn.skus.find((sku) => sku.grade === grade)?.title} description={pn.skus.find((sku) => sku.grade === grade)?.description} /><div className="mobile-export-actions"><ImageBundleDownload key={`${pn.id}:${grade}`} pn={pn} grade={grade} onPnChange={updateGallery} /><Link className="original-preview-link" to={`/m/pn/${pn.id}/photos?grade=${grade}`}>逐张查看原图并长按保存</Link></div></Card>}
          <div className="detail-grid">
            <Card title="商品资料">
              <Descriptions column={1} size="small" items={[
                { key: "pn", label: "商品 PN", children: <span className="pn-text">{pn.pn_norm}</span> },
                { key: "ordered", label: "下单 PN", children: pn.ordered_pns?.length ? pn.ordered_pns.join("、") : "暂无记录" },
                { key: "manufacturer", label: "制造商", children: pn.manufacturer || "待填" },
                { key: "source", label: "主数据来源", children: pn.source === "itsp" ? "it-spareparts" : "本系统自建" },
                { key: "brand", label: "品牌", children: pn.brand || "待填" },
                { key: "category", label: "品类", children: [pn.category_major, pn.category_minor].map(categoryLabel).filter(Boolean).join(" / ") || "待填" },
                { key: "updated", label: "更新时间", children: new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", dateStyle: "medium", timeStyle: "short", hour12: false }).format(new Date(pn.updated_at)) + "（北京时间）" },
              ]} />
              <Typography.Title level={2} className="section-title">简介</Typography.Title>
              <Typography.Paragraph className="description-text" type={pn.display_summary || pn.summary ? undefined : "secondary"}>{pn.display_summary || pn.summary || "暂无简介，可编辑补充。"}</Typography.Paragraph>
              {pn.summary && pn.display_summary && pn.summary !== pn.display_summary && <details className="original-description"><summary>查看原始简介</summary><Typography.Paragraph className="description-text">{pn.summary}</Typography.Paragraph></details>}
              <Typography.Title level={2} className="section-title">参数</Typography.Title>
              {Object.keys(pn.specs).length ? <Descriptions column={1} size="small" items={Object.entries(pn.specs).map(([key, value]) => ({ key, label: parameterLabel(key), children: <span className="description-text">{parameterValue(key, value)}</span> }))} /> : <Typography.Text type="secondary">暂无参数，可编辑补充。</Typography.Text>}
            </Card>
            <PnGallery key={pn.id} pn={pn} onPnChange={updateGallery} grade={mobile ? grade : undefined} hideGradeControl={mobile} />
          </div>
          <ProductProvenance key={`sources:${pn.id}`} pnId={pn.id} revision={pn.updated_at} />
          <PriceReference key={`price:${pn.id}`} pnId={pn.id} />
          <div className="grade-grid">
            {(mobile ? [grade] : ["good", "bad"] as Grade[]).map((grade) => {
              const sku = pn.skus.find((item) => item.grade === grade);
              return <Card key={grade} title={grade === "good" ? "好件" : "坏件"} extra={<span>在库 <strong>{sku?.qty_on_hand ?? 0}</strong> 件</span>}>
                <Typography.Title level={2} className="section-title">{sku?.title || "标题待填"}</Typography.Title>
                <Typography.Paragraph className="description-text" type={sku?.description ? undefined : "secondary"}>{sku?.description || "暂无描述，可编辑补充。"}</Typography.Paragraph>
                {!mobile && sku && <StockPanel key={sku.id} sku={sku} onChanged={(updated) => setPn((current) => current?.id === updated.pn_id ? { ...current, skus: current.skus.map((value) => value.id === updated.id ? updated : value) } : current)} onReload={async (signal) => { const updated = await getPn(pn.id, signal); if (!signal?.aborted) setPn((current) => current?.id === updated.id ? updated : current); }} />}
              </Card>;
            })}
          </div>
          <PnAiPanel key={`ai:${pn.id}`} pnId={pn.id} onPnChange={updateAiResult} />
          <Modal title="编辑商品资料" open={editing} footer={null} width={760} destroyOnHidden closable={!saving} maskClosable={!saving} onCancel={() => { setEditing(false); form.resetFields(); }}>
            <Typography.Paragraph type="secondary">只保护实际修改的字段，人工清空也会保留。好件与坏件分别填写标题和描述。</Typography.Paragraph>
            {saveError && <Alert type="error" showIcon message={saveError} className="form-alert" />}
            <Form form={form} initialValues={editValues(pn)} preserve={false} layout="vertical" onFinish={submit}>
              <div className="form-grid"><Form.Item name="brand" label="品牌"><Input maxLength={100} /></Form.Item><Form.Item name="manufacturer" label="制造商"><Input maxLength={100} /></Form.Item><Form.Item name="category_major" label="品类大类"><Input maxLength={100} /></Form.Item><Form.Item name="category_minor" label="品类小类"><Input maxLength={100} /></Form.Item></div>
              <Form.Item name="summary" label="商品简介"><Input.TextArea rows={3} maxLength={20000} /></Form.Item>
              <Typography.Title level={3} className="section-title">参数</Typography.Title>
              <Form.List name="parameters">{(fields, { add, remove }) => <>
                {fields.map((field) => <div className="parameter-row" key={field.key}>
                  <Form.Item name={[field.name, "originalKey"]} hidden><Input /></Form.Item>
                  <Form.Item name={[field.name, "name"]} label="参数名" rules={[{ required: true, whitespace: true, message: "请输入参数名" }]}><Input placeholder="如：容量" /></Form.Item>
                  <Form.Item name={[field.name, "value"]} label="参数值"><Input placeholder="如：32 GB" readOnly={keepOriginalValue(pn.specs[form.getFieldValue(["parameters", field.name, "originalKey"])])} /></Form.Item>
                  <Button aria-label={`删除第 ${field.name + 1} 个参数`} icon={<DeleteOutlined aria-hidden="true" />} onClick={() => remove(field.name)} />
                </div>)}
                <Button type="dashed" icon={<PlusOutlined aria-hidden="true" />} onClick={() => add({ name: "", value: "" })}>添加参数</Button>
              </>}</Form.List>
              <Tabs className="description-tabs" items={([
                { key: "good", label: "好件描述" }, { key: "bad", label: "坏件描述" },
              ] as const).map(({ key, label }) => ({ key, label, forceRender: true, children: <><Form.Item name={`${key}_title`} label={`${key === "good" ? "好件" : "坏件"}标题`}><Input maxLength={200} /></Form.Item><Form.Item name={`${key}_description`} label={`${key === "good" ? "好件" : "坏件"}描述`}><Input.TextArea rows={5} maxLength={20000} /></Form.Item></> }))} />
              <div className="modal-actions"><Button disabled={saving} onClick={() => { setEditing(false); form.resetFields(); }}>取消</Button><Button type="primary" htmlType="submit" loading={saving}>保存资料</Button></div>
            </Form>
          </Modal>
        </>
      )}
    </section>
  );
}
