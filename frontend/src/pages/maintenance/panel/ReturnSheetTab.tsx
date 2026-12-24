import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Grid, Input, Space, Table, Tag, Typography } from "antd";
import { DownloadOutlined, ReloadOutlined } from "@ant-design/icons";
import type { ColumnsType } from "antd/es/table";
import {
  downloadProjectReturnSheet, getProjectReturnSheet, type ReturnSheet, type ReturnSheetFilters, type ReturnSheetRow,
} from "../../../api/maintenanceBossBoard";
import { readRowFilterError } from "../../../api/maintenanceRowFilters";
import { saveBlob } from "../../../api/maintenanceWorkbooks";
import { SESSION_EXPIRED_MESSAGE, sessionStale } from "../../../utils/session";
import { raw, readError, type RegisterPanelRefresh, safeFilenamePart, useLatestRead } from "./panelUtils";
import "./returnSheet.css";

interface Props {
  projectId: string;
  owner: string | null;
  exportBase: string;
  registerRefresh: RegisterPanelRefresh;
  onReview: (orderId: string) => void;
}

const filters = [
  ["all", "全部"], ["pending", "全部待返"], ["none", "未返"], ["partial", "部分返还"],
  ["complete", "已返清"], ["review", "待核对"], ["exempt", "免返"], ["not_issued", "未领用"],
] as const;

const colors = {
  none: "red", partial: "orange", complete: "green", exempt: "blue", review: "gold", not_issued: "default",
};

function quantity(value: string | null) {
  return value == null ? "—" : value.replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "");
}

type Query = ReturnSheetFilters & { page: number; page_size: number };

export default function ReturnSheetTab({ projectId, owner, registerRefresh, exportBase, onReview }: Props) {
  const [input, setInput] = useState("");
  const [query, setQuery] = useState<Query>({ q: "", status: "all", page: 1, page_size: 20 });
  const requestedQuery = useRef(query);
  const [sheet, setSheet] = useState<ReturnSheet | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");
  const exportSequence = useRef(0);
  const latestRead = useLatestRead();
  const compact = Grid.useBreakpoint().xs;

  const checkOwner = useCallback(() => {
    if (!sessionStale(owner)) return true;
    setError(SESSION_EXPIRED_MESSAGE);
    setSheet(null);
    return false;
  }, [owner]);

  useEffect(() => {
    window.addEventListener("storage", checkOwner);
    return () => window.removeEventListener("storage", checkOwner);
  }, [checkOwner]);

  const load = useCallback((request = requestedQuery.current) => latestRead(async (current) => {
    requestedQuery.current = request;
    setQuery(request);
    exportSequence.current++;
    setExporting(false);
    setExportError("");
    setLoading(true);
    setError("");
    setSheet(null);
    try {
      if (!checkOwner()) return false;
      // 更正或作废可能使本页消失。等有效页读完才向项目总表报告刷新成功。
      let scope = request;
      while (true) {
        const { data } = await getProjectReturnSheet(projectId, scope);
        if (!current() || !checkOwner()) return false;
        const last = Math.max(1, Math.ceil(data.total / scope.page_size));
        if (scope.page <= last) {
          setSheet(data);
          return true;
        }
        scope = { ...scope, page: last };
        requestedQuery.current = scope;
        setQuery(scope);
      }
    } catch (e) {
      if (current() && checkOwner()) setError(readError(e, "领用退回表读取失败"));
      return false;
    } finally {
      if (current()) setLoading(false);
    }
  }), [latestRead, checkOwner, projectId]);

  useEffect(() => {
    registerRefresh("return-sheet", load);
    void load();
    return () => {
      exportSequence.current++;
      registerRefresh("return-sheet", null);
    };
  }, [load, registerRefresh]);

  function filter(status: ReturnSheetFilters["status"], q = input.trim()) {
    void load({ ...query, page: 1, status, q });
  }
  async function download() {
    if (!checkOwner()) return;
    const stamp = ++exportSequence.current;
    setExporting(true);
    setExportError("");
    try {
      const { q, status } = query;
      const blob = await downloadProjectReturnSheet(projectId, { q, status });
      if (stamp === exportSequence.current && checkOwner()) {
        saveBlob(blob, `${safeFilenamePart(exportBase)}-领用退回表.xlsx`);
      }
    } catch (e) {
      const message = await readRowFilterError(e, "下载失败，请重试");
      if (stamp === exportSequence.current && checkOwner()) setExportError(message);
    } finally {
      if (stamp === exportSequence.current) setExporting(false);
    }
  }

  if (sessionStale(owner) || error === SESSION_EXPIRED_MESSAGE) {
    return <Alert type="warning" showIcon message={SESSION_EXPIRED_MESSAGE} />;
  }
  function statusCell(row: ReturnSheetRow) {
    const id = row.order_id;
    return <>
      <Tag color={colors[row.status]} title={row.review_reason ?? undefined}>{row.status_label}</Tag>
      {row.can_review_order && id &&
        <Button size="small" type="link" onClick={() => { if (checkOwner()) onReview(id); }}>核对原单</Button>}
    </>;
  }
  function orderNumber(row: ReturnSheetRow) {
    return <>
      {row.order_no || (row.order_id ? "未编号" : "未关联需求单")}
      {row.order_id && (!row.order_no || row.duplicate_order_no) &&
        <div><Typography.Text type="secondary">ID {row.order_id}</Typography.Text></div>}
    </>;
  }
  const summary: ColumnsType<ReturnSheetRow> = compact ? [{
    title: "领用与退回 · 横滑查看明细", key: "compact", width: 224,
    render: (_, row) => <>
      <div className="return-sheet-heading"><strong>{raw(row.pn)}</strong>{statusCell(row)}</div>
      <div className="return-sheet-order">{orderNumber(row)}</div>
      <div className="return-sheet-quantities">
        <span>需求<b>{quantity(row.demand_qty)}</b></span>
        <span>领用<b>{quantity(row.issued_qty)}</b></span>
        <span>退回<b>{quantity(row.returned_qty)}</b></span>
        <span>待返<b>{quantity(row.pending_return_qty)}</b></span>
      </div>
      {row.review_reason && <Typography.Text type="warning">{row.review_reason}</Typography.Text>}
    </>,
  }] : [
    { title: "PN", dataIndex: "pn", width: 156, fixed: "left", render: raw },
    { title: "需求数量", dataIndex: "demand_qty", align: "right", width: 90, render: quantity },
    { title: "领用数量", dataIndex: "issued_qty", align: "right", width: 90, render: quantity },
    { title: "退回数量", dataIndex: "returned_qty", align: "right", width: 90, render: quantity },
    { title: "待返旧件", dataIndex: "pending_return_qty", align: "right", width: 90, render: quantity },
    { title: "状态", key: "status", width: 112, render: (_, row) => statusCell(row) },
    { title: "维保单号", dataIndex: "order_no", width: 178, render: (_, row) => orderNumber(row) },
  ];
  const columns: ColumnsType<ReturnSheetRow> = [
    ...summary,
    { title: "描述", dataIndex: "description", width: 216, render: raw },
    { title: "应返旧件", dataIndex: "required_qty", align: "right", width: 90, render: quantity },
    { title: "已返旧件", dataIndex: "replaced_qty", align: "right", width: 90, render: quantity },
    { title: "未使用退回", dataIndex: "unused_qty", align: "right", width: 105, render: quantity },
    { title: "免返数量", dataIndex: "exempt_qty", align: "right", width: 90, render: quantity },
    { title: "待核对原因", dataIndex: "review_reason", width: 220, render: raw },
    { title: "未分类实收", dataIndex: "unclassified_qty", align: "right", width: 105, render: quantity },
    { title: "未判定应返", dataIndex: "pending_requirement_qty", align: "right", width: 105, render: quantity },
    { title: "制单日期", dataIndex: "order_date", width: 116, render: raw },
    { title: "XSDD", dataIndex: "linked_sales_order_no", width: 185, render: raw },
    { title: "需求类型", dataIndex: "demand_type", width: 118, render: raw },
    { title: "仓库", dataIndex: "warehouse", width: 120, render: raw },
    { title: "销售人员", dataIndex: "salesperson", width: 105, render: raw },
    { title: "业务类型", dataIndex: "business_type", width: 120, render: raw },
  ];

  const unapplied = input.trim() !== query.q;
  return <Card size="small" className="project-return-sheet">
    <div className="return-sheet-toolbar">
      <Input.Search allowClear maxLength={128} enterButton="搜索" value={input}
        aria-label="搜索维保单号、PN、描述或 XSDD" placeholder="维保单号、PN、描述或 XSDD"
        onChange={event => setInput(event.target.value)}
        onSearch={q => filter(query.status, q.trim())} />
      <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>刷新</Button>
      <Button icon={<DownloadOutlined />} type="primary" loading={exporting}
        disabled={loading || !sheet?.total || unapplied} onClick={() => void download()}>
        下载 Excel{sheet?.total ? `（${sheet.total} 行）` : ""}
      </Button>
    </div>
    <Space wrap size={[6, 8]} role="group" aria-label="按退回状态筛选">
      {filters.map(([status, label]) => {
        const count = sheet && (status === "all" || status === "pending" || status === "complete" || status === "review")
          ? sheet.counts[status] : null;
        return <Button key={status} aria-pressed={status === query.status}
          onClick={() => filter(status)}>{label}{count != null && <b>{count}</b>}</Button>;
      })}
    </Space>
    <Typography.Paragraph type="secondary">
      同一维保单的相同 PN 合并显示。需求数量取自需求单，领用和退回按系统登记自动更新。
      退回数量包含已返旧件、未使用退回和未分类实收。有未分类实收时，待返旧件显示「—」，核对后只扣减已返旧件。
      {query.status === "pending" && "待核对行中已有明确待返数量的也会显示。"}
      {unapplied && <Typography.Text type="warning">请先搜索再下载。</Typography.Text>}
    </Typography.Paragraph>
    {exportError && <Alert type="error" message={exportError} showIcon />}
    {error ? <Alert showIcon type="error" message={error}
      action={<Button size="small" onClick={() => void load()}>重试</Button>} /> :
      <Table<ReturnSheetRow> size="small" columns={columns} scroll={{ x: compact ? 2200 : 2600 }}
        rowKey={row => JSON.stringify([row.order_id, row.part_id, row.pn])}
        dataSource={sheet?.rows} loading={loading}
        locale={{ emptyText: loading ? "正在读取领用退回表" : "没有符合条件的记录" }}
        pagination={{
          current: query.page, pageSize: query.page_size, total: sheet?.total, hideOnSinglePage: true,
          showSizeChanger: true, pageSizeOptions: [20, 50, 100, 200], showTotal: total => `共 ${total} 行`,
          onChange: (page, size) => void load({ ...query, page: size === query.page_size ? page : 1, page_size: size }),
        }} />}
  </Card>;
}
