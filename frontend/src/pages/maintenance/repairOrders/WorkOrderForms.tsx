import { useEffect, useState } from "react";
import { Alert, App, Button, Drawer, Form, Input, InputNumber, Modal, Select, Tag } from "antd";
import { DeleteOutlined, PlusOutlined } from "@ant-design/icons";
import type {
  NewRepairLine, RepairAccount, RepairAction, RepairDestination, RepairLine, RepairMode,
  RepairOrder, RepairResult, RepairRole, RepairReturnCandidate,
} from "../../../api/inspectionRepair";
import { formatBusinessDateTime } from "../../../utils/date";
import {
  destinationLabels, fixedDispositionLabel, fixedDispositionQty, legacyDispatch, maxOrderLines, orderLimitHint,
  orderOwner, orderPhase, pendingQty,
} from "./workOrders";
import { CreateDispatch, DispatchPanel } from "./RepairDispatchFields";
import { RepairPnInput } from "./RepairPnInput";
import { SupervisorOrderEditor } from "./SupervisorOrderEditor";
import ReturnSourcePicker from "./ReturnSourcePicker";
import "./workOrderForms.css";

type DialogProps = {
  role: RepairRole;
  user: RepairAccount;
  technicians: RepairAccount[];
  managers?: RepairAccount[];
  trackers?: RepairAccount[];
  busy: boolean;
  saveBlocked?: boolean;
  onRefresh: () => void;
  onClose: () => void;
  onAction: (action: RepairAction, version?: number) => Promise<boolean>;
};

type CreateLine = NewRepairLine & { sourceHeadNo?: string; sourceAvailableQty?: number };
type CreateValues = {
  lines: CreateLine[];
  note?: string;
  mode: RepairMode;
  manager?: string;
  assignee?: string;
};

const results = { fixed: "修好", unfixed: "没修好" } as const;
const methods = { internal: "委内维修", external: "委外维修" } as const;

export function CreateOrderModal({ role, user, managers, trackers, busy, saveBlocked, onClose, onAction, onRefresh }: DialogProps) {
  const [form] = Form.useForm<CreateValues>();
  const { modal } = App.useApp();
  const mode = Form.useWatch("mode", form);
  const lines = Form.useWatch("lines", form);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    if (!mode) return;
    const field = mode === "internal" ? "manager" : "assignee";
    const selected = form.getFieldValue(field);
    const people = mode === "internal" ? managers : trackers;
    if (selected && !people?.some(person => person.username === selected)) {
      form.setFields([{ name: field, value: undefined, errors: ["原人选已无法接单，请重新选择。"] }]);
    }
  }, [mode, form, managers, trackers]);
  const supervisor = role === "supervisor";
  const selected = new Map<string, CreateLine>();
  for (const line of lines ?? []) if (line?.sourceReceiptId) selected.set(line.sourceReceiptId, line);
  if (role !== "sales" && !supervisor) return null;

  async function save(values: CreateValues) {
    const created = await onAction({
      type: "create", mode: values.mode,
      lines: values.lines.map(({ pn, description, qty, sourceReceiptId, sourceVersion }) => ({
        pn: pn.trim(), description: description?.trim() ?? "", qty,
        ...(sourceReceiptId ? { sourceReceiptId, sourceVersion } : {}),
      })),
      note: values.note?.trim() ?? "",
      ...(values.mode === "internal" ? { manager: values.manager } : { assignee: values.assignee }),
    });
    if (created) onClose();
    else setRefresh(value => value + 1);
  }

  function pickSource(candidate: RepairReturnCandidate) {
    const draft = form.getFieldValue("lines") as CreateLine[] | undefined;
    const source = {
      pn: candidate.pn,
      description: candidate.description ?? "",
      qty: 1,
      sourceReceiptId: candidate.receiptId,
      sourceVersion: candidate.version,
      sourceHeadNo: candidate.headNo ?? "未登记来源单号",
      sourceAvailableQty: candidate.availableQty,
    };
    const prior = selected.get(candidate.receiptId);
    if (prior && (prior.sourceVersion !== candidate.version || prior.sourceAvailableQty !== candidate.availableQty)) {
      // 同一来源可能被引用多次。更新时保留各条实际送修量。
      form.setFieldValue("lines", draft?.map(line => line.sourceReceiptId === candidate.receiptId
        ? { ...source, qty: line.qty } : line));
      return;
    }
    const first = draft?.[0];
    if (draft?.length === 1 && !first?.pn && !first?.description && first?.qty === 1) {
      form.setFieldValue(["lines", 0], source);
      return;
    }
    if (draft && draft.length >= maxOrderLines) return;
    form.setFieldValue("lines", [...(draft ?? []), source]);
  }

  function cancel() {
    if (busy) return;
    if (!form.isFieldsTouched() && !selected.size) return onClose();
    modal.confirm({
      title: "放弃这张未提交的维修单？", okText: "放弃草稿", cancelText: "继续填写", onOk: onClose,
    });
  }

  return (
    <Modal title="创建维修单" open width={supervisor ? 1100 : 700} maskClosable={false} onCancel={cancel}
      footer={<><Button disabled={busy} onClick={cancel}>取消</Button><Button type="primary" loading={busy} disabled={saveBlocked} onClick={() => form.submit()}>创建维修单</Button></>}>
      {saveBlocked && <Alert type="error" showIcon message="刷新失败，请重试后再提交。"
        action={<Button disabled={busy} onClick={onRefresh}>重新加载人员和维修单</Button>} />}
      <Form form={form} name="repair-order-create" layout="vertical" disabled={busy} onFinish={save}
        className="wo-form" initialValues={{ lines: [{ qty: 1 }] }}>
        <div className={supervisor ? "wo-create-layout" : undefined}>
          {supervisor && <ReturnSourcePicker onPick={pickSource}
            selected={selected} refresh={refresh} busy={busy} atLimit={(lines?.length ?? 0) >= maxOrderLines} />}
          <div className="wo-create-details">
            <div className="wo-form-section-heading"><h3>维修明细</h3><span>建单人 {user.displayName || user.username}</span></div>
            <Form.List name="lines">
              {(fields, { add, remove }) => <>
                {fields.map(({ key, name }) => {
                const line = lines?.[name];
                const source = line?.sourceReceiptId
                  ? <p className="wo-source-label">维保返还 {line.sourceHeadNo} · 参考 {line.sourceAvailableQty} 件</p> : null;
                return <div className="wo-entry" key={key}>
                  <div className="wo-entry-head"><strong>任务条 {name + 1}</strong>
                    {(fields.length > 1 || source) && <Button type="text" size="small" icon={<DeleteOutlined />}
                      aria-label={`移除第 ${name + 1} 条明细`} onClick={() => fields.length > 1
                        ? remove(name) : form.setFieldValue(["lines", name], { qty: 1, pn: "", description: "" })}>移除</Button>}
                  </div>
                  {source}
                  <div className="wo-entry-grid">
                    <Form.Item name={[name, "pn"]} label="备件 PN"
                      rules={[{ required: true, whitespace: true, message: "请填写备件 PN" }]}>
                      <RepairPnInput readOnly={!!source} disabled={busy} />
                    </Form.Item>
                    <Form.Item name={[name, "description"]} label="备件描述">
                      <Input placeholder="填写型号或描述" maxLength={256} readOnly={!!source} />
                    </Form.Item>
                    <Form.Item name={[name, "qty"]} label="数量" rules={[
                      { required: true, message: "请填写数量" },
                      { type: "integer", min: 1, max: 2147483647, message: "请输入 1 至 2147483647 之间的整数" },
                    ]}>
                      <InputNumber step={1} inputMode="numeric" />
                    </Form.Item>
                  </div>
                </div>;
              })}
                <Button icon={<PlusOutlined />} disabled={busy || fields.length >= maxOrderLines}
                  onClick={() => add({ qty: 1 })}>添加手工任务条</Button>
                {fields.length >= maxOrderLines && <p className="wo-note">{orderLimitHint}</p>}
              </>}
            </Form.List>
            <div className="wo-form-section-heading"><h3>任务派发</h3></div>
            <CreateDispatch mode={mode} managers={managers} trackers={trackers} />
            <Form.Item name="note" label="备注"><Input.TextArea autoSize={{ minRows: 2, maxRows: 5 }} maxLength={1000} placeholder="可填写故障现象或维修要求" /></Form.Item>
          </div>
        </div>
      </Form>
    </Modal>
  );
}

function ResultEditor({ order, index, line, busy, onAction }: {
  order: RepairOrder; index: number; line: RepairLine; busy: boolean; onAction: DialogProps["onAction"];
}) {
  const [fixed, setFixed] = useState<number | null>(null);
  const [unfixed, setUnfixed] = useState<number | null>(null);
  const remaining = line.qty - line.fixed - line.unfixed;
  const submitted = (fixed ?? 0) + (unfixed ?? 0);

  async function save() {
    if (await onAction({ type: "result", id: order.id, line: index, fixed: fixed ?? 0, unfixed: unfixed ?? 0 }, order.version)) {
      setFixed(null);
      setUnfixed(null);
    }
  }

  return (
    <div className="wo-line-form">
      <div className="wo-quantities">
        <label>本次修好数量<InputNumber disabled={busy} min={0} max={remaining} precision={0} aria-label="本次修好数量" placeholder="0" value={fixed} onChange={setFixed} /></label>
        <label>本次没修好数量<InputNumber disabled={busy} min={0} max={remaining} precision={0} aria-label="本次没修好数量" placeholder="0" value={unfixed} onChange={setUnfixed} /></label>
      </div>
      {submitted > remaining && <p role="alert" className="wo-invalid">本次合计 {submitted} 件，剩余可登记 {remaining} 件。</p>}
      <Button type="primary" loading={busy} disabled={submitted < 1 || submitted > remaining} onClick={save}>
        登记维修结果
      </Button>
    </div>
  );
}

function DispositionEditor({ order, index, result, available, busy, onAction }: {
  order: RepairOrder; index: number; result: RepairResult; available: number; busy: boolean; onAction: DialogProps["onAction"];
}) {
  const [kind, setKind] = useState<RepairDestination>();
  const [qty, setQty] = useState<number | null>(null);
  async function save() {
    if (kind && qty && await onAction({ type: "dispose", id: order.id, line: index, result, kind, qty }, order.version)) {
      setQty(null);
      setKind(undefined);
    }
  }
  const options = (result === "fixed" ? ["company", "shop"] as const : ["company", "shop", "retry"] as const)
    .map((value) => ({ value, label: destinationLabels[value] }));

  return (
    <div className="wo-dispose-row">
      <strong>{results[result]} · 待分 {available} 件</strong>
      <div className="wo-quantities">
        <label>去向<Select disabled={busy} aria-label={`${results[result]}件去向`} placeholder="选择去向" value={kind} onChange={setKind} options={options} /></label>
        <label>本次数量<InputNumber disabled={busy} aria-label={`${results[result]}件去向数量`} min={1} max={available} precision={0} value={qty} onChange={setQty} /></label>
      </div>
      <Button loading={busy} disabled={!kind || !qty || qty < 1 || qty > available} onClick={save}>登记去向</Button>
    </div>
  );
}

const routeLabels: Record<RepairOrder["route"], string> = {
  pool: "公共池待领", direct: "销售直接派发", assigned: "主管分配", claimed: "公共池自领",
  managed: "委内总管派工", external: "委外直接跟进",
};

export function OrderDrawer({ order, draftRevision, readError, role, user, technicians, managers, trackers, busy, saveBlocked, conflictedVersion, onClose, onAction, onRefresh }: DialogProps & {
  order: RepairOrder;
  draftRevision: number;
  readError?: string;
  conflictedVersion?: number;
}) {
  const { modal } = App.useApp();
  const [editing, setEditing] = useState<RepairOrder | null>(null);
  const phase = orderPhase(order);
  const mine = phase === "in_progress" && order.assignee === user.username
    && (role === "technician" || (role === "tracker" && order.mode === "external"));
  const admin = role === "admin";
  const owner = orderOwner(order);
  const visibleLines = order.lines.map((line, index) => ({ line, index: line.lineIndex ?? index }));
  const returnTo = order.route === "managed" ? "委内总管" : order.route === "external" ? "建单人" : "主管";
  const versionKey = `${order.id}-${order.version}`;
  const lostManager = phase === "needs_dispatch" && order.route === "managed" && order.manager;
  const lostAssignee = order.assignee && (phase === "awaiting_engineer"
    || (phase === "needs_dispatch" && order.route === "external"));

  function confirmReturn() {
    modal.confirm({
      title: `将整张维修单退回${returnTo}？`,
      content: `已登记的修好和没修好数量会保留，剩余数量交由${returnTo}处理。`
        + (order.route === "managed" ? "若委内总管已无法接单，由建单人或维修主管补派。" : ""),
      okText: `确认退回${returnTo}`,
      cancelText: "继续办理",
      onOk: async () => { if (await onAction({ type: "return", id: order.id }, order.version)) onClose(); },
    });
  }

  return (
    <Drawer open onClose={() => { if (!busy) onClose(); }} width="min(100%, 660px)" title={`维修单 · ${order.id}`}>
      <div className="wo-detail">
        {saveBlocked && <Alert type="error" showIcon message={readError || "刷新失败，请重试后再提交。"}
          action={<Button disabled={busy} onClick={onRefresh}>重新加载人员和维修单</Button>} />}
        <dl className="wo-detail-meta">
          <div><dt>建单人</dt><dd>{order.creatorName || order.creator}</dd></div>
          <div><dt>{phase === "completed" ? "办理记录" : "当前负责人"}</dt><dd>{owner}</dd></div>
          {order.route === "managed" && <div><dt>委内总管</dt><dd>{lostManager ? "待补派" : order.managerName || order.manager || "待补派"}</dd></div>}
          <div><dt>整单维修方式</dt><dd>{order.mode ? methods[order.mode] : "待主管补录"}</dd></div>
          <div><dt>原派发方式</dt><dd>{routeLabels[order.route]}</dd></div>
          <div><dt>创建时间</dt><dd>{formatBusinessDateTime(order.createdAt)}</dd></div>
        </dl>
        {!admin && order.repairSource && <p className="wo-note"><strong>二次维修来源</strong> {order.repairSource.orderId} · 第 {order.repairSource.line + 1} 条</p>}
        {!admin && order.note && <p className="wo-note"><strong>建单备注</strong> {order.note}</p>}
        {phase === "returned" && <p className="wo-note">已退回{returnTo}，剩余任务待重新分配。</p>}
        {!admin && phase === "needs_dispatch" && legacyDispatch(order) &&
          <p className="wo-note">原承办人 {order.assigneeName || order.assignee} 已无法接单，请由维修主管编辑维修单改派承接人。</p>}
        {!admin && lostManager && <p className="wo-note">原委内总管 {order.managerName || order.manager} 已无法接单，请由建单人或维修主管更换总管。</p>}
        {!admin && lostAssignee && <p className="wo-note">原承办人 {order.assigneeName || order.assignee} 已无法接单，请由{order.mode === "internal" ? "委内总管" : "建单人或维修主管"}重新分配。</p>}
        <div className="wo-order-actions">
          {mine && <Button loading={busy} disabled={saveBlocked} onClick={confirmReturn}>
            {returnTo === "主管" ? "我修不好，退回主管" : `退回${returnTo}`}
          </Button>}
          {role === "supervisor" && <Button disabled={busy || saveBlocked} onClick={() => setEditing(order)}>编辑维修单</Button>}
        </div>
        {order.route === "pool" && phase === "pool" && role === "technician" &&
          <Button type="primary" loading={busy} disabled={saveBlocked} onClick={() => void onAction({ type: "claim", id: order.id }, order.version)}>领取任务</Button>}
        <DispatchPanel key={versionKey} order={order} user={user} role={role} technicians={technicians}
          managers={managers} trackers={trackers} busy={busy} saveBlocked={saveBlocked} onAction={onAction} />
        <div className="wo-form-section-heading"><h3>{admin ? "待分配去向" : "维修明细"}</h3><span>共 {visibleLines.length} 条</span></div>
        {visibleLines.map(({ line, index }) => {
          const remaining = line.qty - line.fixed - line.unfixed;
          const dispositions = line.dispositions ?? [];
          const taggedQty = fixedDispositionQty(line);
          return (
            <section className="wo-detail-line" key={`${draftRevision}-${index}`} aria-label={`任务条 ${index + 1} ${line.pn}`}>
              <div className="wo-line-heading">
                <h4>{line.pn}</h4>
                {!admin && <Tag>{line.qty} 件</Tag>}
                {taggedQty > 0 && <Tag color="green">{fixedDispositionLabel} {taggedQty} 件</Tag>}
              </div>
              {line.description && <p className="wo-line-description">{line.description}</p>}
              {line.sourceHeadNo && <p className="wo-source-label">维保返还 {line.sourceHeadNo}</p>}
              {!admin && <div className="wo-counts"><span>修好 <b>{line.fixed}</b></span><span>没修好 <b>{line.unfixed}</b></span><span>待出结果 <b>{remaining}</b></span></div>}
              {mine && remaining > 0 && <ResultEditor key={remaining} order={order} index={index} line={line} busy={busy || !!saveBlocked} onAction={onAction} />}
              {admin && (["fixed", "unfixed"] as const).map((result) => {
                const available = pendingQty(line, result);
                return available > 0 && <DispositionEditor key={`${result}-${available}`} order={order} index={index} result={result} available={available} busy={busy || !!saveBlocked} onAction={onAction} />;
              })}
              {!admin && dispositions.length > 0 && <div className="wo-dispositions"><strong>已登记去向</strong>
                <ul>{dispositions.map((entry, n) => <li key={n}>{results[entry.result]} · {entry.qty} 件 → {destinationLabels[entry.kind]}
                  {entry.kind === "retry" && entry.retryOrderId && ` · ${entry.retryOrderId}`}
                </li>)}</ul>
              </div>}
            </section>
          );
        })}
        <div className="wo-form-section-heading"><h3>历史负责人</h3></div>
        {order.history?.length ? <ol className="wo-owner-history">
          {order.history.map(({ name, event, at }, index) => {
            const time = new Date(at);
            return <li key={index}>
              <div><strong>{name}</strong><span>{event}</span></div>
              <time dateTime={Number.isNaN(time.getTime()) ? undefined : at}>
                {Number.isNaN(time.getTime()) ? "时间未记录" : formatBusinessDateTime(at)}
              </time>
            </li>;
          })}
        </ol> : <p className="wo-line-description">暂无负责人记录</p>}
        {editing && role === "supervisor" &&
          <SupervisorOrderEditor order={editing} latestOrder={order} technicians={technicians} trackers={trackers} busy={busy}
            saveBlocked={saveBlocked} versionConflict={conflictedVersion === editing.version}
            onAction={onAction} onClose={() => setEditing(null)} onRefresh={onRefresh} />}
      </div>
    </Drawer>
  );
}
