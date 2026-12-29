import { useMemo, useState } from "react";
import { Alert, Button, Card, Col, Descriptions, Input, Row, Space, Table, Tag, Tooltip, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import type { MaintenanceCategoryFilterInput, ReturnReceipt, ReturnReceiptSummary } from "../../../../api/maintenanceOperations";
import MaintenanceCategoryFilter from "../../../../components/maintenance/MaintenanceCategoryFilter";
import { formatBusinessDateTime } from "../../../../utils/date";
import { handoffsEnabled, ReturnHandoffs } from "../ReturnHandoffs";
import { raw } from "../panelUtils";
import { receiptDemandName } from "../returnReceiptCapacity";
import { returnTypeLabel } from "../returnReceiptType";
import { fmtQty } from "./receiptFormat";

const { Text } = Typography;
const CONDITION_COLOR: Record<string, string> = {
  成品: "green",
  坏品: "red",
  废品: "default",
};

export type ReceiptFilters = MaintenanceCategoryFilterInput & {
  q?: string;
  source_order_id?: string;
  unassigned?: boolean;
};

interface LedgerProps {
  receipts: ReturnReceipt[];
  summary: ReturnReceiptSummary | null;
  total: number;
  page: number;
  includeVoided: boolean;
  loading: boolean;
  loadError: string | null;
  selectedIds: string[];
  setSelectedIds: (ids: string[]) => void;
  focusReceiptId?: string;
  onClearFocus?: () => void;
  filters: ReceiptFilters;
  onLoad: (page: number, filters: ReceiptFilters) => void;
  canManage: boolean;
  canContinue: () => boolean;
  denyProject: () => void;
  openEdit: (receipt: ReturnReceipt) => void;
  openAudit: (receipt: ReturnReceipt) => void;
  openVoid: (receipt: ReturnReceipt) => void;
}

export function ReceiptLedger({
  summary, receipts, total, page, includeVoided, loading, loadError, selectedIds, setSelectedIds,
  focusReceiptId, onClearFocus, filters, onLoad, canManage, canContinue, denyProject,
  openEdit, openVoid, openAudit,
}: LedgerProps) {
  const { q, source_order_id, unassigned, ...categoryFilter } = filters;
  const [query, setQuery] = useState(q ?? "");
  const demandFilter = source_order_id || unassigned;
  const demandTotal = useMemo(
    () => {
      if (!summary) return "0";
      // Source quantities retain three decimal places; sum integer thousandths.
      let total = 0n;
      for (const item of summary.by_demand) {
        if (!item.qty || !/^\d+(?:\.\d{1,3})?$/.test(item.qty)) return "待核对";
        const [whole, fraction = ""] = item.qty.split(".");
        total += BigInt(whole) * 1000n + BigInt(fraction.padEnd(3, "0"));
      }
      return fmtQty(`${total / 1000n}.${String(total % 1000n).padStart(3, "0")}`);
    },
    [summary],
  );

  const demandNames = useMemo(() => {
    const items = summary?.by_demand ?? [];
    const counts = new Map<string | null, number>();
    for (const item of items) counts.set(item.order_no, (counts.get(item.order_no) ?? 0) + 1);
    return new Map(items.map(({ source_order_id, order_no }) =>
      [source_order_id, receiptDemandName(order_no, source_order_id, (counts.get(order_no) ?? 0) > 1)]));
  }, [summary]);

  const columns: ColumnsType<ReturnReceipt> = [
    {
      title: "来源",
      dataIndex: "source",
      width: 96,
      render: (value: string) => value === "manual"
        ? <Tag color="blue">手工登记</Tag>
        : <Tag color="purple">入库导入</Tag>,
    },
    {
      title: "返件 PN",
      width: 180,
      render: (_v, item) => (
        <Space direction="vertical" size={0}>
          <Text copyable style={{ fontFamily: "monospace" }}>{item.pn}</Text>
          {item.description
            ? <span style={{ fontSize: 12, color: "rgba(0,0,0,.45)" }}>{item.description}</span>
            : null}
        </Space>
      ),
    },
    { title: "数量", dataIndex: "qty", width: 120, render: (v: string, item) => <>{fmtQty(v)} {item.review_required ? <Tag color="gold">待审</Tag> : null}{item.receipt_kind === "machine" ? <Tag>整机</Tag> : null}</> },
    { title: "返还类型", dataIndex: "return_type", width: 148, render: returnTypeLabel },
    {
      title: "件况",
      dataIndex: "condition",
      width: 84,
      render: (value: string | null) => value
        ? <Tag color={CONDITION_COLOR[value] ?? "default"}>{value}</Tag>
        : <span style={{ color: "rgba(0,0,0,.35)" }}>未填写</span>,
    },
    {
      title: "关联需求单",
      dataIndex: "order_no",
      width: 160,
      render: (value: string | null, item) => item.association_invalid
        ? <Tag color="gold">未关联（原关联失效）</Tag> : item.source_order_id
        ? <Text style={{ fontFamily: "monospace" }}>{demandNames.get(item.source_order_id) ?? receiptDemandName(value, item.source_order_id)}</Text>
        : <span style={{ color: "rgba(0,0,0,.35)" }}>未关联</span>,
    },
    { title: "备注", dataIndex: "note", width: 160, render: (v: string | null) => raw(v) },
    {
      title: "SN / 凭据 / 单号", key: "evidence", width: 190,
      render: (_value, item) => {
        const serials = (item.serial_numbers ?? []).map((sn) => sn.trim()).filter(Boolean);
        const sn = serials.length ? serials.join("\n") : item.source_serial_number?.trim();
        const evidence = item.evidence_ref?.trim() || item.head_no?.trim();
        return <Space direction="vertical" size={2}>
          {sn ? <>
            <Text strong>SN{serials.length > 1 ? `（${serials.length} 个）` : ""}</Text>
            <div style={{ maxHeight: 96, overflowY: "auto", whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
              <Text copyable style={{ fontFamily: "monospace" }}>{sn}</Text>
            </div>
          </> : null}
          {evidence ? <div style={{ maxHeight: 96, overflowY: "auto", overflowWrap: "anywhere", whiteSpace: "pre-wrap" }}>
            <Text type={sn ? "secondary" : undefined}>{sn ? `凭据/单号：${evidence}` : evidence}</Text>
          </div> : !sn ? <Text type="secondary">返还记录 {item.receipt_id}</Text> : null}
        </Space>;
      },
    },
    { title: "收到时间", dataIndex: "occurred_at", width: 150, render: (v: string | null) => formatBusinessDateTime(v) },
    {
      title: "登记人",
      dataIndex: "created_by",
      width: 120,
      render: (value: string, item) => (
        <Space direction="vertical" size={0}>
          <span>{item.created_by_name?.trim() || (/^\+?[\d\s()-]+$/.test(value?.trim() ?? "") ? "未填写姓名" : raw(value))}</span>
          <span style={{ fontSize: 12, color: "rgba(0,0,0,.45)" }}>{formatBusinessDateTime(item.created_at)}</span>
        </Space>
      ),
    },
    {
      title: "状态",
      dataIndex: "line_status",
      width: 110,
      render: (value: string, item) => value === "active"
        ? <Tag color="green">有效</Tag>
        : (
          <Tooltip title={item.void_reason}>
            <Tag>已作废</Tag>
          </Tooltip>
        ),
    },
    {
      title: "操作",
      key: "ops",
      width: (canManage ? 200 : 90) + (handoffsEnabled() ? 100 : 0),
      render: (_v, item) => (
        <Space size={4} wrap={handoffsEnabled()}>
          {canManage && item.line_status === "active" ? (
            <>
              <Button size="small" type="link" onClick={() => openEdit(item)}>修改</Button>
              <Button size="small" type="link" danger onClick={() => openVoid(item)}>作废</Button>
            </>
          ) : null}
          <Button size="small" type="link" onClick={() => openAudit(item)}>历史</Button>
          {handoffsEnabled() && <ReturnHandoffs key={item.receipt_id} receipt={item} canManage={canManage}
            onAccessDenied={denyProject} canContinue={canContinue} />}
        </Space>
      ),
    },
  ];

  return (
    <>
      {loadError ? (
        <Alert
          type="error"
          showIcon
          message="返还记录加载失败，不代表没有记录"
          description={loadError}
          action={<Button size="small" onClick={() => { onLoad(page, filters); }}>重新加载</Button>}
        />
      ) : null}
      <Row gutter={12}>
        <Col xs={24} sm={8}>
          <Card size="small">
            <div style={{ fontSize: 12, color: "rgba(0,0,0,.45)" }}>项目累计实收（全部类型）</div>
            <div style={{ fontSize: 26, fontWeight: 600 }}>
              {summary ? fmtQty(summary.project_total_qty ?? "待核对") : "—"}
            </div>
          </Card>
        </Col>
        <Col xs={24} sm={8}>
          <Card size="small">
            <div style={{ fontSize: 12, color: "rgba(0,0,0,.45)" }}>已关联需求单</div>
            <div style={{ fontSize: 26, fontWeight: 600 }}>
              {summary ? demandTotal : "—"}
            </div>
            {summary?.by_demand.length ? (
              <div style={{ fontSize: 12, color: "rgba(0,0,0,.45)" }}>
                {summary.by_demand
                  .slice(0, 3)
                  .map((item) => `${demandNames.get(item.source_order_id)}: ${fmtQty(item.qty ?? "待核对")}`)
                  .join("；")}
                {summary.by_demand.length > 3 ? ` 等 ${summary.by_demand.length} 张需求单` : ""}
              </div>
            ) : null}
          </Card>
        </Col>
        <Col xs={24} sm={8}>
          <Card size="small">
            <div style={{ fontSize: 12, color: "rgba(0,0,0,.45)" }}>未关联需求单</div>
            <div style={{ fontSize: 26, fontWeight: 600 }}>
              {summary ? fmtQty(summary.unassigned_qty ?? "待核对") : "—"}
            </div>
          </Card>
        </Col>
      </Row>

      {focusReceiptId ? (
        <Alert showIcon type="info" message="当前仅显示指定的返还记录"
          action={onClearFocus ? <Button size="small" onClick={onClearFocus}>查看全部返还</Button> : undefined} />
      ) : (
        <>
          <Space wrap>
            <Input.Search value={query} allowClear placeholder="搜索返件 PN、凭据或备注" onChange={(event) => setQuery(event.target.value)} onSearch={(value) => {
              onLoad(1, { ...filters, q: value });
            }} style={{ width: 280 }} />
            {demandFilter ? <Button size="small" onClick={() => {
              onLoad(1, { ...filters, source_order_id: undefined, unassigned: undefined });
            }}>清除需求单筛选</Button> : null}
          </Space>

          <MaintenanceCategoryFilter labelPrefix="返还" value={categoryFilter}
            onChange={(next) => {
              const { category_major: _major, category_minor: _minor, category_state: _state, ...others } = filters;
              onLoad(1, { ...others, ...next });
            }} />
        </>
      )}

      <Table<ReturnReceipt>
        rowKey="receipt_id"
        size="small"
        loading={loading}
        dataSource={receipts}
        columns={columns}
        rowSelection={canManage ? {
          selectedRowKeys: selectedIds,
          // 已作废行不可勾选；筛选/搜索变化后重置选择，避免对不可见行误操作
          getCheckboxProps: (item) => ({ disabled: item.line_status !== "active" }),
          onChange: (keys) => { if (canContinue()) setSelectedIds(keys as string[]); },
        } : undefined}
        scroll={{ x: handoffsEnabled() ? 1568 : 1468 }}
        expandable={{ expandedRowRender: (item) => <Space direction="vertical" style={{ width: "100%" }}><Descriptions size="small" column={{ xs: 1, sm: 2 }}>
          <Descriptions.Item label="备注">{raw(item.note)}</Descriptions.Item>
          <Descriptions.Item label="来源单号">{raw(item.head_no)}</Descriptions.Item>
          <Descriptions.Item label="导入批次">{raw(item.batch_id)}</Descriptions.Item>
          <Descriptions.Item label="原始单据身份">{raw(item.head_row_id)}</Descriptions.Item>
          <Descriptions.Item label="原始明细身份">{raw(item.source_ref)}</Descriptions.Item>
          <Descriptions.Item label="最后修改">{raw(item.updated_by)} · {formatBusinessDateTime(item.updated_at)}</Descriptions.Item>
          {item.line_status === "voided" ? <Descriptions.Item label="作废">{raw(item.voided_by)} · {formatBusinessDateTime(item.voided_at)} · {raw(item.void_reason)}</Descriptions.Item> : null}
        </Descriptions>
          {item.components?.length ? <>
            <Text type="secondary">整机附属明细（仅展示，不计入已返还数量）</Text>
            <Table size="small" rowKey="row_id" pagination={false} dataSource={item.components} scroll={{ x: 600 }} columns={[
              { title: "附属备件 PN", dataIndex: "pn" },
              { title: "描述", dataIndex: "description", render: raw },
              { title: "原始数量", dataIndex: "qty", render: fmtQty },
              { title: "件况", dataIndex: "condition", render: raw },
              { title: "来源明细身份", dataIndex: "row_id" },
            ]} />
          </> : null}
        </Space> }}
        pagination={{
          current: page,
          pageSize: 20,
          total,
          showSizeChanger: false,
          onChange: (next) => { onLoad(next, filters); },
        }}
        locale={{ emptyText: loadError ? "记录读取失败，请重新加载" : includeVoided ? "暂无返还记录" : "暂无有效返还记录" }}
      />

      {summary && !focusReceiptId ? <Table
        size="small"
        rowKey="key"
        pagination={false}
        dataSource={[
          ...summary.by_demand.map((item) => ({ key: item.source_order_id, label: demandNames.get(item.source_order_id), qty: item.qty })),
          { key: "unassigned", label: "未关联需求单", qty: summary.unassigned_qty },
        ]}
        columns={[
          { title: "按需求单核对实收", dataIndex: "label" },
          { title: "实收数量（全部类型）", dataIndex: "qty", render: (value) => fmtQty(value ?? "待核对") },
          { title: "操作", render: (_v, item) => <Button size="small" type="link" onClick={() => {
            onLoad(1, {
              ...filters,
              source_order_id: item.key === "unassigned" ? undefined : item.key,
              unassigned: item.key === "unassigned",
            });
          }}>查看明细</Button> },
        ]}
      /> : null}
    </>
  );
}
