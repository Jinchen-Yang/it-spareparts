import { useEffect, useState } from "react";
import { Button, Form, Radio, Select } from "antd";
import type { RepairAccount, RepairAction, RepairMode, RepairOrder, RepairRole } from "../../../api/inspectionRepair";
import { orderPhase } from "./workOrders";

type DispatchPeople = {
  managers?: RepairAccount[];
  trackers?: RepairAccount[];
};

export function peopleOptions(people: RepairAccount[]) {
  return people.map(({ username, displayName }) => ({
    value: username,
    label: displayName && displayName !== username ? `${displayName}（${username}）` : username,
  }));
}

function permissionHint(label: string, replacing = false) {
  const permission = label === "委外跟进人" ? "「检测与维修·委外跟进人」或「检测与维修·维修人员」"
    : label === "委内总管" ? "「检测与维修·委内总管」" : "「检测与维修·维修人员」";
  return `暂无${replacing ? "其他" : ""}可选的${label}。请管理员在「账号与权限」中点击对应账号的「权限」，在「页面入口」勾选${permission}并保存，再刷新此页。`;
}

export function CreateDispatch({ mode, managers = [], trackers = [] }: DispatchPeople & { mode?: RepairMode }) {
  const internal = mode === "internal";
  const label = internal ? "委内总管" : "委外跟进人";
  const candidates = internal ? managers : trackers;
  return <>
    <Form.Item name="mode" label="整单维修方式" rules={[{ required: true, message: "请选择委内或委外维修" }]}>
      <Radio.Group><Radio value="internal">委内维修</Radio><Radio value="external">委外维修</Radio></Radio.Group>
    </Form.Item>
    {mode && <Form.Item key={mode} name={internal ? "manager" : "assignee"} label={label} preserve={false}
      rules={[{ required: true, message: `请选择${label}` }]}
      extra={!candidates.length ? permissionHint(label)
        : internal ? "进入委内库，由总管派给维修工程师。" : "进入委外库，跟进人负责登记维修结果。"}>
      <Select showSearch optionFilterProp="label" placeholder={`选择${label}`} options={peopleOptions(candidates)} />
    </Form.Item>}
  </>;
}

type DispatchProps = DispatchPeople & {
  technicians: RepairAccount[];
  order: RepairOrder;
  role: RepairRole;
  user: RepairAccount;
  busy: boolean;
  saveBlocked?: boolean;
  onAction: (action: RepairAction, version?: number) => Promise<boolean>;
};

function assignmentFor({ order, role, user, technicians, managers = [], trackers = [] }: DispatchProps) {
  const phase = orderPhase(order);
  if (phase === "completed" || phase === "pending_disposition") return;
  const dispatcher = role === "supervisor" || (role === "sales" && order.creator === user.username);
  const button = order.assignee || order.returned ? "重新分配任务" : "分配任务";
  if (order.route === "managed") {
    if (role === "manager" && order.manager === user.username) {
      return { people: technicians, label: "维修工程师", button };
    }
    if (dispatcher) {
      return { people: managers, label: "委内总管", button: order.manager ? "更换总管" : "分配总管", dispatch: true };
    }
  } else if (order.route === "external") {
    if (dispatcher) return { people: trackers, label: "委外跟进人", button };
  } else if (role === "supervisor" && (phase === "pool" || phase === "returned")) {
    if (order.mode === "external") return { people: trackers, label: "委外跟进人", button };
    return { people: technicians, label: "维修人员", button };
  }
}

export function DispatchPanel(props: DispatchProps) {
  const [person, setPerson] = useState<string>();
  const assignment = assignmentFor(props);
  const allowed = !!person && assignment?.people.some(account => account.username === person);
  useEffect(() => {
    if (person && !allowed) setPerson(undefined);
  }, [person, allowed]);
  if (!assignment) return null;
  const { order, busy, saveBlocked, onAction } = props;
  const { people, label, button, dispatch } = assignment;
  const current = dispatch ? order.manager : order.assignee;
  const candidates = people.filter(account => account.username !== current);
  function assign() {
    if (!person || !allowed || person === current) return;
    void onAction(dispatch
      ? { type: "dispatch", id: order.id, manager: person }
      : { type: "assign", id: order.id, assignee: person }, order.version);
  }
  const remaining = order.lines.reduce((sum, line) => sum + line.qty - line.fixed - line.unfixed, 0);
  return <section className="wo-dispatch">
    <p>待处理 {remaining} 件。{dispatch && order.assignee && "更换总管后由新总管重新派工，已登记结果保留。"}</p>
    <div className="wo-assignment">
      <Select showSearch optionFilterProp="label" aria-label={`选择${label}`} placeholder={`选择${label}`}
        value={person} options={peopleOptions(candidates)} disabled={busy || saveBlocked} onChange={setPerson} />
      <Button type="primary" loading={busy} disabled={!allowed || person === current || saveBlocked} onClick={assign}>{button}</Button>
    </div>
    {!candidates.length && <p>{permissionHint(label, !!current)}</p>}
  </section>;
}
