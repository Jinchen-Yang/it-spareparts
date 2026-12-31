import { urlPageField, useUrlState } from "../hooks/useUrlState";
import { useCallback, useEffect, useRef, useState } from "react";
import { App, Card, Grid, Input, Space, Button, Modal, InputNumber, Form, Tag, Alert, Table, Tooltip } from "antd";
import { InfoCircleOutlined } from "@ant-design/icons";
import type { ColumnsType } from "antd/es/table";
import ResizableTable from "../components/ResizableTable";
import PageHeader from "../components/PageHeader";
import api from "../api";
import { parseApiError } from "../utils/apiError";
import { money, qty, splitFixed } from "../utils/format";
import { useTaxBasis } from "../context/TaxBasis";

// 分仓参考行（来自最近库存快照，仅参考；人工修正仍在此层做——修正即改期初）
interface WhRow {
  id: number;
  warehouse: string;
  edit_revision?: string;
  qty: number | null;
  source_qty: number | null;
  manual_qty: number | null;
  is_qty_overridden: boolean;
  safety_stock: number | null;
  unit_cost: number | null;
  inventory_value: number | null;
  snapshot_date: string | null;
}

// 型号级动态库存行（主口径：期初=最近快照/盘点，之后跟单据流水）
interface DynRow {
  part_id: number;
  pn_std: string;
  description: string | null;
  brand: string | null;
  dynamic_qty: number | null;
  anchor_qty: number | null;
  anchor_date: string | null;
  in_qty: number | null;
  out_sales: number | null;
  out_maint: number | null;
  warehouses: WhRow[];
  match_hits?: number | null;   // 搜索时：命中词数
  match_terms?: number | null;  // 搜索时：查询总词数
}

// 流水展示其对动态库存的净影响，退货反向、零不带符号。
function stockChange(value: number | null) {
  if (value == null) return qty(null);
  if (value === 0) return "0";
  return <span style={{ color: value > 0 ? "#3f7a45" : "#c0524a" }}>
    {value > 0 ? "+" : ""}{qty(value)}
  </span>;
}

export default function InventoryPage() {
  const { message } = App.useApp();
  const isMobile = Grid.useBreakpoint().md === false;
  const [expandedKeys, setExpandedKeys] = useState<readonly React.Key[]>([]);
  const isAdmin = localStorage.getItem("role") === "admin";
  const [{ q, page: pageParam }, patchUrl] = useUrlState({ q: { defaultValue: "" }, page: urlPageField });
  const page = Number(pageParam);
  const [searchInput, setSearchInput] = useState(q);
  useEffect(() => { setSearchInput(q); }, [q]);
  const requestSeq = useRef(0);
  const [refreshVersion, setRefreshVersion] = useState(0);
  const [rows, setRows] = useState<DynRow[]>([]);
  const [total, setTotal] = useState(0);
  const [matchTerms, setMatchTerms] = useState<number | null>(null);  // >0 时显示匹配度列
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<{ message: string; page: number; query: string } | null>(null);
  const [editing, setEditing] = useState<(WhRow & { pn_std: string }) | null>(null);
  const basis = useTaxBasis("purchase");

  const load = useCallback(async (p = page, query = q) => {
    const seq = ++requestSeq.current;
    setLoading(true);
    setError(null);
    try {
      const { data } = await api.get("/inventory/dynamic", {
        params: { q: query || undefined, page: p, page_size: 20 },
      });
      if (seq !== requestSeq.current) return;
      setRows(data.items);
      setTotal(data.total);
      setMatchTerms(data.match_terms ?? null);
    } catch (e: any) {
      if (seq !== requestSeq.current) return;
      const msg = !e?.response ? "无法连接服务器，请检查网络后重试"
        : e?.response?.data?.detail || "库存加载失败，请稍后重试";
      setRows([]);
      setError({ message: msg, page: p, query });
      message.error(msg);
    } finally {
      if (seq === requestSeq.current) setLoading(false);
    }
  }, [page, q, message]);

  useEffect(() => {
    void load();
    return () => { ++requestSeq.current; };
  }, [load, refreshVersion]);

  const search = (raw: string) => {
    // URL 只保存规范化后的关键词，避免首尾空白产生不同链接。
    const query = raw.trim();
    setSearchInput(query);
    if (query === q && page === 1) void load();
    else patchUrl({ q: query, page: "1" });
  };

  const whCols = (pn: string): ColumnsType<WhRow> => [
    { title: "仓库", dataIndex: "warehouse", width: 130 },
    { title: "数量(快照)", dataIndex: "qty", width: 100, align: "right",
      render: (v, r) => <span>{v}{r.is_qty_overridden && <Tag color="gold" style={{ marginLeft: 4 }}>人工</Tag>}</span> },
    { title: "安全库存", dataIndex: "safety_stock", width: 90, align: "right",
      render: (v) => v ?? "-" },
    ...(basis !== "ex" ? [{ title: "单位成本(含税)", key: "uc_inc", width: 110, align: "right" as const,
      render: (_: unknown, r: WhRow) => money(splitFixed(r.unit_cost, "ex").inc) }] as ColumnsType<WhRow> : []),
    ...(basis !== "inc" ? [{ title: "单位成本(不含税)", key: "uc_ex", width: 110, align: "right" as const,
      render: (_: unknown, r: WhRow) => money(splitFixed(r.unit_cost, "ex").ex) }] as ColumnsType<WhRow> : []),
    ...(basis !== "ex" ? [{ title: "库存金额(含税)", key: "iv_inc", width: 120, align: "right" as const,
      render: (_: unknown, r: WhRow) => money(splitFixed(r.inventory_value, "ex").inc) }] as ColumnsType<WhRow> : []),
    ...(basis !== "inc" ? [{ title: "库存金额(不含税)", key: "iv_ex", width: 120, align: "right" as const,
      render: (_: unknown, r: WhRow) => money(splitFixed(r.inventory_value, "ex").ex) }] as ColumnsType<WhRow> : []),
    { title: "快照日期", dataIndex: "snapshot_date", width: 100,
      render: (v) => v || "-" },
    ...(isAdmin ? [{
      title: "操作", width: 70, fixed: "right",
      render: (_: unknown, r: WhRow) => <Button type="link" size="small" disabled={loading} onClick={() => setEditing({ ...r, pn_std: pn })}>修正</Button>,
    }] as ColumnsType<WhRow> : []),
  ];

  const cols: ColumnsType<DynRow> = [
    // 搜索时展示匹配度（命中词数/总词数）：结果已按匹配率降序，与型号查询/采购同一分词口径
    ...(matchTerms && matchTerms > 1 ? [{
      title: "匹配度", key: "match", width: 96, fixed: isMobile ? undefined : "left",
      render: (_: unknown, r: DynRow) => {
        const h = r.match_hits ?? 0, n = r.match_terms ?? matchTerms;
        return <Tag color={h >= n ? "green" : h > 0 ? "blue" : "default"}>命中 {h}/{n} 词</Tag>;
      },
    }] as ColumnsType<DynRow> : []),
    { title: "型号 (PN)", dataIndex: "pn_std", width: 190, fixed: isMobile ? undefined : "left",
      render: (v) => <span style={{ fontFamily: "monospace", fontSize: 12.5, whiteSpace: "normal", overflowWrap: "anywhere" }}>{v}</span> },
    { title: "描述", dataIndex: "description", ellipsis: true },
    { title: "品牌", dataIndex: "brand", width: 100, ellipsis: true },
    { title: (
        <Tooltip title="动态可用 = 期初（最近盘点/库存快照）+ 之后采购入库 − 销售出库 − 维保出库（退货冲抵）。单据导入即时生效，不依赖重导库存。">
          动态可用 <InfoCircleOutlined style={{ color: "var(--mb-text-3)" }} />
        </Tooltip>
      ), dataIndex: "dynamic_qty", width: 110, align: "right",
      render: (v: number | null) => (
        <b style={{ color: (v ?? 0) < 0 ? "var(--mb-danger)" : undefined }}>{v ?? 0}</b>
      ) },
    { title: "期初", dataIndex: "anchor_qty", width: 90, align: "right",
      render: (v, r) => (
        <Tooltip title={r.anchor_date ? `期初 = ${r.anchor_date} 快照/盘点` : "无快照记录：期初按 0，纯流水推算"}>
          <span style={{ color: "var(--mb-text-3)" }}>{v ?? 0}</span>
        </Tooltip>
      ) },
    { title: "期初后入库", dataIndex: "in_qty", width: 100, align: "right", render: stockChange },
    { title: "期初后出库", key: "out", width: 120, align: "right",
      render: (_, r) => (
        <Tooltip title={`销售 ${qty(r.out_sales)} · 维保 ${qty(r.out_maint)}`}>
          <span>{stockChange(r.out_sales == null || r.out_maint == null ? null : -(r.out_sales + r.out_maint))}</span>
        </Tooltip>
      ) },
    { title: "分仓(参考)", key: "wh", width: 110,
      render: (_, r) => {
        if (!r.warehouses.length) return <span style={{ color: "var(--mb-text-3)" }}>无快照</span>;
        const expanded = expandedKeys.includes(r.part_id);
        const action = expanded ? "收起" : "展开";
        return <Button type="link" size="small" style={{ paddingInline: 0 }}
          aria-label={`${action} ${r.pn_std} 分仓`} aria-expanded={expanded}
          onClick={() => setExpandedKeys(keys => keys.includes(r.part_id)
            ? keys.filter(key => key !== r.part_id) : [...keys, r.part_id])}>
          {r.warehouses.length} 仓 · {action}
        </Button>;
      } },
  ];

  return (
    <>
      <PageHeader
        title="库存查询"
        subtitle="动态口径：期初（最近盘点/快照）+ 单据流水实时推算（型号级）；分仓分布为快照参考。8 月盘点导入后期初自动更新"
      />
      <Card>
      <div style={{ maxWidth: 300, marginBottom: 16 }}>
        <Input.Search
          placeholder="型号 / 描述 / 品牌"
          value={searchInput} onChange={(e) => setSearchInput(e.target.value)} onSearch={search} allowClear
        />
      </div>
      {error && (
        <Alert
          type="error" showIcon message="加载失败" description={error.message} style={{ marginBottom: 12 }}
          action={<Button size="small" onClick={() => load(error.page, error.query)}>重试</Button>}
        />
      )}
      <ResizableTable<DynRow>
        storageKey={isMobile ? "inventory-dyn-mobile" : "inventory-dyn"}
        rowKey="part_id" size="small" loading={loading} columns={cols} dataSource={rows}
        locale={{ emptyText: error ? "加载失败，请点上方重试" : "暂无数据" }}
        scroll={{ x: 1100 }}
        expandable={{
          // 保留展开列，分仓表才能按主表可见宽度固定，横滚后仍能操作。
          fixed: "left", columnWidth: 44,
          expandedRowKeys: expandedKeys,
          onExpandedRowsChange: setExpandedKeys,
          rowExpandable: (r) => r.warehouses.length > 0,
          expandedRowRender: (r) => (
            <Table<WhRow>
              size="small" rowKey="id" pagination={false} scroll={{ x: "max-content" }}
              columns={whCols(r.pn_std)} dataSource={r.warehouses}
            />
          ),
        }}
        pagination={{
          current: page, pageSize: 20, total, showSizeChanger: false,
          showTotal: (t) => `共 ${t} 个型号`,
          onChange: (p) => patchUrl({ page: String(p) }),
        }}
      />

      {isAdmin && editing && <InventoryEditModal row={editing} onClose={refresh => {
        setEditing(null);
        if (refresh) setRefreshVersion(version => version + 1);
      }} />}
      </Card>
    </>
  );
}

interface EditValues {
  manual_qty: number | null;
  safety_stock: number | null;
  reason: string;
}

function InventoryEditModal({ row, onClose }: {
  row: WhRow & { pn_std: string };
  onClose: (refresh: boolean) => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<EditValues>();
  const writing = useRef(false);
  const [pending, setPending] = useState<"save" | "clear">();
  const [warning, setWarning] = useState<string | undefined>(
    row.edit_revision ? undefined : "缺少分仓快照版本，请刷新后再修正。",
  );
  const blocked = !!pending || !!warning;

  function close() {
    if (!writing.current) onClose(!!warning);
  }

  async function submit(action: "save" | "clear") {
    if (writing.current || blocked || !row.edit_revision) return;
    writing.current = true;
    setPending(action);
    try {
      let change;
      if (action === "clear") {
        change = { clear_override: true, reason: "撤销人工修正" };
      } else {
        const values = await form.validateFields().catch(() => null);
        if (!values) return;
        const manual = values.manual_qty != null && values.manual_qty !== row.manual_qty;
        const safety = values.safety_stock != null && values.safety_stock !== row.safety_stock;
        if (!manual && !safety) {
          message.info("数量和安全库存均未改动");
          return;
        }
        change = {
          ...(manual && { manual_qty: values.manual_qty }),
          ...(safety && { safety_stock: values.safety_stock }),
          reason: values.reason.trim(),
        };
      }
      await api.put(`/inventory/${row.id}`, { ...change, expected_revision: row.edit_revision });
      message.success(action === "clear" ? "已撤销人工修正，恢复源系统数量" : "已保存修正并记录审计");
      onClose(true);
    } catch (error) {
      const { status, message: detail } = parseApiError(error);
      if (status === 409 || status === 404) {
        setWarning("分仓库存已变化，本次未保存。请保留所需输入，关闭并刷新后重新核对。");
      } else if (!status || status >= 500 || status === 408) {
        setWarning("未确认操作结果。请关闭并刷新，先核对最新库存，避免重复提交。");
      } else {
        message.error(detail);
      }
    } finally {
      writing.current = false;
      setPending(undefined);
    }
  }

  return (
    <Modal open title={<div style={{ paddingRight: 28, overflowWrap: "anywhere" }}>
      修正库存 · {row.pn_std} @ {row.warehouse}
    </div>}
      onCancel={close} closable={!pending} keyboard={!pending} maskClosable={!pending}
      footer={<Space wrap>
        {row.is_qty_overridden && (
          <Button danger loading={pending === "clear"} disabled={blocked}
            onClick={() => void submit("clear")}>撤销人工修正</Button>
        )}
        <Button disabled={!!pending} onClick={close}>{warning ? "关闭并刷新" : "取消"}</Button>
        <Button type="primary" loading={pending === "save"} disabled={blocked}
          onClick={() => void submit("save")}>保存修正</Button>
      </Space>}
    >
      <Alert type={warning ? "warning" : "info"} showIcon style={{ marginBottom: 12 }}
        message={warning ?? "修正快照数量会改变期初和动态可用数量。数量留空时保留原值。"} />
      <Form form={form} layout="vertical" disabled={!!pending}
        initialValues={{ manual_qty: row.manual_qty, safety_stock: row.safety_stock, reason: "" }}>
        <Form.Item label={`人工修正数量（源系统数量 ${row.source_qty}）`} name="manual_qty">
          <InputNumber style={{ width: "100%" }} min={0} />
        </Form.Item>
        <Form.Item label="安全库存" name="safety_stock">
          <InputNumber style={{ width: "100%" }} min={0} />
        </Form.Item>
        <Form.Item label="修改原因" name="reason"
          rules={[{ required: true, whitespace: true, message: "请填写修改原因（写入审计）" }]}>
          <Input.TextArea rows={2} placeholder="如：盘点差异修正" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
