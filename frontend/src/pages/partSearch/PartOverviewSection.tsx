import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Alert, App, Input, Card, Descriptions, Tag, Statistic, Tabs, Empty, Space, Button, Table, Popconfirm, Tooltip } from "antd";
import { EditOutlined, RightOutlined } from "@ant-design/icons";
import ResizableTable from "../../components/ResizableTable";
import PartInquiryHistory from "../presales/PartInquiryHistory";
import PoolReferencePanel from "../../components/pools/PoolReferencePanel";
import InlinePartEditModal from "../../components/parts/InlinePartEditModal";
import PartGalleryPanel from "../../components/parts/PartGalleryPanel";
import GalleryPicker from "../../components/gallery/GalleryPicker";
import PriceRefBadge from "../../components/pricing/PriceRefBadge";
import api from "../../api";
import type { Overview } from "../../api";
import { pct, splitFixed } from "../../utils/format";
import { TaxMoney } from "../../context/TaxBasis";
import { usePartOverviewColumns } from "./usePartOverviewColumns";
import type { SubstituteControls, SubstituteReceipt } from "./useSubstituteRefresh";

interface PartOverviewProps {
  ov: Overview | null;
  session: string | null;
  substituteControls: SubstituteControls;
  loadingOv: boolean;
  loadOverview: (key: { part_id: number }) => Promise<void>;
  openByPn: (pn: string) => void;
  urlPartId: string | null;
  urlPn: string | null;
  canEditSubstitutes: boolean;
  canEditPartDetails: boolean;
  canSeePresales: boolean;
  canCost: boolean;
  canProfit: boolean;
  priceTag: (partId: number) => React.ReactNode;
}

export function PartOverviewSection({
  ov, session, substituteControls, loadingOv, loadOverview, openByPn, urlPartId, urlPn, priceTag,
  canEditSubstitutes, canEditPartDetails, canSeePresales, canCost, canProfit,
}: PartOverviewProps) {
  const { purCols, salCols, invCols } = usePartOverviewColumns();
  const { message } = App.useApp();
  const [subPn, setSubPn] = useState("");
  // 每次打开的型号有独立的组件实例。旧实例只上报写入，不再操作草稿和提示。
  const active = useRef(false);
  useLayoutEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  const canWrite = () => active.current && canEditSubstitutes && !substituteControls.status && !!session
    && session === localStorage.getItem("token");
  const [inlineEditPn, setInlineEditPn] = useState<string | null>(null);
  const [galleryPickerOpen, setGalleryPickerOpen] = useState(false);
  useEffect(() => { setInlineEditPn(null); }, [urlPartId, urlPn]);
  useEffect(() => { setGalleryPickerOpen(false); }, [urlPartId, urlPn]);
  // 替代料卡片折叠（记忆本机）
  const [subsOpen, setSubsOpen] = useState(() => localStorage.getItem("ps_subs_open") !== "0");
  const toggleSubs = () => setSubsOpen((o) => { localStorage.setItem("ps_subs_open", o ? "0" : "1"); return !o; });
  const addSubstitute = async () => {
    if (!ov || !subPn.trim() || !canWrite()) return;
    try {
      const { data } = await api.post<SubstituteReceipt & { created: boolean }>("/substitutes", {
        pn_a: ov.part.pn_std, pn_b: subPn.trim(),
      }, {
        headers: { Authorization: `Bearer ${session}` },
      });
      substituteControls.changed(ov.part.id, data);
      if (!canWrite()) return;
      message.success(data.created ? "已添加替代料" : "该替代关系已存在");
      setSubPn(current => current === subPn ? "" : current);
    } catch (e: any) {
      if (!canWrite()) return;
      message.error(e?.response?.data?.detail || "添加失败（需管理员或采购权限）");
    }
  };

  const removeSubstitute = async (pnB: string) => {
    if (!ov || !canWrite()) return;
    try {
      const { data } = await api.delete<SubstituteReceipt & { deleted: boolean }>("/substitutes", {
        params: { pn_a: ov.part.pn_std, pn_b: pnB },
        headers: { Authorization: `Bearer ${session}` },
      });
      substituteControls.changed(ov.part.id, data);
      if (!canWrite()) return;
      message.success(data.deleted ? "已解除替代关系" : "未找到该直连替代关系");
    } catch (e: any) {
      if (!canWrite()) return;
      message.error(e?.response?.data?.detail || "解除失败（需管理员或采购权限）");
    }
  };

  return (
    <>
      {ov ? (
        <Card className="part-overview" loading={loadingOv} title={<>型号全景：<Space size={6} wrap><b>{ov.part.pn_std}</b>
          {priceTag(ov.part.id)}</Space>
          {ov.part.needs_review && <Tag color="orange" style={{ marginLeft: 8 }}>PN 待复核</Tag>}
          {ov.part.redirected_from && <Tag color="blue" style={{ marginLeft: 8 }}>由 {ov.part.redirected_from} 合并而来</Tag>}</>}>
          <section aria-label="型号摘要" className="part-summary">
            <div aria-label="近期成交参考价" className="part-summary-metric">
              <span>近期成交参考价</span>
              <strong>{(() => { const s = splitFixed(ov.sale_price_ref?.ref_sale_price, "inc");
                return <TaxMoney scope="sales" inc={s.inc} ex={s.ex} stack />; })()}</strong>
              {ov.sale_price_ref?.ref_sale_price != null ? <>
                <small>近 {ov.sale_price_ref.ref_sale_samples} 单 / {ov.sale_price_ref.ref_window_days} 天加权</small>
                {ov.sale_price_ref.ref_sale_samples < 3 && <Tag color="orange">成交少，仅供参考</Tag>}
              </> : <small>暂无成交参考价</small>}
              <PriceRefBadge partId={ov.part.id} />
            </div>
            <div aria-label="动态可用库存" className="part-summary-metric">
              <span>动态可用库存</span>
              <strong className={(ov.stock_dynamic?.dynamic_qty ?? 0) < 0 ? "is-negative" : undefined}>
                {ov.stock_dynamic?.dynamic_qty ?? "—"}
              </strong>
              <small>期初 + 入库 − 出库</small>
            </div>
            {canCost && <div aria-label="移动加权单位成本" className="part-summary-metric">
              <span>移动加权 · 单位成本</span>
              <strong>{(() => { const s = splitFixed(ov.profit_summary.avg_cost_moving, "ex");
                return <TaxMoney scope="purchase" inc={s.inc} ex={s.ex} stack />; })()}</strong>
            </div>}
            {canCost && canProfit && <div aria-label="移动加权毛利率" className="part-summary-metric">
              <span>毛利率</span>
              <strong>{pct(ov.profit_summary.avg_margin_moving)}</strong>
              <small>移动加权</small>
            </div>}
            <div className="part-summary-metric">
              <span>互通池</span>
              <PoolReferencePanel key={ov.part.id} partId={ov.part.id} summary />
            </div>
          </section>

          <section aria-label="型号基本信息" className="part-section">
            <h3>基本信息</h3>
            <Descriptions bordered size="small" column={{ xs: 1, sm: 3 }} style={{ marginBottom: 16 }}>
              <Descriptions.Item label="描述" span="filled">
                <Space size={8} wrap>
                  <span>{ov.part.description || "-"}</span>
                  {canEditPartDetails && (
                    <Tooltip title="修改描述和品类">
                      <Button
                        type="link"
                        size="small"
                        icon={<EditOutlined />}
                        aria-label={`修改型号 ${ov.part.pn_std} 的描述和品类`}
                        onClick={() => setInlineEditPn(ov.part.pn_std)}
                        style={{ paddingInline: 0 }}
                      >
                        修改
                      </Button>
                    </Tooltip>
                  )}
                </Space>
              </Descriptions.Item>
              <Descriptions.Item label="品牌">{ov.part.brand || "-"}</Descriptions.Item>
              <Descriptions.Item label="品类">{ov.part.category_major || "-"}</Descriptions.Item>
              <Descriptions.Item label="规格">{ov.part.category_minor || "-"}</Descriptions.Item>
            </Descriptions>
          </section>

          <Button onClick={() => setGalleryPickerOpen(true)} style={{ marginBottom: 8 }}>多选下载</Button>
          {galleryPickerOpen && <GalleryPicker
            items={[{ partId: ov.part.id, pn: ov.part.pn_std }]}
            mode="modal"
            onClose={() => setGalleryPickerOpen(false)}
          />}
          <PartGalleryPanel
            key={ov.part.id}
            partId={ov.part.id}
            pn={ov.part.pn_std}
            canWrite={canEditPartDetails}
          />

          <section aria-label="型号库存" className="part-section">
            <h3>库存</h3>
            <div className="part-stock-note">
                    {ov.stock_dynamic && (
                      <span style={{ fontWeight: 400, fontSize: 13 }}>
                        动态可用 <b style={{ color: (ov.stock_dynamic.dynamic_qty ?? 0) < 0 ? "var(--mb-danger)" : "var(--mb-accent)" }}>
                          {ov.stock_dynamic.dynamic_qty ?? 0}</b>
                        <span style={{ color: "var(--mb-text-3)", fontSize: 12 }}>
                          （期初{ov.stock_dynamic.anchor_qty ?? 0}{ov.stock_dynamic.anchor_date ? `@${ov.stock_dynamic.anchor_date}` : ""} +入{ov.stock_dynamic.in_qty ?? 0} −出{(ov.stock_dynamic.out_sales ?? 0) + (ov.stock_dynamic.out_maint ?? 0)}；下表分仓为快照参考）
                        </span>
                      </span>
                    )}
            </div>
              {/* 合并后同仓可有多行（不同源 pn），rowKey 不能用 warehouse */}
              <ResizableTable storageKey="search-ov-inv" rowKey={(_, i) => String(i)} size="small" columns={invCols} dataSource={ov.inventory} pagination={false}
                locale={{ emptyText: "无库存" }} scroll={{ x: 650 }} />
          </section>

          <section aria-label="更多价格统计" className="part-section">
            <h3>更多价格统计</h3>
            <div className="part-price-stats">
              {canCost && <div>
                <Statistic title="FIFO · 单位成本"
                  valueRender={() => { const s = splitFixed(ov.profit_summary.avg_cost_fifo, "ex"); return <TaxMoney scope="purchase" inc={s.inc} ex={s.ex} stack />; }} />
                {canProfit && <span>毛利率 {pct(ov.profit_summary.avg_margin_fifo)}</span>}
              </div>}
              <div>
                <Statistic title="平均销售价"
                  valueRender={() => { const s = splitFixed(ov.profit_summary.avg_sale_price, "inc"); return <TaxMoney scope="sales" inc={s.inc} ex={s.ex} stack />; }} />
                <span>累计售 {ov.profit_summary.total_qty_sold}</span>
              </div>
              <Statistic title="询价区间" valueRender={() => {
                if (!ov.inquiry_ref.count) return <>无</>;
                const lo = splitFixed(ov.inquiry_ref.min_money, "inc");
                const hi = splitFixed(ov.inquiry_ref.max_money, "inc");
                return <><TaxMoney scope="sales" inc={lo.inc} ex={lo.ex} stack /> ~ <TaxMoney scope="sales" inc={hi.inc} ex={hi.ex} stack /></>;
              }} />
            </div>
          </section>

          <div role="group" aria-label="型号订单历史" className="part-section">
            <h3>订单历史</h3>
            <Tabs defaultActiveKey="purchase" items={[
              ...(canSeePresales ? [{ key: "presales", label: "询价记录", children: <PartInquiryHistory key={ov.part.id} partId={ov.part.id} /> }] : []),
              { key: "purchase", label: "采购历史(近20)", children: (
                <section aria-label="采购订单历史">
                  <ResizableTable storageKey="search-ov-pur" rowKey={(r) => r.order_no + r.order_date} size="small" columns={purCols} dataSource={ov.purchases_recent} pagination={false} scroll={{ x: 600, y: 280 }} />
                </section>
              ) },
              { key: "sales", label: "销售历史(近20)", children: (
                <section aria-label="销售订单历史">
                  {ov.sales_recent_restricted ? (
                    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
                      description="按权限，销售逐单成交明细不可见；可参考上方平均售价与近期成交参考价" />
                  ) : (
                    <ResizableTable storageKey="search-ov-sal" rowKey={(r) => r.order_no + r.order_date} size="small" columns={salCols} dataSource={ov.sales_recent} pagination={false} scroll={{ x: 600, y: 280 }} />
                  )}
                </section>
              ) },
            ]} />
          </div>

          <section aria-label="替代料" className="part-section">
            {substituteControls.status && <Alert
              showIcon
              type={substituteControls.status === "failed" ? "warning" : "info"}
              message={substituteControls.status === "failed"
                ? "替代关系已保存，列表尚未刷新。请勿重复提交。"
                : "替代关系已保存，正在刷新列表。"}
              action={substituteControls.status === "failed"
                ? <Button size="small" onClick={substituteControls.retry}>重新读取替代料</Button>
                : undefined}
            />}
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center",
                          gap: 12, flexWrap: "wrap", marginBottom: subsOpen ? 12 : 0 }}>
              <button type="button" aria-expanded={subsOpen} onClick={toggleSubs}
                    style={{ border: 0, background: "none", padding: 0, font: "inherit", color: "inherit",
                             fontWeight: 500, cursor: "pointer", userSelect: "none",
                             display: "flex", alignItems: "center", gap: 8 }}>
                <RightOutlined style={{ fontSize: 12, color: "var(--mb-text-3)", transition: "transform .15s",
                                        transform: subsOpen ? "rotate(90deg)" : "none" }} />
                替代料 · 通用号
                {!subsOpen && (
                  <span style={{ fontSize: 12.5, fontWeight: 400, color: "var(--mb-text-3)" }}>
                    {ov.substitutes.length
                      ? `${ov.substitutes.length} 个通用号 · 库存合计 ${ov.substitutes.reduce((t, s) => t + (s.stock_qty ?? 0), 0)}`
                      : "暂无"}
                  </span>
                )}
              </button>
              {subsOpen && canEditSubstitutes && (
                <Space wrap>
                  <Input
                    placeholder="输入可替代的型号 (PN)" style={{ width: 240 }} size="small"
                    value={subPn} onChange={(e) => setSubPn(e.target.value)} onPressEnter={addSubstitute}
                  />
                  <Button size="small" onClick={addSubstitute} disabled={!subPn.trim() || !!substituteControls.status}>添加替代料</Button>
                </Space>
              )}
            </div>
            {subsOpen && (
              ov.substitutes.length === 0 ? (
                <span style={{ color: "var(--mb-text-3)" }}>
                  {canEditSubstitutes ? "暂无替代料，可在右上方添加" : "暂无替代料"}
                </span>
              ) : (
                <Table
                  size="small" rowKey={(s) => s.pn_std}
                  dataSource={ov.substitutes} pagination={false} scroll={{ x: 700 }}
                  columns={[
                    { title: "通用号 (PN)", dataIndex: "pn_std", width: 200,
                      render: (v: string) => (
                        <Button
                          type="link" size="small"
                          aria-label={`查看型号 ${v}`}
                          onClick={() => openByPn(v)}
                          style={{ fontFamily: "monospace", fontSize: 12.5, padding: 0, height: "auto" }}
                        >
                          {v}
                        </Button>
                      ) },
                    { title: "关系", key: "rel", width: 170,
                      render: (_, s) => s.via
                        ? <Tag color="cyan">互替 · 经 {s.via}</Tag>
                        : <Tag color={s.relation === "互替" ? "geekblue" : "orange"}>{s.relation || "互替"}</Tag> },
                    { title: "库存", dataIndex: "stock_qty", width: 80, align: "right" as const,
                      render: (v: number | null) => (
                        <span style={{ fontWeight: 500, color: (v ?? 0) > 0 ? undefined : "var(--mb-text-3)" }}>
                          {v ?? 0}
                        </span>
                      ) },
                    { title: "描述", dataIndex: "description", ellipsis: true,
                      render: (v: string | null) => v || <span style={{ color: "var(--mb-text-3)" }}>—</span> },
                    { title: "", key: "act", width: 64, align: "center" as const,
                      // 只在直连关系上给「解除」（间接「经 X」无直连边，删不了）；仅管理员/采购可见
                      render: (_, s) => (s.via || !canEditSubstitutes || substituteControls.status) ? null : (
                        <Popconfirm
                          title="解除替代关系" description={`确定解除与 ${s.pn_std} 的直连替代关系？`}
                          okText="解除" cancelText="取消" okButtonProps={{ danger: true }}
                          onConfirm={() => removeSubstitute(s.pn_std)}
                        >
                          <Button type="link" size="small" danger style={{ fontSize: 12.5 }}>解除</Button>
                        </Popconfirm>
                      ) },
                  ]}
                />
              )
            )}
          </section>

        </Card>
      ) : null}
      <InlinePartEditModal
        open={inlineEditPn !== null}
        canEdit={canEditPartDetails}
        contextKey={`${urlPartId ?? ""}:${urlPn ?? ""}`}
        partId={ov?.part.id ?? null}
        pn={inlineEditPn}
        onClose={() => setInlineEditPn(null)}
        onSaved={() => ov ? loadOverview({ part_id: ov.part.id }) : undefined}
      />
    </>
  );
}
