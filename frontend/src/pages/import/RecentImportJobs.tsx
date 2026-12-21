import { useEffect, useRef, useState } from "react";
import { Alert, Button, Modal, Space, Table, Tag } from "antd";
import api from "../../api";
import { formatBusinessDateTime } from "../../utils/date";

export const jobStatus: Record<string, { label: string; color: string }> = {
  processing: { label: "进行中", color: "blue" },
  done: { label: "全部完成", color: "green" },
  partial: { label: "部分成功", color: "orange" },
  failed: { label: "失败", color: "red" },
};

interface JobSummary {
  id: number; status: string; mode: string; total_files: number;
  done_files: number; error_files: number; note: string | null;
}

export interface JobBatch {
  id: number; filename: string; file_type: string; status: string;
  rows_total: number; rows_inserted: number; rows_skipped: number; rows_error: number;
}

export interface JobFile {
  position: number; filename: string; status: "pending" | "processing" | "done" | "failed";
  batch_id: number | null; note: string | null;
}

export interface ImportJob extends JobSummary {
  batches: JobBatch[];
  files?: JobFile[];
}
interface RecentJob extends JobSummary {
  created_by: string | null;
  created_at: string;
}

export default function RecentImportJobs({ onOpen, onClose }: {
  onOpen: (job: ImportJob) => void; onClose: () => void;
}) {
  const [jobs, setJobs] = useState<RecentJob[]>([]);
  const [loading, setLoading] = useState(true);
  const [opening, setOpening] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const detail = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    api.get<RecentJob[]>("/import/jobs", { signal: controller.signal }).then(({ data }) => {
      if (!controller.signal.aborted) setJobs(data);
    }).catch(() => {
      if (!controller.signal.aborted) setError("读取作业列表失败");
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => { controller.abort(); detail.current?.abort(); };
  }, [revision]);

  const openJob = async (id: number) => {
    if (detail.current) return;
    const controller = new AbortController();
    detail.current = controller;
    setOpening(id);
    setError("");
    try {
      const { data } = await api.get<ImportJob>(`/import/jobs/${id}`, { signal: controller.signal });
      if (!controller.signal.aborted) onOpen(data);
    } catch {
      if (!controller.signal.aborted) setError(`读取作业 #${id} 失败，请重新打开`);
    } finally {
      if (!controller.signal.aborted) {
        detail.current = null;
        setOpening(null);
      }
    }
  };

  return <Modal open title="最近导入作业" onCancel={onClose} footer={null} width={760}>
    {error && <Alert type="error" showIcon message={error}
      action={<Button size="small" onClick={() => setRevision((value) => value + 1)}>刷新列表</Button>} />}
    <Table<RecentJob> rowKey="id" size="small" loading={loading} dataSource={jobs} pagination={{ pageSize: 10 }}
      scroll={{ x: 540 }} columns={[
        { title: "作业", dataIndex: "id", render: (id: number) => <Button type="link"
          aria-label={`查看导入作业 #${id}`} loading={opening === id} disabled={opening !== null && opening !== id}
          onClick={() => void openJob(id)}>#{id}</Button> },
        { title: "提交时间", dataIndex: "created_at", render: (time: string) => formatBusinessDateTime(time) },
        { title: "提交人", dataIndex: "created_by" },
        { title: "进度", key: "progress", render: (_, row) => <Space>
          <Tag color={jobStatus[row.status]?.color}>{jobStatus[row.status]?.label ?? row.status}</Tag>
          <span>{row.done_files + row.error_files} / {row.total_files}</span></Space> },
      ]} />
  </Modal>;
}
