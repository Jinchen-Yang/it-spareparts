import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, App, Button, Checkbox, Empty, Input, Modal, Pagination, Select, Space, Spin, Tabs, Tag } from "antd";
import { PlusOutlined, ReloadOutlined, SearchOutlined } from "@ant-design/icons";
import PageHeader from "../../components/PageHeader";
import {
  applyRepairAction, downloadFixedDispositionWorkbook, getRepairSession, listRepairOrders,
  type RepairAction, type RepairOrder, type RepairRole, type RepairSession, type RepairWriteResponse,
} from "../../api/inspectionRepair";
import { saveBlob } from "../../api/maintenanceWorkbooks";
import { parseApiError } from "../../utils/apiError";
import {
  commandOutcome, newIdempotencyKey,
} from "./repairPoolRules";
import { CreateOrderModal, OrderDrawer } from "./repairOrders/WorkOrderForms";
import { SupervisorOrderEditor } from "./repairOrders/SupervisorOrderEditor";
import WorkOrderAnalytics from "./repairOrders/WorkOrderAnalytics";
import OrderTable from "./repairOrders/OrderTable";
import RepairWarehouseFilter, { type Warehouse } from "./repairOrders/RepairWarehouseFilter";
import {
  fixedDispositionLabel, fixedDispositionOrderQty, isDispatchInbox, orderStage, roleNames, stages, type Stage,
} from "./repairOrders/workOrders";
import "./repairOrders/repairOrdersPage.css";

type Tab = "pool" | "mine" | "analysis";
const tabs = [
  { key: "pool", label: "维修任务池" },
  { key: "mine", label: "我的任务" },
  { key: "analysis", label: "分析" },
];

const actionSuccess: Record<RepairAction["type"], string> = {
  create: "已创建维修单",
  assign: "已分配任务",
  dispatch: "已交给委内总管，等待分配工程师",
  claim: "已领取，可在我的任务办理",
  return: "已退回，已登记结果和负责人记录保留在原单",
  result: "已登记维修结果",
  edit: "已保存修改",
  dispose: "已登记去向",
};
const pageSize = 20;

interface RepairCommand {
  role: RepairRole;
  action: RepairAction;
  version?: number;
  key: string;
}

// 回读必须与本人刚登记的回执一致。去向管理员只看尚未分完的行，行号可能不连续。
function matchesReceipt(orders: RepairOrder[], receipt: RepairWriteResponse) {
  const current = orders.find(order => order.id === receipt.id);
  return current?.version === receipt.version && current.lines.length === receipt.lines.length
    && current.lines.every((line, index) => {
      const saved = receipt.lines[index];
      return line.lineIndex === saved.lineIndex && line.pn === saved.pn && line.qty === saved.qty
        && line.fixed === saved.fixed && line.unfixed === saved.unfixed;
    });
}

const draftsCleared = "未提交的数量和去向已清空，请核对最新维修单后重新填写。";

// 离开维修路由再返回时，仍可用原请求确认结果。只在当前页面进程内保存。
const pendingRepairs = new Map<string, RepairCommand>();

function RepairWorkbench({ session, role, onBusyChange, onSession, onAccessLost }: {
  session: RepairSession;
  role: RepairRole;
  onBusyChange: (busy: boolean) => void;
  onSession: (data: RepairSession) => void;
  onAccessLost: (reason: string) => void;
}) {
  const { message } = App.useApp();
  const [orders, setOrders] = useState<RepairOrder[]>();
  const [readError, setReadError] = useState<string>();
  const [reading, setReading] = useState(true);
  const readController = useRef<AbortController>();
  const [tab, setTab] = useState<Tab>("pool");
  const [warehouse, setWarehouse] = useState<Warehouse>("all");
  const [publicOnly, setPublicOnly] = useState(false);
  const [inboxOnly, setInboxOnly] = useState(role !== "sales");
  const [search, setSearch] = useState("");
  const [stageFilter, setStageFilter] = useState<Stage>();
  const [taggedOnly, setTaggedOnly] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [page, setPage] = useState(1);
  const [createOpen, setCreateOpen] = useState(false);
  const [detailId, setDetailId] = useState("");
  const [editOrder, setEditOrder] = useState<RepairOrder>();
  const [busy, setBusy] = useState(false);
  const actionLock = useRef(false);
  const [unconfirmed, setUnconfirmed] = useState(() => pendingRepairs.get(session.username));
  const [editConflict, setEditConflict] = useState<{ id: string; version?: number }>();

  const [draftRevision, setDraftRevision] = useState(0);

  const reload = useCallback(async (checkSession = false, receipt?: RepairWriteResponse) => {
    readController.current?.abort();
    const controller = new AbortController();
    readController.current = controller;
    setReading(true);
    setReadError(undefined);
    try {
      if (checkSession) {
        const next = await getRepairSession(controller.signal);
        if (controller.signal.aborted) return;
        if (next.username !== session.username) {
          onAccessLost("当前登录账号已变更，请重新加载维修单。");
          return;
        }
        onSession(next);
        // 角色失效时由新角色的工作台重读，避免继续按旧权限查单。
        if (!next.roles.includes(role)) return;
      }
      const data = await listRepairOrders(role, controller.signal);
      if (!controller.signal.aborted) {
        if (!receipt || !matchesReceipt(data, receipt)) {
          setDraftRevision(value => value + 1);
          if (receipt) message.warning("维修单已变化，" + draftsCleared);
        }
        setOrders(data);
        return data;
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      const info = parseApiError(error);
      if (info.status === 401 || info.status === 403) onAccessLost(info.message);
      else {
        setDraftRevision(value => value + 1);
        setReadError(receipt ? "登记已保存，但刷新失败。" + draftsCleared : info.message);
      }
    } finally {
      if (!controller.signal.aborted) setReading(false);
    }
  }, [role, session.username, onSession, onAccessLost, message]);

  useEffect(() => {
    void reload();
    return () => readController.current?.abort();
  }, [reload]);

  useEffect(() => {
    onBusyChange(busy || !!unconfirmed);
    if (!busy && !unconfirmed) return;
    const warnBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warnBeforeUnload);
    return () => window.removeEventListener("beforeunload", warnBeforeUnload);
  }, [busy, onBusyChange, unconfirmed]);

  function resetListFilters() {
    setSearch("");
    setStageFilter(undefined);
    setTaggedOnly(false);
    setPage(1);
  }

  function changeTab(next: Tab) {
    setTab(next);
    setPublicOnly(false);
    resetListFilters();
  }

  async function exportFixedDispositions() {
    setExporting(true);
    try {
      const workbook = await downloadFixedDispositionWorkbook();
      saveBlob(workbook, "已登记去向的修好件.xlsx");
    } catch (error) {
      message.error(parseApiError(error, "导出维修去向失败").message);
    } finally {
      setExporting(false);
    }
  }

  async function sendCommand(command: RepairCommand, retrying = false): Promise<boolean> {
    if (actionLock.current) return false;
    const { action, version, key } = command;
    const entry = action.type === "result" || action.type === "dispose" ? action : undefined;
    pendingRepairs.set(session.username, command);
    actionLock.current = true;
    setBusy(true);
    onBusyChange(true);
    const clearPending = () => {
      if (pendingRepairs.get(session.username) === command) pendingRepairs.delete(session.username);
      setUnconfirmed(undefined);
    };
    try {
      let saved;
      try {
        saved = await applyRepairAction(command.role, action, version, key);
      } catch (error) {
        if (commandOutcome(error) === "unknown") {
          setUnconfirmed(command);
          return false;
        }
        clearPending();
        const info = parseApiError(error);
        const checkPeople = info.status === 422 &&
          (action.type === "create" || action.type === "assign" || action.type === "dispatch" || action.type === "edit");
        if (info.status === 409 || info.status === 404 || info.status === 403 || checkPeople) {
          if (action.type === "edit" && (info.kind === "version_conflict" || /维修单已变化/.test(info.message))) {
            setEditConflict({ id: action.id, version });
          }
          await reload(info.status === 403 || checkPeople);
        }
        message.error(entry && info.status === 409 ? info.message + "。" + draftsCleared : info.message);
        return false;
      }
      clearPending();
      if (!saved.lines.length || action.type === "return") {
        setOrders(previous => previous?.filter(order => order.id !== saved.id));
        setDetailId("");
      }
      if (action.type === "claim") {
        setDetailId("");
        changeTab("mine");
      }
      if (action.type === "create") {
        changeTab("pool");
        setWarehouse(action.mode);
      }
      if (retrying && !entry) {
        setCreateOpen(false);
        setEditOrder(undefined);
        setDetailId("");
      }
      // 每次登记只递增一个版本。其他写入、重读或冲突均不得沿用旧行草稿。
      const receipt = entry && saved.lines.length && saved.id === entry.id
        && version !== undefined && saved.version === version + 1 ? saved : undefined;
      if (entry && saved.lines.length && !receipt) message.warning("维修单版本异常，" + draftsCleared);
      const refreshed = await reload(false, receipt);
      if (action.type === "create" && refreshed) {
        const index = refreshed.filter(order => order.mode === action.mode).findIndex(order => order.id === saved.id);
        if (index >= 0) setPage(1 + Math.floor(index / pageSize));
      }
      message.success(actionSuccess[action.type]);
      return true;
    } finally {
      actionLock.current = false;
      setBusy(false);
    }
  }

  function onAction(action: RepairAction, version?: number): Promise<boolean> {
    if (reading || readError || pendingRepairs.has(session.username)) return Promise.resolve(false);
    return sendCommand({ role, action, version, key: newIdempotencyKey("repair-order") });
  }

  const visible = orders ?? [];
  const canCreate = role === "sales" || role === "supervisor";
  const canDispatch = canCreate || role === "manager";
  const canViewLegacyPool = role === "technician" || canCreate;
  const scoped = warehouse === "all" ? visible : visible.filter(order => order.mode === warehouse);
  const available = scoped.filter(order => orderStage(order) === "待领取");
  const inbox = scoped.filter(order => isDispatchInbox(order, role, session.username));
  const mine = scoped.filter(order => {
    if (role === "admin") return true;
    if (role === "manager") return order.manager === session.username;
    if (canCreate) return order.creator === session.username;
    return order.assignee === session.username;
  });
  const tabsFilter = tab === "mine" ? (canDispatch && inboxOnly ? inbox : mine)
    : publicOnly ? available : scoped;
  const query = search.trim().toLocaleLowerCase();
  const supervisorTotalPool = role === "supervisor" && tab === "pool" && !publicOnly;
  const matches = tabsFilter.filter(order =>
    (!taggedOnly || fixedDispositionOrderQty(order) > 0) &&
    (!stageFilter || orderStage(order) === stageFilter) &&
    (!query || [order.id, order.creatorName, order.assigneeName, order.creator, order.assignee, order.manager, order.managerName,
      ...order.lines.flatMap(line => [line.pn, line.description])]
      .some(value => value?.toLocaleLowerCase().includes(query))),
  );
  const currentPage = Math.min(page, Math.max(1, Math.ceil(matches.length / pageSize)));
  const detail = visible.find(order => order.id === detailId);
  const dialogBusy = busy || reading || !!unconfirmed;
  const blocked = dialogBusy || !!readError;
  const drawerProps = {
    role, user: session, technicians: session.technicians, managers: session.managers, trackers: session.trackers,
    busy: dialogBusy, saveBlocked: !!readError, onAction, onRefresh: () => void reload(true),
  };
  const closeEditor = () => { setEditOrder(undefined); setEditConflict(undefined); };
  const latestEditOrder = editOrder && visible.find(order => order.id === editOrder.id);

  return <>
    <Tabs activeKey={tab} onChange={key => changeTab(key as Tab)} items={tabs.map(item => ({ ...item, disabled: busy || !!unconfirmed }))} />
    {readError && <Alert type="error" showIcon message={readError} className="wo-page-error"
      action={<Button size="small" disabled={reading || busy || !!unconfirmed} onClick={() => void reload(true)}>重试</Button>} />}
    {(!orders && !readError) && <div className="wo-page-loading" role="status"><Spin /> 正在加载维修单</div>}
    {orders && <RepairWarehouseFilter selected={warehouse} orders={visible} pendingOnly={role === "admin"}
      onChange={next => { setWarehouse(next); setPublicOnly(false); resetListFilters(); }} />}
    {orders && (tab === "analysis" ? (
      <WorkOrderAnalytics key={warehouse} orders={scoped} pendingOnly={role === "admin"} onOpen={setDetailId} />
    ) : <section className="wo-panel" aria-label="维修单列表">
      <div className="wo-list-head">
        {tab === "pool" && canViewLegacyPool ? (
          <div className="wo-switch" role="group" aria-label="维修任务池范围">
            <button type="button" aria-pressed={!publicOnly} onClick={() => { setPublicOnly(false); resetListFilters(); }}>{role === "sales" ? "我发起的" : "任务总池"} {scoped.length}</button>
            <button type="button" aria-pressed={publicOnly} onClick={() => { setPublicOnly(true); resetListFilters(); }}>{role === "sales" ? "我的待领取" : "公共池"} {available.length}</button>
          </div>
        ) : tab === "mine" && canDispatch ? (
          <div className="wo-switch" role="group" aria-label="我的任务范围">
            <button type="button" aria-pressed={inboxOnly} onClick={() => { setInboxOnly(true); resetListFilters(); }}>待我分配 {inbox.length}</button>
            <button type="button" aria-pressed={!inboxOnly} onClick={() => { setInboxOnly(false); resetListFilters(); }}>{role === "manager" ? "我管理的" : "我创建的"} {mine.length}</button>
          </div>
        ) : <strong>{role === "admin" ? "待登记去向" : tab === "pool" && role === "supervisor" ? "任务总池" : "我的维修单"}</strong>}
        <div className="wo-filters">
          <Input allowClear prefix={<SearchOutlined />} aria-label="搜索维修单" placeholder="搜索单号、PN 或人员"
            value={search} onChange={event => { setSearch(event.target.value); setPage(1); }} />
          {role !== "admin" && !(tab === "pool" && publicOnly) &&
            <Select allowClear aria-label="筛选维修进度" placeholder="全部进度" value={stageFilter}
              onChange={(value?: Stage) => { setStageFilter(value); setPage(1); }}
              options={stages.map(stage => ({ value: stage, label: stage }))} />}
          {supervisorTotalPool && <>
            <Checkbox checked={taggedOnly} onChange={event => { setTaggedOnly(event.target.checked); setPage(1); }}>
              仅看{fixedDispositionLabel}
            </Checkbox>
            <Button loading={exporting} disabled={busy} onClick={() => void exportFixedDispositions()}
              title="导出主管可见范围内的全部已登记去向修好件">
              导出全部已登记去向的修好件
            </Button>
          </>}
          <Button icon={<ReloadOutlined />} onClick={() => void reload(true)} disabled={busy || reading || !!unconfirmed}
            aria-label="刷新维修单" title="刷新维修单、角色和可选人员" />
          {tab === "pool" && canCreate && <Button type="primary" icon={<PlusOutlined aria-hidden="true" />} disabled={blocked}
            onClick={() => setCreateOpen(true)}>创建维修单</Button>}
        </div>
      </div>
      {matches.length > 0 ? (
        <OrderTable orders={matches.slice((currentPage - 1) * pageSize, currentPage * pageSize)}
          role={role} username={session.username} busy={blocked} onOpen={order => setDetailId(order.id)} onEdit={setEditOrder}
          onClaim={order => void onAction({ type: "claim", id: order.id }, order.version)} />
      ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
        description={query || stageFilter || taggedOnly ? "没有匹配的维修单" : "暂无维修单"}>
        {(query || stageFilter || taggedOnly) && <Button onClick={resetListFilters}>清除筛选</Button>}
      </Empty>}
      <div className="wo-list-footer">
        <span>共 {matches.length} 张维修单</span>
        <Pagination size="small" hideOnSinglePage current={currentPage} pageSize={pageSize} total={matches.length} onChange={setPage} showSizeChanger={false} />
      </div>
    </section>)}
    {createOpen && canCreate && <CreateOrderModal {...drawerProps} onClose={() => setCreateOpen(false)} />}
    {editOrder && role === "supervisor" && <SupervisorOrderEditor order={editOrder} technicians={session.technicians} trackers={session.trackers}
      busy={busy || reading || !!unconfirmed} saveBlocked={!!readError}
      latestOrder={latestEditOrder} versionConflict={editConflict?.id === editOrder.id && editConflict.version === editOrder.version}
      onAction={onAction} onClose={closeEditor} onRefresh={drawerProps.onRefresh} />}
    {detail && <OrderDrawer key={detail.id} order={detail} draftRevision={draftRevision} readError={readError} {...drawerProps}
      conflictedVersion={editConflict?.id === detail.id ? editConflict.version : undefined}
      onClose={() => { setDetailId(""); setEditConflict(undefined); }} />}
    {unconfirmed && <Modal open title="上次操作结果待确认" zIndex={1300} closable={false} keyboard={false} maskClosable={false}
      footer={<Button type="primary" loading={busy} onClick={() => void sendCommand(unconfirmed, true)}>重试确认</Button>}>
      请点击「重试确认」查询这次操作的结果。重试会使用同一次提交的内容。
    </Modal>}
  </>;
}

export default function RepairOrdersPage() {
  const [session, setSession] = useState<RepairSession>();
  const [role, setRole] = useState<RepairRole>();
  const [error, setError] = useState<string>();
  const [retry, setRetry] = useState(0);
  const [busy, setBusy] = useState(false);
  const onSession = useCallback((data: RepairSession) => {
    setSession(data);
    const pendingRole = pendingRepairs.get(data.username)?.role;
    setRole(current => {
      if (pendingRole && data.roles.includes(pendingRole)) return pendingRole;
      if (current && data.roles.includes(current)) return current;
      return data.roles.includes("supervisor") ? "supervisor" : data.roles[0];
    });
  }, []);
  const onAccessLost = useCallback((reason: string) => {
    setSession(undefined);
    setRole(undefined);
    setBusy(false);
    setError(reason);
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    getRepairSession(controller.signal).then(data => {
      if (!controller.signal.aborted) onSession(data);
    }).catch((failure: unknown) => {
      if (!controller.signal.aborted) setError(parseApiError(failure).message);
    });
    return () => controller.abort();
  }, [retry, onSession]);

  return (
    <div className="wo-page">
      <PageHeader title="检测与维修" extra={session && role && (
        <Space wrap>
          {session.displayName || session.username}
          {session.roles.length > 1
            ? <Select value={role} aria-label="办理角色" disabled={busy} onChange={setRole}
              options={session.roles.map(item => ({ value: item, label: roleNames[item] }))} />
            : <Tag>{roleNames[role]}</Tag>}
        </Space>
      )} />
      {error && <Alert type="error" showIcon message={error}
        action={<Button onClick={() => { setError(undefined); setRetry(value => value + 1); }}>重试</Button>} />}
      {!error && !session && <div className="wo-page-loading" role="status"><Spin /> 正在核对账号权限</div>}
      {session && role && <RepairWorkbench key={role} session={session} role={role} onBusyChange={setBusy}
        onSession={onSession} onAccessLost={onAccessLost} />}
      {session && !role && <Alert type="warning" showIcon message="当前账号没有维修任务权限" />}
    </div>
  );
}
