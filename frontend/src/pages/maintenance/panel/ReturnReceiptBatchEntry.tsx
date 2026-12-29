import { Alert, Button, Input, Modal, Select, Space, Table, Tag, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { type ReceiptReturnType } from "../../../api/maintenanceOperations";
import { returnTypeLabel, returnTypeOptions } from "./returnReceiptType";
import {
  PN_MAX, SN_MAX, SERIALS_MAX, QTY_PREFIX, type BatchLine, type ResultRow,
} from "./receipts/batchEntry";
import { useBatchEntry, type BatchEntryProps } from "./receipts/useBatchEntry";

export { parseBatchText, validateLineConstraints } from "./receipts/batchEntry";

const { Text } = Typography;

/**
 * 批量录入返还（v1.36 批量返还登记）：
 * 粘贴多行 → 预览校验（本地约束镜像）→ 逐条登记（行级稳定幂等键）→ 结果表。
 * 部分失败语义：每行独立成败；失败/未知行单独重试（直接复用保存的 key+冻结 payload 走幂等
 * 重放），成功行锁定不可再提交。关闭只隐藏不清结果：重开可继续同批重试，「新批次」显式清空。
 */
export default function ReturnReceiptBatchEntry(props: BatchEntryProps) {
  const {
    open, openModal, close, startNewBatch, phase, setPhase, submitting, submitAll,
    text, setText, returnTypes, setReturnTypes, sourceOrderId, setSourceOrderId, candidates,
    lines, lineError, validLines, errorCount, missingTypes, totalQty, capacityError,
    interrupted, results, retryable, hasPending, hasUnknown, sessionChanged,
  } = useBatchEntry(props);

  const resultColumns: ColumnsType<ResultRow> = [
    { title: "PN", dataIndex: "pn" },
    { title: "提交时返还类型", dataIndex: ["fingerprint", "returnType"], width: 148, render: returnTypeLabel },
    { title: "数量", dataIndex: "qty", width: 80 },
    {
      title: "结果", dataIndex: "status", width: 110,
      render: (status: ResultRow["status"]) => status === "ok" ? <Tag color="green">已登记</Tag>
        : status === "replayed" ? <Tag color="blue">幂等重放</Tag>
        : status === "unknown" ? <Tag color="orange">结果未知</Tag>
        : status === "pending" ? <Tag color="default">提交中…</Tag>
        : <Tag color="red">失败</Tag>,
    },
    { title: "说明", dataIndex: "detail" },
  ];

  const previewColumns: ColumnsType<BatchLine> = [
    { title: "PN", dataIndex: "pn" },
    {
      title: "返还类型（必选）", width: 176,
      render: (_v, line, index) => lineError(line) ? "—" : (
        <Select<ReceiptReturnType>
          aria-label={`第 ${index + 1} 行返还类型`}
          placeholder="请选择返还类型"
          style={{ width: "100%" }}
          value={returnTypes[line.key]}
          options={returnTypeOptions}
          onChange={(value) => setReturnTypes((prev) => ({ ...prev, [line.key]: value }))}
        />
      ),
    },
    {
      title: "SN", dataIndex: "serials", width: 300,
      render: (serials: string[]) => serials.length
        ? <Text style={{ fontSize: 12, wordBreak: "break-all" }}>{serials.join("、")}</Text>
        : "—",
    },
    {
      title: "数量", dataIndex: "qty", width: 80,
      render: (_v, line) => lineError(line) ? "—" : (line.serials.length || line.qty),
    },
    {
      title: "校验", dataIndex: "error", width: 260,
      render: (_v, line) => {
        const problem = lineError(line);
        return problem
          ? <Text type="danger" style={{ fontSize: 12 }}>{problem}</Text>
          : <Tag color="green">通过</Tag>;
      },
    },
  ];

  const validCount = validLines.length;
  const footer =
    phase === "input" ? [
      <Button key="cancel" onClick={close}>取消</Button>,
      <Button key="next" type="primary" disabled={lines.length === 0}
        onClick={() => setPhase("preview")}>解析预览</Button>,
    ]
    : phase === "preview" ? [
      <Button key="back" onClick={() => setPhase("input")}>返回修改</Button>,
      <Button key="submit" type="primary"
        disabled={candidates.denied || validCount === 0 || !!capacityError || missingTypes > 0}
        onClick={() => { void submitAll(false); }}>
        {`登记 ${validCount} 条`}
      </Button>,
    ]
    : retryable > 0 ? [
      <Button key="new" disabled={submitting || hasUnknown} onClick={startNewBatch}>新批次</Button>,
      <Button key="close" disabled={submitting} onClick={close}>关闭</Button>,
      <Button key="retry" type="primary" loading={submitting} disabled={candidates.denied}
        onClick={() => { void submitAll(true); }}>{`重试 ${retryable} 条`}</Button>,
    ]
    : [
      <Button key="new" disabled={submitting || hasUnknown} onClick={startNewBatch}>新批次</Button>,
      <Button key="close" type="primary" loading={submitting} onClick={close}>关闭</Button>,
    ];

  if (props.blocked) return null;
  if (sessionChanged) {
    return <Alert type="warning" message="登录或权限已变化，批量登记已停止。请核对已提交的返还记录。" />;
  }
  return (
    <>
      <Button
        size="small"
        onClick={openModal}
      >
        批量录入
      </Button>
      <Modal
        open={open}
        title="批量录入返还（每行一个 PN）"
        width={940}
        destroyOnHidden
        maskClosable={!submitting}
        keyboard={!submitting}
        footer={footer}
        onCancel={() => { close(); }}
      >
        {candidates.error ? <Alert type="warning" showIcon message={candidates.error} action={<Button size="small" onClick={candidates.retry}>重新加载需求单</Button>} /> : null}
        {phase !== "results" ? <Space direction="vertical" size={8} style={{ width: "100%", marginBottom: 12 }}>
          <Text>本批需求单（可选；全部行使用同一关联）</Text>
          <Select
            aria-label="本批需求单（可选）"
            allowClear
            showSearch
            optionFilterProp="label"
            onSearch={candidates.searchLabels}
            onOpenChange={candidates.onOpenChange}
            popupRender={candidates.popupRender}
            style={{ width: "100%" }}
            value={candidates.denied ? undefined : sourceOrderId ?? undefined}
            onChange={(value) => setSourceOrderId(value ?? null)}
            loading={candidates.loading}
            key={String(candidates.denied)}
            disabled={phase !== "input" || candidates.denied}
            placeholder="不选则独立保留为项目未关联实收"
            options={candidates.options}
          />
          {capacityError ? <Alert type="error" showIcon message={capacityError} /> : null}
          <Text type="secondary">所选需求单按本批合计数量检查可录额度；每行独立保存，失败后可重试。</Text>
        </Space> : null}
        {phase === "input" ? (
          <Space direction="vertical" size={8} style={{ width: "100%" }}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              每行一个 PN，支持从 Excel 直接粘贴。格式：<code>PN,SN1,SN2…</code>（数量自动=SN 数）
              或 <code>PN,{QTY_PREFIX}数量</code>（无 SN 的纯数量）。纯数字/前导零一律按 SN 处理。
              空行忽略；# 开头为注释。约束：PN ≤{PN_MAX} 字符、SN ≤{SN_MAX} 字符、单行 SN ≤{SERIALS_MAX} 条。
            </Text>
            <Input.TextArea
              rows={10}
              value={text}
              onChange={(event) => {
                setText(event.target.value);
                setReturnTypes({});
              }}
              placeholder={`PN-1001,SN-A001,SN-A002\nPN-1002,${QTY_PREFIX}3\n# 注释行`}
              autoFocus
            />
          </Space>
        ) : phase === "preview" ? (
          <Space direction="vertical" size={8} style={{ width: "100%" }}>
            {errorCount > 0 ? (
              <Alert
                type="warning"
                showIcon
                message={`${errorCount} 行有误不会登记`
                  + (validCount > 0 ? `，其余 ${validCount} 行（合计 ${totalQty} 件）将继续` : "")}
              />
            ) : (
              <Alert type="success" showIcon message={`共 ${lines.length} 行，合计 ${totalQty} 件`} />
            )}
            {validCount > 0 && (
              <Space wrap>
                <Text>{missingTypes ? `还有 ${missingTypes} 行待选返还类型` : "返还类型已选齐"}</Text>
                {returnTypeOptions.map(({ value, label }) => (
                  <Button key={value} onClick={() => setReturnTypes(Object.fromEntries(validLines.map((line) => [line.key, value])))}>
                    全部设为{label}
                  </Button>
                ))}
              </Space>
            )}
            <Table<BatchLine>
              size="small"
              rowKey="key"
              pagination={false}
              dataSource={lines}
              columns={previewColumns}
              scroll={{ x: 896, y: 360 }}
            />
          </Space>
        ) : interrupted ? (
          <Alert type="warning" showIcon
            message="访问受限，已停止发送剩余行。恢复权限后请使用原批次重试。"
            description={hasUnknown ? <><Tag color="orange">结果未知</Tag>此前未确认的登记仍按未知处理，重试将复用原幂等键。</> : undefined}
          />
        ) : (
          <Space direction="vertical" size={8} style={{ width: "100%" }}>
            {retryable > 0 && !hasPending ? (
              <Alert
                type="warning"
                showIcon
                message={`有 ${retryable} 条失败/结果未知：点「重试 ${retryable} 条」仅重试这些行`
                  + `（原样复用已保存的幂等键，服务器侧不会重复登记），成功行已锁定不可再提交。`
                  + `关闭窗口会保留本批结果与重试身份，重开可继续。`
                  + (hasUnknown
                    ? `存在「结果未知」行：「新批次」已禁用——请先点「重试」用原幂等键核对出确定结果，再开新批次。`
                    : `「新批次」将清空以上身份。`)}
              />
            ) : null}
            <Table<ResultRow>
              size="small"
              rowKey="idempotencyKey"
              pagination={false}
              dataSource={results}
              columns={resultColumns}
              scroll={{ x: 788, y: 360 }}
            />
          </Space>
        )}
      </Modal>
    </>
  );
}
