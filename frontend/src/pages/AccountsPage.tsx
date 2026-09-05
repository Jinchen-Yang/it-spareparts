import { useState } from "react";
import { Alert, App, Button, Card, Select, Space, Switch, Table, Tag, Tooltip } from "antd";
import type { ColumnsType } from "antd/es/table";
import { PlusOutlined } from "@ant-design/icons";
import { listUsers, updateUser } from "../api";
import { useCurrentUser, useQuery } from "../api/useStore";
import { ROLE_LABEL, type Role, type User } from "../domain/types";
import { PageHeader, StageTag } from "../components/common";

const ROLES = Object.keys(ROLE_LABEL) as Role[];
const ROLE_COLOR: Record<Role, string> = { admin: "geekblue", operator: "green", viewer: "default" };

export default function AccountsPage() {
  const { message } = App.useApp();
  const me = useCurrentUser();
  const users = useQuery(() => listUsers(), []);
  const [busy, setBusy] = useState<string | null>(null);

  async function change(u: User, patch: Partial<User>, label: string) {
    setBusy(u.userId);
    try {
      await updateUser(u.userId, patch);
      message.success(`${u.name}：${label}`);
    } catch (e) {
      message.error((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  const columns: ColumnsType<User> = [
    {
      title: "姓名",
      dataIndex: "name",
      width: 120,
      render: (v: string, u) => (
        <Space size={4}>
          <span>{v}</span>
          {u.userId === me.userId && <Tag color="blue" style={{ marginRight: 0 }}>当前</Tag>}
        </Space>
      ),
    },
    { title: "岗位", dataIndex: "title", width: 200, render: (v: string) => <span className="muted">{v}</span> },
    {
      title: "角色",
      dataIndex: "role",
      width: 150,
      render: (r: Role, u) => (
        <Select<Role>
          size="small"
          value={r}
          style={{ width: 120 }}
          disabled={busy === u.userId || u.userId === me.userId}
          options={ROLES.map((k) => ({ value: k, label: <Tag color={ROLE_COLOR[k]} style={{ marginRight: 0 }}>{ROLE_LABEL[k]}</Tag> }))}
          onChange={(v) => change(u, { role: v }, `角色改为 ${ROLE_LABEL[v]}`)}
        />
      ),
    },
    {
      title: (
        <Tooltip title="data_cost：可见采购成本 / 池均价等成本口径参考价；关闭时参考价卡片显示「受限」">
          <span>成本可见</span>
        </Tooltip>
      ),
      dataIndex: "dataCost",
      width: 100,
      render: (v: boolean, u) => <Switch size="small" checked={v} loading={busy === u.userId} onChange={(c) => change(u, { dataCost: c }, c ? "已开启成本可见" : "已关闭成本可见")} />,
    },
    {
      title: (
        <Tooltip title="data_customer：可见项目名称 / 客户快照；关闭时档案里脱敏，准备包永不包含">
          <span>项目客户可见</span>
        </Tooltip>
      ),
      dataIndex: "dataCustomer",
      width: 110,
      render: (v: boolean, u) => <Switch size="small" checked={v} loading={busy === u.userId} onChange={(c) => change(u, { dataCustomer: c }, c ? "已开启项目客户可见" : "已关闭项目客户可见")} />,
    },
    {
      title: "状态",
      dataIndex: "active",
      width: 120,
      render: (v: boolean, u) => (
        <Space size={6}>
          <Switch
            size="small"
            checked={v}
            loading={busy === u.userId}
            disabled={u.userId === me.userId}
            onChange={(c) => change(u, { active: c }, c ? "已启用" : "已停用（token 已吊销）")}
          />
          <span className={v ? undefined : "muted"}>{v ? "启用" : "停用"}</span>
        </Space>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        title="账号中心"
        sub={
          <span>
            管理员：分配角色与数据权限键，停用即吊销 token
            <StageTag stage="M0" />
          </span>
        }
        extra={
          <Tooltip title="原型不做新建账号；后端就绪后接 POST /api/accounts">
            <Button type="primary" icon={<PlusOutlined />} disabled>
              新建账号
            </Button>
          </Tooltip>
        }
      />

      <Card size="small" style={{ marginBottom: 12 }}>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 12, fontSize: 13 }}>
          <div>
            <Tag color={ROLE_COLOR.admin}>管理员</Tag>
            <div className="muted" style={{ marginTop: 6 }}>一切：系统设置、账号、导入应用、管理员关闭领单、作废 / 终止档案、成交撤销。</div>
          </div>
          <div>
            <Tag color={ROLE_COLOR.operator}>操作员</Tag>
            <div className="muted" style={{ marginTop: 6 }}>导入、上传图片 / 报告、补全、打扮、认领、成交回填。仓库、拍照建档员、数据管理员、销售都是操作员。</div>
          </div>
          <div>
            <Tag color={ROLE_COLOR.viewer}>只读</Tag>
            <div className="muted" style={{ marginTop: 6 }}>老板 / 财务：看档案列表、可领清单与统计，不能改任何东西。</div>
          </div>
        </div>
        <Alert
          type="info"
          showIcon
          style={{ marginTop: 12 }}
          message="账号独立，不与其他系统共享或同步。销售的 2C 渠道账号用别名登记（闲鱼 XY-01…、淘宝 TB-01…）—— 现实中的账号名里带员工姓名，属敏感信息，不入库。登录方式：pbkdf2 + 自签 token + token_version 吊销，预留钉钉登录。"
        />
        <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
          数据权限键独立于角色：成本可见（data_cost）决定参考价卡片里的采购成本 / 池均价是否显示；项目客户可见（data_customer）决定档案里的项目名称快照是否脱敏。两者都不进准备包。不能修改自己的角色或停用自己。
        </div>
      </Card>

      <Card size="small" title={`账号列表（${users.data?.length ?? 0}）`}>
        {users.error && <Alert type="error" showIcon message={users.error} style={{ marginBottom: 8 }} />}
        <Table<User>
          size="small"
          rowKey="userId"
          loading={users.loading && !users.data}
          columns={columns}
          dataSource={users.data ?? []}
          pagination={{ pageSize: 20, hideOnSinglePage: true }}
        />
      </Card>
    </div>
  );
}
