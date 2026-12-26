import { useCallback, useEffect, useMemo, useReducer, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Alert, Button, Card, Grid, Input, List, Segmented, Spin, Tag } from "antd";
import type { ColumnsType } from "antd/es/table";
import { businessToday, ISO_DATE_FORMAT } from "../../utils/date";
import ResizableTable from "../../components/ResizableTable";
import PageHeader from "../../components/PageHeader";
import MobileDetailDrawer from "../../components/MobileDetailDrawer";
import PoolIdentityLink from "../../components/pools/PoolIdentityLink";
import PoolReferencePanel from "../../components/pools/PoolReferencePanel";
import type { DetailField } from "../../components/MobileDetailDrawer";
import { listRecentPurchases } from "../../api";
import type { RecentPurchaseRow } from "../../api";
import type { PoolAnalysisRange } from "../../api/poolAnalysis";
import { useTaxBasis } from "../../context/TaxBasis";
import { isNavItemAllowed, readPermissionMap } from "../../nav";
import {
  DAY_OPTIONS, STATUS_FILTER, STATUS_COLOR, fmtMoney, byTax, readNum,
  useUrlPatch, activatableProps, mobileUnitPrice,
} from "./shared";

function usePurchaseToday() {
  // 每次渲染都读时钟，展开操作可能先于后台被延迟的零点回调。
  const today = businessToday();
  const dayKey = today.format(ISO_DATE_FORMAT);
  const [, refresh] = useReducer((n: number) => n + 1, 0);
  useEffect(() => {
    let timer: number;
    function checkDay() {
      window.clearTimeout(timer);
      const now = new Date();
      const day = businessToday(now);
      if (day.format(ISO_DATE_FORMAT) !== dayKey) {
        refresh();
        return;
      }
      // businessToday 只提供日历日，零点的绝对时刻须按上海时区解析。
      const tomorrow = day.add(1, "day").format(ISO_DATE_FORMAT);
      const midnight = Date.parse(`${tomorrow}T00:00:00+08:00`);
      timer = window.setTimeout(checkDay, midnight - now.getTime());
    }
    checkDay();
    window.addEventListener("focus", checkDay);
    window.addEventListener("pageshow", checkDay);
    document.addEventListener("visibilitychange", checkDay);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("focus", checkDay);
      window.removeEventListener("pageshow", checkDay);
      document.removeEventListener("visibilitychange", checkDay);
    };
  }, [dayKey]);
  return { today, refresh };
}

function canExpand(row: RecentPurchaseRow) {
  return Number.isInteger(row.part_id) && row.part_id > 0;
}

// 逐笔采购明细页：按时间/型号/供应商/状态筛选、分页浏览。数据源 listRecentPurchases 原样复用。
export default function PurchaseRecordsPage() {
  const screens = Grid.useBreakpoint();
  const isMobile = screens.md === false;
  const basis = useTaxBasis("purchase");

  // 筛选状态存进 URL query，复制链接可恢复
  const [sp, setSp] = useSearchParams();
  const patch = useUrlPatch(sp, setSp);
  const days = readNum(sp, "days", 30);
  const { today, refresh: refreshDay } = usePurchaseToday();
  // 30/90/365 天预设的请求参数跨日不变，列表换日时也要刷新已打开的参考卡。
  const todayKey = today.format(ISO_DATE_FORMAT);
  const referenceRange: PoolAnalysisRange = days === 30 || days === 90 || days === 365
    ? `${days}d` as PoolAnalysisRange
    : "custom";
  const referenceDateFrom = referenceRange === "custom"
    ? today.subtract(days - 1, "day").format(ISO_DATE_FORMAT) : undefined;
  const referenceDateTo = referenceRange === "custom" ? todayKey : undefined;
  const status = sp.get("status") || "已生效";
  const qParam = sp.get("q") || "";
  // 页面准入不授予字段权限。旧链接首个请求也不能携带无权使用的筛选。
  const permissions = readPermissionMap() ?? {};
  const canSeePool = isNavItemAllowed(
    { perm: "page_pool_analysis" }, localStorage.getItem("role") || "", permissions, {},
  );
  // 参考卡独立返回、链接点击都可能早于零点回调，必须与当前列表属于同一业务日。
  const ensureCurrentDay = useCallback(() => {
    if (businessToday().format(ISO_DATE_FORMAT) === todayKey) return true;
    refreshDay();
    return false;
  }, [todayKey, refreshDay]);
  function checkPoolLinkDay(event: React.MouseEvent<HTMLAnchorElement>) {
    if (!ensureCurrentDay()) event.preventDefault();
  }
  const canSeeSupplier = permissions.data_supplier === true;
  const supplierParam = canSeeSupplier ? sp.get("supplier") || "" : "";
  useEffect(() => {
    if (!canSeeSupplier && sp.has("supplier")) patch({ supplier: undefined });
  }, [canSeeSupplier, sp, patch]);
  const page = readNum(sp, "page", 1);
  const pageSize = readNum(sp, "pageSize", 50);

  // 搜索框本地态：输入时不立即改 URL，回车/清除才提交（避免每键一次历史记录）
  const [q, setQ] = useState(qParam);
  const [supplier, setSupplier] = useState(supplierParam);
  useEffect(() => { setQ(qParam); }, [qParam]);
  useEffect(() => { setSupplier(supplierParam); }, [supplierParam, canSeeSupplier]);

  // 条件决定查询范围，结果还必须对应当前业务日。跨日后仅恢复新列表中仍存在的展开项。
  const params = useMemo(() => ({
    q: qParam.trim() || undefined,
    supplier: supplierParam.trim() || undefined,
    days, page, page_size: pageSize, status,
  }), [qParam, supplierParam, days, page, pageSize, status]);
  const [attempt, retry] = useReducer((n: number) => n + 1, 0);
  function submitSearch(field: "q" | "supplier", value: string) {
    const term = value.trim() || undefined;
    if (page === 1 && term === params[field]) retry();
    else patch({ [field]: term, page: 1 });
  }
  const queryKey = JSON.stringify([params, canSeeSupplier, attempt]);
  const [result, setResult] = useState<{
    key: string; day: string; data: { items: RecentPurchaseRow[]; total: number } | null;
  } | null>(null);
  const [detailId, setDetailId] = useState<number | null>(null);
  const [expandedKeys, setExpandedKeys] = useState<readonly React.Key[]>([]);
  const current = result?.key === queryKey && result.day === todayKey ? result : null;
  const total = current?.data?.total ?? 0;
  const lastPage = Math.max(1, Math.ceil(total / pageSize));
  const correctingPage = current?.data != null && page > lastPage;
  const rows = correctingPage ? [] : current?.data?.items ?? [];
  const detail = rows.find((row) => row.line_id === detailId);

  // 仅用当前请求的总数修正页码。地址中的其他参数变化不应触发列表重查。
  useEffect(() => {
    if (correctingPage) patch({ page: lastPage });
  }, [correctingPage, lastPage, patch]);

  useEffect(() => {
    if (!canSeePool) setExpandedKeys([]);
  }, [canSeePool]);

  useEffect(() => {
    setResult(null);
    setDetailId(null);
    setExpandedKeys([]);
  }, [queryKey]);

  useEffect(() => {
    let active = true;
    listRecentPurchases(params)
      .then(({ data }) => {
        if (!active) return;
        setResult({ key: queryKey, day: todayKey, data });
        setDetailId((id) => id != null && data.items.some((row) => row.line_id === id) ? id : null);
        const expandableIds = new Set(data.items.filter(canExpand).map((row) => row.line_id));
        setExpandedKeys((keys) => keys.filter((key) => typeof key === "number" && expandableIds.has(key)));
      })
      .catch(() => {
        if (!active) return;
        setResult({ key: queryKey, day: todayKey, data: null });
        setDetailId(null);
        setExpandedKeys([]);
      });
    return () => { active = false; };
  }, [params, queryKey, todayKey]);

  // 单价/金额双列：按订单税口径解释原值，缺失侧统一按 13% 补齐。
  const priceColumns: ColumnsType<RecentPurchaseRow> = [
    { title: "口径", key: "tax_basis", width: 74, align: "center",
      render: (_, r) => (r.is_tax_inclusive == null
        ? <Tag color="orange">未标注·按未税</Tag>
        : <Tag color={r.is_tax_inclusive ? "default" : "blue"}>{r.is_tax_inclusive ? "含税" : "不含税"}</Tag>) },
    ...(basis !== "ex" ? [{ title: "单价(含税)", key: "up_inc", width: 110, align: "right",
      render: (_, r) => fmtMoney(byTax(r.unit_price, r.is_tax_inclusive).inc) }] as ColumnsType<RecentPurchaseRow> : []),
    ...(basis !== "inc" ? [{ title: "单价(不含税)", key: "up_ex", width: 110, align: "right",
      render: (_, r) => fmtMoney(byTax(r.unit_price, r.is_tax_inclusive).ex) }] as ColumnsType<RecentPurchaseRow> : []),
    ...(basis !== "ex" ? [{ title: "金额(含税)", key: "amt_inc", width: 120, align: "right",
      render: (_, r) => fmtMoney(byTax(r.line_amount, r.is_tax_inclusive).inc) }] as ColumnsType<RecentPurchaseRow> : []),
    ...(basis !== "inc" ? [{ title: "金额(不含税)", key: "amt_ex", width: 120, align: "right",
      render: (_, r) => fmtMoney(byTax(r.line_amount, r.is_tax_inclusive).ex) }] as ColumnsType<RecentPurchaseRow> : []),
  ];

  const desktopColumns: ColumnsType<RecentPurchaseRow> = [
    { title: "采购日期", dataIndex: "order_date", width: 110, fixed: "left", render: (v) => v || "—" },
    { title: "型号", dataIndex: "pn_std", width: 190,
      render: (v, r) => (
        <span>{v}{r.needs_review && <Tag style={{ marginLeft: 6 }} color="orange">待复核</Tag>}
          {canSeePool && <PoolIdentityLink onClick={checkPoolLinkDay} groupId={r.pool_group_id} name={r.pool_name} pn={r.pn_std}
            range={referenceRange} dateFrom={referenceDateFrom} dateTo={referenceDateTo} side="purchase" />}
        </span>
      ) },
    { title: "描述", dataIndex: "description", ellipsis: true },
    { title: "品牌", dataIndex: "brand", width: 110, ellipsis: true },
    { title: "数量", dataIndex: "qty", width: 80, align: "right", render: (v) => (v == null ? "—" : Number(v)) },
    ...priceColumns,
    ...(canSeeSupplier ? [{ title: "供应商", dataIndex: "supplier", width: 160, ellipsis: true }] : []),
    { title: "采购类型", dataIndex: "source_type", width: 100, render: (v) => v ? <Tag>{v}</Tag> : "—" },
    { title: "流程状态", dataIndex: "data_status", width: 96,
      render: (v: string | null) => v ? <Tag color={STATUS_COLOR[v] || "default"}>{v}</Tag> : "—" },
    { title: "采购员", dataIndex: "purchaser", width: 90, render: (v) => v || "—" },
    { title: "单号", dataIndex: "order_no", width: 170,
      render: (v) => <span style={{ fontFamily: "monospace", fontSize: 12 }}>{v}</span> },
  ];

  // 移动端详情抽屉字段（次要字段），价格明确标含/不含
  const detailFields = (r: RecentPurchaseRow): DetailField[] => {
    const taxLabel = r.is_tax_inclusive == null
      ? "未标注（按未税）"
      : (r.is_tax_inclusive ? "含税" : "不含税");
    const unitPrice = byTax(r.unit_price, r.is_tax_inclusive);
    const lineAmount = byTax(r.line_amount, r.is_tax_inclusive);
    const taxFields: DetailField[] = [
      ...(basis !== "ex"
        ? [
            { label: "单价(含税)", value: fmtMoney(unitPrice.inc) },
            { label: "金额(含税)", value: fmtMoney(lineAmount.inc) },
          ]
        : []),
      ...(basis !== "inc"
        ? [
            { label: "单价(不含税)", value: fmtMoney(unitPrice.ex) },
            { label: "金额(不含税)", value: fmtMoney(lineAmount.ex) },
          ]
        : []),
    ];
    return [
      { label: "描述", value: r.description },
      { label: "品牌", value: r.brand },
      { label: "数量", value: r.qty == null ? null : Number(r.qty) },
      { label: "价格口径", value: taxLabel },
      ...taxFields,
      ...(canSeeSupplier ? [{ label: "供应商", value: r.supplier }] : []),
      { label: "采购类型", value: r.source_type },
      { label: "采购员", value: r.purchaser },
      { label: "单号", value: r.order_no },
    ];
  };

  const pagination = {
    current: page, pageSize, total, showSizeChanger: true,
    showTotal: (t: number) => `共 ${t} 条`,
    onChange: (p: number, ps: number) => patch({ page: p, pageSize: ps }),
  };

  return (
    <>
      <PageHeader title="采购明细" subtitle={canSeeSupplier
        ? "按时间 / 型号 / 供应商 / 状态查询逐笔采购记录"
        : "按时间 / 型号 / 状态查询逐笔采购记录"} />
      <Card>
        <div style={{ display: "flex", gap: 12, marginBottom: 16, flexWrap: "wrap", alignItems: "center" }}>
          <Segmented options={DAY_OPTIONS} value={days} onChange={(v) => patch({ days: v as number, page: 1 })} />
          <Input.Search
            placeholder="型号 / 描述 / 品牌关键词"
            style={{ width: isMobile ? "100%" : 280 }}
            allowClear
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onSearch={(val) => submitSearch("q", val)}
          />
          {canSeeSupplier && (
            <Input.Search
              placeholder="供应商"
              style={{ width: isMobile ? "100%" : 200 }}
              allowClear
              value={supplier}
              onChange={(e) => setSupplier(e.target.value)}
              onSearch={(val) => submitSearch("supplier", val)}
            />
          )}
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            <span style={{ fontSize: 13, color: "var(--mb-text-3)" }}>状态</span>
            <Segmented options={STATUS_FILTER} value={status} onChange={(v) => patch({ status: v as string, page: 1 })} />
          </span>
        </div>

        {!current || correctingPage ? (
          <div style={{ textAlign: "center", padding: 32 }}><Spin aria-label="采购记录加载中" /></div>
        ) : !current.data ? (
          <Alert type="error" showIcon message="查询失败，请稍后重试"
            action={<Button size="small" onClick={retry}>重试</Button>} />
        ) : isMobile ? (
          <List
            dataSource={rows}
            locale={{ emptyText: "没有符合条件的采购记录" }}
            pagination={pagination}
            renderItem={(r) => (
              <List.Item
                key={r.line_id}
                {...activatableProps(() => setDetailId(r.line_id), `查看采购记录 ${r.pn_std} 详情`)}
                style={{ cursor: "pointer" }}
              >
                <div style={{ width: "100%" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                    <span style={{ fontWeight: 500 }}>{r.pn_std}</span>
                    <span style={{ color: "var(--mb-text-3)", fontSize: 12.5 }}>{r.order_date || "—"}</span>
                  </div>
                  {canSeePool && <div style={{ marginTop: 4 }}>
                    <PoolIdentityLink onClick={checkPoolLinkDay} groupId={r.pool_group_id} name={r.pool_name} pn={r.pn_std}
                      range={referenceRange} dateFrom={referenceDateFrom} dateTo={referenceDateTo} side="purchase" />
                  </div>}
                  <div style={{ display: "flex", justifyContent: "space-between", gap: 8, marginTop: 4, fontSize: 13 }}>
                    <span>数量 {r.qty == null ? "—" : Number(r.qty)} · {mobileUnitPrice(r, basis)}</span>
                    {r.data_status && <Tag color={STATUS_COLOR[r.data_status] || "default"}>{r.data_status}</Tag>}
                  </div>
                </div>
              </List.Item>
            )}
          />
        ) : (
          <ResizableTable<RecentPurchaseRow>
            key={queryKey}
            storageKey="purchases-recent"
            size="small"
            rowKey={(r) => r.line_id}
            dataSource={rows}
            scroll={{ x: 1100 }}
            pagination={pagination}
            columns={desktopColumns}
            expandable={canSeePool ? {
              // 受控展开让桌面端也先重绘页面，确认业务日和列表相符再挂载参考卡。
              expandedRowKeys: expandedKeys,
              onExpandedRowsChange: setExpandedKeys,
              expandedRowRender: (row, _index, _indent, expanded) => expanded && (
                <PoolReferencePanel key={todayKey} partId={row.part_id}
                  ensureCurrent={ensureCurrentDay}
                  side="purchase" range={referenceRange}
                  dateFrom={referenceDateFrom} dateTo={referenceDateTo} compact />
              ),
              rowExpandable: canExpand,
            } : undefined}
          />
        )}
      </Card>

      <MobileDetailDrawer
        open={detail != null}
        title={detail ? detail.pn_std : ""}
        fields={detail ? detailFields(detail) : []}
        onClose={() => setDetailId(null)}
      >
        {canSeePool && detail && canExpand(detail) && <PoolReferencePanel key={todayKey} partId={detail.part_id}
          ensureCurrent={ensureCurrentDay}
          side="purchase" range={referenceRange}
          dateFrom={referenceDateFrom} dateTo={referenceDateTo} compact />}
      </MobileDetailDrawer>
    </>
  );
}
