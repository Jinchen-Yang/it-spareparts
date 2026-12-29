import { useMemo } from "react";
import ReturnStatusColumn from "../../../components/maintenance/ReturnStatusColumn";
import { Alert, Button, Card, Select, Space, Table, Tag, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import type { BoardOrderRow } from "../../../api/maintenanceBossBoard";
import type { ProjectPartsRow } from "../../../api/maintenanceWorkbooks";
import {
  SHEETS,
  applyProjectMaster,
  downloadProjectMaster,
  validateProjectMaster,
} from "../../../api/maintenanceWorkbooks";
import ProjectProcurementPanel from "../../../components/maintenance/ProjectProcurementPanel";
import OrderContactInfo from "../../../components/maintenance/OrderContactInfo";
import WorkbookRoundTrip from "../../../components/maintenance/WorkbookRoundTrip";
import ProjectMaintenanceRowFilters from "../../../components/maintenance/ProjectMaintenanceRowFilters";
import SourceCancelImpactPanel from "../../../components/maintenance/SourceCancelImpactPanel";
import { readPermissionMap } from "../../../nav";
import { readBetaFeatures } from "../../../sessionPreferences";
import DemandLineBatchCreate from "../DemandLineBatchCreate";
import DemandLineCreate from "../DemandLineCreate";
import PanelActionBar from "./PanelActionBar";
import {
  COST_CATEGORY_LEGEND,
  CostSourceTag,
  type RegisterPanelRefresh,
  raw,
  statText,
} from "./panelUtils";
import { LINES_PAGE_SIZE, ORDERS_PAGE_SIZE, type SelectedOrder, useProjectOrders } from "./useProjectOrders";

const { Text } = Typography;

/**
 * 备件与需求单 tab（2026-08-19 重设计）：原顶部「出库明细」卡与原「备件成本」tab
 * 同源重叠，合并为一屏——上半需求单列表（合同筛选 + 点击单号钻取），下半选中单的
 * 行级明细（流转状态列原样展示 + 成本列）。03 sheet 的下载/上传留在本 tab（两阶段回传）。
 *
 * #259：三段（需求单 / PN 明细 / 采购单）各自加载、各自出错，互不清空；合同筛选与
 * 需求单钻取都交给服务端（合同号按挂靠 XSDD 归一化相等，不再拿 WBDD 单号做包含匹配）；
 * 三段独立走服务端分页。
 */
interface PartsOrdersProps {
  projectId: string;
  exportBase: string;
  canUpload: boolean;
  onChanged: () => Promise<boolean>;
  registerRefresh: RegisterPanelRefresh;
  /** 项目全部 XSDD 合同号（聚合行供给）；多于一个时给出合同筛选（#39）。 */
  contractNos: string[];
}

export function PartsOrdersTab(props: PartsOrdersProps) {
  return <ProjectOrders key={props.projectId} {...props} />;
}

function ProjectOrders({
  projectId, exportBase, canUpload, contractNos, onChanged, registerRefresh,
}: PartsOrdersProps) {
  const canCreateDemandLine = !!readPermissionMap().action_maintenance_demand_manage;
  const {
    orders, ordersTotal, ordersLoading, ordersError, ordersPage, changeOrdersPage, retryOrders,
    selectedOrder, toggleOrder, contractFilter, onContractChange,
    lines, linesTotal, linesLoading, linesError, linesPage, setLinesPage, rowQuery, applyFilters, loadLines,
    scopeRequired, setScopeRequired, rejectAccess, registerProcurementRefresh, runWorkbookRequest,
    creatingLine, setCreatingLine, creatingBatch, setCreatingBatch,
  } = useProjectOrders(projectId, registerRefresh);

  // 新单没有合同号，先清空旧范围再由父级统一读回三段列表和项目指标。
  const refreshAfterCreate = () => {
    if (contractFilter !== undefined || selectedOrder !== null) onContractChange(undefined);
    return onChanged();
  };

  const orderNumberCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const { order_no } of orders) counts.set(order_no, (counts.get(order_no) ?? 0) + 1);
    return counts;
  }, [orders]);
  const orderLabel = (order: SelectedOrder) =>
    !order.order_no || (order.duplicate_order_no
      ?? (ordersTotal > orders.length || (orderNumberCounts.get(order.order_no) ?? 0) > 1))
      ? `${order.order_no || "无单号"}（ID ${order.source_order_id}）`
      : order.order_no;

  const orderColumns: ColumnsType<BoardOrderRow> = [
    {
      title: "需求单号",
      dataIndex: "order_no",
      render: (_: string, order) => (
        <Button type="link" size="small" onClick={() => toggleOrder(order)}
          aria-pressed={selectedOrder?.source_order_id === order.source_order_id}
          style={{ whiteSpace: "normal", overflowWrap: "anywhere", height: "auto" }}>
          {orderLabel(order)}
        </Button>
      ),
    },
    { title: "销售订单", dataIndex: "linked_sales_order_no", render: raw },
    { title: "制单日期", dataIndex: "order_date", render: raw },
    {
      title: "联系信息",
      key: "contact_info",
      width: 340,
      render: (_: unknown, order) => <OrderContactInfo contact={order} />,
    },
    { title: "数据状态", dataIndex: "data_status", render: raw },
    { title: "明细行", dataIndex: "line_count" },
    { title: "数量核对（当前累计）", dataIndex: "return_summary", width: 280, render: (value, order) => <ReturnStatusColumn summary={value} error={order.return_summary_error} /> },
    {
      title: "已知申请估算成本(含税)",
      render: (_: unknown, order) =>
        ["ready", "partial", "stale"].includes(order.known_apply_cost_inc_tax.state)
          ? (order.known_apply_cost_inc_tax.value?.quality === "incomplete"
              && Number(order.known_apply_cost_inc_tax.value.coverage_pct ?? 0) === 0
            ? (order.known_apply_cost_inc_tax.value.known_amount == null
                ? "暂无可计算成本（无有效需求明细）"
                : `暂无可计算成本（缺价 ${order.known_apply_cost_inc_tax.value.missing_lines} 行）`)
            : `${String(order.known_apply_cost_inc_tax.value?.known_amount ?? "—")}${order.known_apply_cost_inc_tax.value?.quality === "incomplete" ? "（已知下限）" : ""}`)
          : statText(order.known_apply_cost_inc_tax),
    },
    {
      title: "实发（项目口径）",
      render: (_: unknown, order) => statText(order.facts.shipped_qty),
    },
  ];

  // PN 为主的行级明细（2026-08-20 用户拍板）：PN+描述合并主列、单价两档、
  // 成本来源四分类彩标（绿=系统关联 / 橙=估算 / 紫=人工回填 / 红=缺失）。
  const lineColumns: ColumnsType<ProjectPartsRow> = [
    {
      title: "PN / 描述",
      dataIndex: "pn_std",
      width: 320,
      render: (v: string | null, r: ProjectPartsRow) => (
        <Space direction="vertical" size={0}>
          <Text strong copyable={Boolean(v)}>{raw(v)}</Text>
          <Text type="secondary" style={{ fontSize: 12 }}>{raw(r.description)}</Text>
        </Space>
      ),
    },
    { title: "维保单号", dataIndex: "order_no", width: 170, render: raw },
    { title: "需求数量", dataIndex: "qty", width: 90, render: raw },
    { title: "退货数量", dataIndex: "return_qty", width: 90, render: raw },
    {
      title: "未税单价",
      dataIndex: "unit_cost_ex_tax",
      width: 110,
      render: raw,
    },
    {
      title: "含税单价",
      dataIndex: "unit_cost_inc_tax",
      width: 110,
      render: raw,
    },
    {
      title: "已知成本(含税)",
      dataIndex: "cost_amount_inc_tax",
      width: 120,
      render: raw,
    },
    {
      title: "成本来源",
      width: 150,
      render: (_: unknown, line) => <CostSourceTag row={line} />,
    },
  ];

  return (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      {!scopeRequired && <PanelActionBar
        workbook={(
          <WorkbookRoundTrip
            size="small"
            title="备件成本"
            filename={`${exportBase}-${SHEETS.parts}.xlsx`}
            canUpload={canUpload}
            onDownload={() => runWorkbookRequest(() => downloadProjectMaster(projectId, [SHEETS.parts]))}
            onValidate={(file) => runWorkbookRequest(() => validateProjectMaster(projectId, file))}
            onApply={(file, opts) => runWorkbookRequest(() => applyProjectMaster(projectId, file, opts))}
            onAfterApply={onChanged}
          />
        )}
        actions={canCreateDemandLine ? (
          <Space size={8}>
            <Button
              type="primary"
              size="small"
              onClick={() => setCreatingLine(true)}
            >
              新增需求
            </Button>
            <Button size="small" onClick={() => setCreatingBatch(true)}>
              批量新增需求
            </Button>
          </Space>
        ) : undefined}
        hint="点击「下载备件成本」，在新版「03_备件明细」查看需求数量及自动回填的领用数量和退回数量（两列只读）。页面成本只读，补成本请填写表中黄色覆盖列后上传。"
      />}
      {!scopeRequired && <SourceCancelImpactPanel
        projectId={projectId}
        canConfirm={!!readPermissionMap().action_maintenance_demand_delete}
        onChanged={onChanged}
        registerRefresh={registerRefresh}
      />}
      {creatingLine ? (
        <DemandLineCreate
          key={projectId}
          fixedProjectId={projectId}
          fixedProjectLabel={exportBase}
          onClose={() => setCreatingLine(false)}
          onCreated={() => void refreshAfterCreate()}
        />
      ) : null}
      {creatingBatch ? (
        <DemandLineBatchCreate
          key={projectId}
          fixedProjectId={projectId}
          fixedProjectLabel={exportBase}
          onClose={() => setCreatingBatch(false)}
          onCommitted={refreshAfterCreate}
        />
      ) : null}
      <Card
        size="small"
        title="需求单"
        extra={!scopeRequired && contractNos.length > 1 ? (
          <Select
            allowClear
            size="small"
            style={{ width: 220 }}
            placeholder="全部合同"
            value={contractFilter}
            onChange={onContractChange}
            options={contractNos.map((no) => ({ label: no, value: no }))}
          />
        ) : null}
      >
        {ordersError ? <Alert type="error" showIcon message={ordersError.message}
          style={{ marginBottom: 12 }}
          action={<Button onClick={retryOrders}>重试需求单</Button>} /> : null}
        <Table<BoardOrderRow>
          rowKey="source_order_id"
          size="small"
          loading={ordersLoading}
          dataSource={orders}
          columns={orderColumns}
          scroll={{ x: 1565 }}
          locale={{ emptyText: ordersError ? "查询失败，请重试" : "当前筛选没有需求单" }}
          pagination={{
            current: ordersPage,
            pageSize: ORDERS_PAGE_SIZE,
            total: ordersTotal,
            showTotal: (total) => `共 ${total} 张`,
            showSizeChanger: false,
            onChange: changeOrdersPage,
          }}
        />
        <Space size={12} wrap>
          {COST_CATEGORY_LEGEND.map((item) => (
            <Tag key={item.text} color={item.color}>{item.text}</Tag>
          ))}
          <Text type="secondary" style={{ fontSize: 11.5 }}>
            成本来源：绿=系统关联（采购单挂接）｜橙=估算（窗口/历史/池/月均/销售参考）｜紫=人工回填｜红=缺失
            {selectedOrder ? `｜当前过滤：${orderLabel(selectedOrder)}（再点单号取消）` : ""}
          </Text>
        </Space>
        <Text type="secondary" style={{ display: "block", fontSize: 11.5 }}>
          未使用退回和旧件返还按整单核对，见上方需求单。明细的退货数量仅用于计算需求净量和成本。
        </Text>
        {scopeRequired ? (!ordersError && !ordersLoading && (
          <Alert type="info" showIcon
            message={contractFilter
              ? `仍按合同 ${contractFilter} 筛选备件明细和核对导出。请重新选择需求单，或查看该合同全部明细。`
              : "已清除原筛选，请重新选择需求单或明确查看全部明细。"}
            description={contractFilter && readBetaFeatures().maintenance === true
              ? "未选择需求单时，采购订单按项目显示。" : undefined}
            action={<Button onClick={() => setScopeRequired(false)}>
              {contractFilter ? "查看该合同全部明细" : "查看全部明细"}
            </Button>} />
        )) : <>
        <ProjectMaintenanceRowFilters
          onRequestError={rejectAccess}
          key={projectId}
          projectId={projectId}
          query={rowQuery}
          total={linesTotal}
          loading={linesLoading}
          onApply={applyFilters}
        />
        {linesError ? <Alert type="error" showIcon message={linesError}
          style={{ marginBottom: 12 }}
          action={<Button onClick={() => void loadLines()}>重试备件明细</Button>} /> : null}
        <Table<ProjectPartsRow>
          rowKey="line_id"
          size="small"
          loading={linesLoading}
          dataSource={lines}
          columns={lineColumns}
          scroll={{ x: 1200 }}
          pagination={{
            current: linesPage,
            pageSize: LINES_PAGE_SIZE,
            total: linesTotal ?? 0,
            showSizeChanger: false,
            onChange: (page) => setLinesPage(page),
          }}
          locale={{ emptyText: linesError ? "查询失败，请重试" : "当前筛选没有备件行" }}
        />
        </>}
      </Card>
      {/* 采购关联接口受维保 Beta 开关约束，未开放时不参与登记后的统一刷新。 */}
      {!scopeRequired && readBetaFeatures().maintenance === true && (
        <ProjectProcurementPanel
          onRequestError={rejectAccess}
          projectId={projectId}
          sourceOrderId={selectedOrder?.source_order_id ?? null}
          sourceOrderNo={selectedOrder?.order_no ?? null}
          registerRefresh={registerProcurementRefresh}
        />
      )}
    </Space>
  );
}

export default PartsOrdersTab;
