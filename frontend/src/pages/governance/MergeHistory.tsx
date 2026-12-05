import { useEffect, useState } from "react";
import { Alert, App, Button, Popconfirm, Space, Tag } from "antd";
import type { ColumnsType } from "antd/es/table";
import api from "../../api";
import { readPermissionMap } from "../../nav";
import ResizableTable from "../../components/ResizableTable";
import { formatBusinessDateTime } from "../../utils/date";
import { parseApiError } from "../../utils/apiError";

export interface RecomputeJob {
  merge_log_id: number;
  version: number;
  operation: "merge" | "unmerge";
  status: "pending" | "running" | "failed" | "succeeded" | "skipped";
  attempts: number;
  error: string | null;
}

interface MergeRow {
  merge_log_id: number;
  source_pn: string | null;
  target_pn: string | null;
  reason: string | null;
  created_by: string | null;
  created_at: string;
  reverted: boolean;
  affected_counts: Record<string, number>;
  recompute_job?: RecomputeJob | null;
}

const jobStatus = {
  pending: { text: "等待重算", color: "gold" },
  running: { text: "正在重算", color: "blue" },
  failed: { text: "重算失败", color: "red" },
  succeeded: { text: "重算完成", color: "green" },
  skipped: { text: "已跳过重算", color: "default" },
};

export function recomputeStatusText(job?: RecomputeJob | null) {
  return job ? jobStatus[job.status].text : "暂无重算记录";
}

function canManageGovernance() {
  return localStorage.getItem("role") === "admin" || readPermissionMap()?.page_governance === true;
}

export default function MergeHistory({ active, onChanged }: { active: boolean; onChanged: () => void }) {
  const { message } = App.useApp();
  const [rows, setRows] = useState<MergeRow[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [acting, setActing] = useState<number | null>(null);
  const refresh = () => setRevision(value => value + 1);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      try {
        const { data } = await api.get<{items: MergeRow[]; total: number}>("/governance/merges", {
          params: { page, page_size: 20 }, signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        setRows(data.items);
        setTotal(data.total);
        setLoadError("");
        if (data.items.some(({ recompute_job }) => recompute_job?.status === "pending" || recompute_job?.status === "running")) {
          timer = setTimeout(load, 4000);
        } else if (timer !== undefined) {
          onChanged();
        }
      } catch (e) {
        if (controller.signal.aborted) return;
        const info = parseApiError(e, "无法刷新合并历史，请重新加载。");
        setLoadError(info.message);
        if (info.kind === "permission") {
          setRows([]);
          setTotal(0);
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    };
    setLoading(true);
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [active, page, revision, onChanged]);

  const unmerge = async (id: number) => {
    setActing(id);
    try {
      const { data } = await api.post<{recompute_job?: RecomputeJob}>("/governance/parts/unmerge", { merge_log_id: id, async_recompute: true });
      message.success(`已回滚合并，${recomputeStatusText(data.recompute_job)}`);
      refresh();
      onChanged();
    } catch (e) {
      message.error(parseApiError(e, "回滚失败").message);
    } finally { setActing(null); }
  };

  const retry = async (job: RecomputeJob) => {
    if (!canManageGovernance()) return;
    setActing(job.merge_log_id);
    try {
      const { data } = await api.post<RecomputeJob>(`/governance/merges/${job.merge_log_id}/recompute/retry`, { version: job.version });
      message.info(recomputeStatusText(data));
    } catch (e) {
      message.error(parseApiError(e, "提交重试失败，请核对最新状态").message);
    } finally {
      refresh();
      setActing(null);
    }
  };

  const cols: ColumnsType<MergeRow> = [
    { title: "#", dataIndex: "merge_log_id", width: 60 },
    { title: "源型号（已并入）", dataIndex: "source_pn", width: 200 },
    { title: "目标型号", dataIndex: "target_pn", width: 200, render: (v) => <b>{v}</b> },
    { title: "受影响", key: "aff", width: 160,
      render: (_, r) => {
        const c = r.affected_counts || {};
        const parts = [
          c.f_sales_line_ids ? `销${c.f_sales_line_ids}` : "",
          c.f_purchase_line_ids ? `采${c.f_purchase_line_ids}` : "",
          c.inventory_ids ? `存${c.inventory_ids}` : "",
        ].filter(Boolean);
        return <span style={{ color: "var(--mb-text-3)" }}>{parts.join(" / ") || "-"}</span>;
      } },
    { title: "重算状态", key: "recompute", width: 200, render: (_, row) => {
      const job = row.recompute_job;
      if (!job) return recomputeStatusText(job);
      return <Space size={4} wrap>
        <Tag color={jobStatus[job.status].color}>{job.operation === "unmerge" ? "回滚后" : "合并后"}{recomputeStatusText(job)}</Tag>
        {job.status === "failed" && <>
          {job.error && <span>{job.error}</span>}
          {canManageGovernance() && <Button type="link" size="small" loading={acting === row.merge_log_id}
            disabled={acting !== null || loading || !!loadError} onClick={() => retry(job)}>重试重算</Button>}
        </>}
      </Space>;
    } },
    { title: "原因", dataIndex: "reason", ellipsis: true },
    { title: "操作人", dataIndex: "created_by", width: 90 },
    { title: "时间", dataIndex: "created_at", width: 160,
      render: (v: string) => formatBusinessDateTime(v) },
    { title: "操作", width: 110, fixed: "right",
      render: (_, r) => r.reverted
        ? <Tag>已回滚</Tag>
        : <Popconfirm okText="确认回滚" cancelText="取消" title={`回滚「${r.source_pn} → ${r.target_pn}」？历史归属将还原，系统会提交重算任务。`}
            onConfirm={() => unmerge(r.merge_log_id)}>
            <Button size="small" danger loading={acting === r.merge_log_id} disabled={acting !== null || loading || !!loadError}>回滚</Button>
          </Popconfirm> },
  ];

  return (
    <>
      <p style={{ color: "var(--mb-text-3)", marginBottom: 12 }}>
        回滚会按日志把历史采购、销售和库存的归属逐行还原到源型号。建议仅回滚最近一次误操作。
      </p>
      {loadError && <Alert type="warning" showIcon message={loadError}
        action={<Button size="small" onClick={refresh}>重新加载</Button>} />}
      <ResizableTable storageKey="gov-mergelog" rowKey="merge_log_id" size="small" loading={loading} columns={cols} dataSource={rows}
        scroll={{ x: 1200 }}
        pagination={{ current: page, pageSize: 20, total, showSizeChanger: false, onChange: setPage }} />
    </>
  );
}
