import { useEffect, useState } from "react";
import { Alert, Button, Table, Typography } from "antd";
import { getSkippedImportRows, type PageResult, type SkippedImportRow } from "../api";

const reasons: Record<SkippedImportRow["reason_code"], string> = {
  missing_pn: "缺少 PN",
  missing_grade: "缺少好坏件",
  missing_pn_and_grade: "缺少 PN 和好坏件",
};

export default function SkippedImportRows({ batchId, total }: { batchId: string; total: number }) {
  const [page, setPage] = useState(1);
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<PageResult<SkippedImportRow> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setResult(null); setError(null); setLoading(true);
    getSkippedImportRows(batchId, page, controller.signal)
      .then((value) => { if (!controller.signal.aborted) setResult(value); })
      .catch((reason: unknown) => { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "跳过明细读取失败，请重试"); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [batchId, page, attempt]);

  return <section aria-label="跳过明细">
    <Typography.Title level={5}>跳过明细</Typography.Title>
    <Typography.Paragraph type="secondary">以下为「备件明细」工作表的原行号，仅列出缺少的必填信息。</Typography.Paragraph>
    {error && <Alert className="form-alert" type="error" message={error} showIcon action={<Button onClick={() => setAttempt((value) => value + 1)}>重试跳过明细</Button>} />}
    <Table<SkippedImportRow>
      rowKey="row_number" size="small" loading={loading} dataSource={result?.items || []}
      pagination={{ current: page, pageSize: 20, total: result?.total ?? total, onChange: setPage, showSizeChanger: false, hideOnSinglePage: true }}
      locale={{ emptyText: error ? "跳过明细暂未加载" : "暂无跳过明细" }}
      columns={[
        { title: "Excel 行号", dataIndex: "row_number", render: (value: number) => `第 ${value} 行` },
        { title: "跳过原因", dataIndex: "reason_code", render: (code: SkippedImportRow["reason_code"]) => reasons[code] || "缺少必填信息" },
      ]}
    />
  </section>;
}
