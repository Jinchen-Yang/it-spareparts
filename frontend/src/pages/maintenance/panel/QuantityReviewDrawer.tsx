import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Drawer, Select, Space, Table, Tag, Typography } from "antd";
import { Link } from "react-router-dom";
import { getQuantityReview, type QuantityReviewRow } from "../../../api/maintenanceBossBoard";
import { readPermissionMap } from "../../../nav";
import { SESSION_EXPIRED_MESSAGE, sessionStale, useSessionOwner } from "../../../utils/session";
import { useVisibleMaintenanceRefresh } from "../../../utils/maintenanceRefresh";
import DemandLinesEditor from "../DemandLinesEditor";
import { readError } from "./panelUtils";

const labels: Record<string, string> = {
  classification: "实收类型待核对", quantity: "实收数量待审", invalid_receipt: "实收数量无效",
  requirement: "返还要求待判定", requirement_mismatch: "返还要求与领用数量不符",
  unlinked_issue: "领用未关联", issue_conflict: "领用关联失效或不唯一",
  unlinked_receipt: "实收未关联", receipt_conflict: "实收关联失效",
  ownership: "需求单与实收项目不一致", demand_basis: "需求数量缺失、无效或为零",
  excess_demand: "领用与未用退回合计超过需求", excess_return: "旧件实收超过应返",
  missing_source: "尚未导入需求数据", missing_demand: "项目缺少有效需求单",
  restricted: "部分领用记录需要成本查看权限",
};
const groups: Record<string, string[]> = {
  unlinked: ["unlinked_issue", "issue_conflict", "unlinked_receipt", "receipt_conflict"],
  requirement: ["requirement", "requirement_mismatch", "restricted"],
};
const kindLabel = { issue: "领用", receipt: "实收", demand: "需求单", sync: "需求数据", restricted: "领用" };
const permission = { issue: "action_maintenance_site_issue_manage", receipt: "action_maintenance_bad_return_manage" };

export default function QuantityReviewDrawer({ projectId, initialReason, initialOrder, onClose, onChanged }: {
  projectId: string;
  initialReason: string;
  initialOrder: string | null;
  onClose: () => void;
  onChanged: () => Promise<boolean>;
}) {
  const [reason, setReason] = useState(Object.keys(labels).includes(initialReason) || initialReason === "unlinked" ? initialReason : "all");
  const [order, setOrder] = useState(initialOrder);
  const [rows, setRows] = useState<QuantityReviewRow[]>([]);
  const [canViewDemands, setCanViewDemands] = useState(false);
  const [editing, setEditing] = useState<QuantityReviewRow | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const seq = useRef(0);
  const owner = useSessionOwner();
  const perms = readPermissionMap();
  const load = useCallback(async () => {
    const stamp = ++seq.current;
    setError("");
    setLoading(true);
    try {
      if (sessionStale(owner)) throw new Error();
      const { data } = await getQuantityReview(projectId);
      if (stamp !== seq.current) return;
      if (sessionStale(owner)) throw new Error();
      setRows(data.rows);
      setCanViewDemands(data.can_view_demands);
    } catch (e) {
      if (stamp !== seq.current) return;
      setRows([]);
      setCanViewDemands(false);
      setError(sessionStale(owner) ? SESSION_EXPIRED_MESSAGE : readError(e, "核对记录读取失败，请重试"));
    } finally {
      if (stamp === seq.current) setLoading(false);
    }
  }, [projectId, owner]);
  useEffect(() => {
    void load();
    return () => { seq.current++; };
  }, [load]);
  useVisibleMaintenanceRefresh(async () => { await load(); return true; }, "changes");

  const selected = rows.filter(row => {
    if (row.kind === "restricted") return true;
    return (!order || row.order_id === order)
      && (reason === "all" || row.reasons.some(code => (groups[reason] ?? [reason]).includes(code)));
  });
  const options = Array.from(new Set([reason, ...rows.flatMap(row => row.reasons)])).filter(code =>
    code !== "all" && code !== "restricted" && (code === "unlinked" || Object.prototype.hasOwnProperty.call(labels, code)));
  const openOrder = rows.find(row => row.order_id === order);
  const actions = (row: QuantityReviewRow) => {
    if (row.kind === "restricted") return "请交由有领用和成本权限的经办人核对";
    if (row.kind === "sync") return <Link to="/maintenance/demands#wbdd-sync">需求单与同步</Link>;
    if (row.kind === "demand") {
      return <Space wrap size={4}>
        {row.reasons.includes("ownership") && <Typography.Text type="secondary">
          由同时有两边权限的人员更正原实收归属
        </Typography.Text>}
        {row.reasons.some(code => code !== "ownership") && (canViewDemands
          ? <Button size="small" onClick={() => setEditing(row)}>
            {perms.action_maintenance_demand_manage ? "编辑需求明细" : "查看需求明细"}
          </Button>
          : <Typography.Text type="secondary">请交由有需求单权限的经办人核对</Typography.Text>)}
        {row.reasons.includes("demand_basis") && canViewDemands && <Link to="/maintenance/demands#wbdd-sync">需求单与同步</Link>}
      </Space>;
    }
    const query = new URLSearchParams({ tab: "site", [row.kind]: row.id });
    const target = row.project_id ?? projectId;
    const label = row.kind === "issue" ? "领用" : "返还";
    const adminRequired = row.warehouse && localStorage.getItem("role") !== "admin";
    return <Space direction="vertical" size={2}>
      <Link to={`/maintenance/projects/${encodeURIComponent(target)}?${query}`}>
        {!adminRequired && perms[permission[row.kind]] ? "处理" : "查看"}{label}
      </Link>
      {adminRequired && <Typography.Text type="secondary">请由管理员核对发货行</Typography.Text>}
    </Space>;
  };
  return <Drawer title="数量核对" width="min(860px, 100vw)" open onClose={onClose}>
    <Space direction="vertical" size={14} style={{ width: "100%" }}>
      <Typography.Text type="secondary">按凭据更正原记录。未关联的领用和实收已计入项目，请勿重复登记。</Typography.Text>
      <Space wrap>
        <Select aria-label="筛选核对原因" value={reason} style={{ width: 240 }} onChange={setReason}
          options={[{ value: "all", label: "全部原因" }, ...options.map(code =>
            ({ value: code, label: code === "unlinked" ? "未关联需求单" : labels[code] }))]} />
        {order && <Tag closable onClose={() => setOrder(null)}>{openOrder?.order_no || "当前需求单"}
          {openOrder && (!openOrder.order_no || openOrder.duplicate_order_no) && ` · ID ${order}`}</Tag>}
        <Button size="small" loading={loading} onClick={() => void load()}>刷新</Button>
      </Space>
      {error ? <Alert type="error" showIcon message={error} /> :
        <Table<QuantityReviewRow> size="small" rowKey={row => row.kind + row.id} loading={loading}
          dataSource={selected} pagination={{ pageSize: 15, showSizeChanger: false, hideOnSinglePage: true }}
          locale={{ emptyText: loading ? "正在读取核对记录" : rows.length ? "当前筛选下没有记录，请查看全部原因" : "当前没有待核对记录" }}
          columns={[
            { title: `原单（${selected.length}）`, width: "37%", render: (_, row) => <>
              <div><b>{kindLabel[row.kind]}</b> {row.qty != null && ` · ${Number(row.qty)} 件`}</div>
              <div style={{ overflowWrap: "anywhere" }} title={row.id}>{row.number}</div>
              <Typography.Text type="secondary" style={{ overflowWrap: "anywhere" }}>{row.pn}</Typography.Text>
            </> },
            { title: "核对原因", render: (_, row) => <>
              {row.reasons.map(code => <div key={code}>{labels[code] || "请核对原单"}</div>)}
              {row.kind !== "demand" && row.order_no && <Typography.Text type="secondary" style={{ overflowWrap: "anywhere" }}>{row.order_no}</Typography.Text>}
              {row.order_id && (!row.order_no || row.duplicate_order_no) && <div style={{ overflowWrap: "anywhere", fontSize: 12 }}>
                <Typography.Text type="secondary">需求单 ID {row.order_id}</Typography.Text>
              </div>}
            </> },
            { title: "操作", width: "25%", render: (_, row) => actions(row) },
          ]} />}
    </Space>
    {editing && canViewDemands && <DemandLinesEditor sourceOrderId={editing.id} orderNo={editing.number ?? editing.id}
      readOnly={!perms.action_maintenance_demand_manage} onClose={() => setEditing(null)} onChanged={onChanged} />}
  </Drawer>;
}
