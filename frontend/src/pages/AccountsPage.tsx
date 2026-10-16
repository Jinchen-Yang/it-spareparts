import { useEffect, useState } from "react";
import { Alert, Button, Form, Input, Modal, Select, Space, Switch, Table, Tag, Typography, message } from "antd";
import type { TableColumnsType } from "antd";
import { PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import { ApiError, createUser, listUsers, resetUserPassword, updateUser } from "../api";
import type { User } from "../api";

interface AccountsPageProps {
  currentUser: User;
  onCurrentUserChanged?: (user: User) => void;
  onCurrentUserPasswordReset?: () => void;
}

interface UserFields {
  display_name: string;
  role: User["role"];
  can_view_purchase: boolean;
}

interface CreateUserFields extends UserFields {
  username: string;
  password: string;
}

interface EditUserFields extends UserFields {
  active: boolean;
}

const roles = [
  { label: "普通员工", value: "user" },
  { label: "管理员", value: "admin" },
];

const displayNameRules = [{
  required: true,
  min: 1,
  max: 100,
  whitespace: true,
  transform: (value: string) => value?.trim(),
  message: "请输入 1～100 个字符的显示名",
}];

const passwordRules = [{ required: true, min: 8, max: 128, message: "密码须为 8～128 个字符" }];

function errorMessage(error: unknown): string {
  return error instanceof ApiError ? error.message : "操作失败，请检查连接后重试。";
}

function CreateUserModal({ onClose, onSaved }: { onClose: () => void; onSaved: (user: User) => void }) {
  const [form] = Form.useForm<CreateUserFields>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const role = Form.useWatch("role", form);

  async function save(values: CreateUserFields) {
    if (saving) return;
    setSaving(true);
    setError(null);
    try {
      const user = await createUser({
        username: values.username.trim(),
        password: values.password,
        display_name: values.display_name.trim(),
        role: values.role,
        can_view_purchase: values.role === "admin" ? false : values.can_view_purchase,
      });
      form.resetFields();
      onSaved(user);
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      open
      title="新建账号"
      okText="创建账号"
      cancelText="取消"
      confirmLoading={saving}
      cancelButtonProps={{ disabled: saving }}
      closable={!saving}
      maskClosable={false}
      keyboard={!saving}
      destroyOnHidden
      onOk={() => form.submit()}
      onCancel={() => { if (!saving) { form.resetFields(); onClose(); } }}
    >
      <Form form={form} layout="vertical" preserve={false} initialValues={{ role: "user", can_view_purchase: false }} onFinish={save} disabled={saving}>
        {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 16 }} />}
        <Form.Item name="username" label="账号" rules={[{
          required: true, min: 3, max: 64, whitespace: true,
          transform: (value: string) => value?.trim(),
          message: "请输入 3～64 个字符的账号",
        }]} extra="支持中文，首尾空格会自动去除。">
          <Input autoComplete="off" maxLength={64} />
        </Form.Item>
        <Form.Item name="display_name" label="显示名" rules={displayNameRules}>
          <Input autoComplete="off" maxLength={100} />
        </Form.Item>
        <Form.Item name="role" label="角色" rules={[{ required: true, message: "请选择角色" }]}>
          <Select options={roles} />
        </Form.Item>
        <Form.Item name="can_view_purchase" label="查看采购价" valuePropName="checked" extra={role === "admin" ? "管理员默认可查看采购价，无需单独授权。" : "历史采购价属于成本信息；授权后该员工可查看，可随时撤销。"}>
          <Switch checkedChildren="已授权" unCheckedChildren="未授权" disabled={role === "admin"} />
        </Form.Item>
        <Form.Item name="password" label="初始密码" rules={passwordRules} extra="8～128 个字符。">
          <Input.Password autoComplete="new-password" maxLength={128} />
        </Form.Item>
        <button type="submit" hidden disabled={saving}>创建账号</button>
      </Form>
    </Modal>
  );
}

function EditUserModal({ user, isCurrentUser, onClose, onSaved, onUnchanged }: {
  user: User;
  isCurrentUser: boolean;
  onClose: () => void;
  onSaved: (user: User) => void;
  onUnchanged: () => void;
}) {
  const [form] = Form.useForm<EditUserFields>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // 跟随表单当前角色（编辑自己时角色锁定为原角色），目标为管理员时开关只读且提交不带授权字段。
  const targetRole = Form.useWatch("role", form) ?? user.role;
  const targetActive = Form.useWatch("active", form) ?? user.active;
  const purchaseExtra = targetRole === "admin"
    ? "管理员默认可查看采购价，无需单独授权。"
    : targetActive === false
      ? "停用账号不能授予"
      : "历史采购价属于成本信息；撤销后该账号下一次请求立即不可见。";

  async function save(values: EditUserFields) {
    if (saving) return;
    setSaving(true);
    setError(null);
    try {
      // 并发编辑防护：仅发送被实际改动过的字段（isFieldTouched 且值不同于打开弹窗时 user 上的值），
      // 只改显示名的保存不会用弹窗打开时的陈旧 role/active/can_view_purchase 静默覆盖别人刚做的改动；
      // 后端 PATCH 本就是 exclude_unset 的部分更新。编辑自己时角色与启停状态不可改，一律不发送。
      const displayName = values.display_name.trim();
      const body: { display_name?: string; role?: User["role"]; active?: boolean; can_view_purchase?: boolean } = {};
      if (form.isFieldTouched("display_name") && displayName !== user.display_name) body.display_name = displayName;
      if (!isCurrentUser && form.isFieldTouched("role") && values.role !== user.role) body.role = values.role;
      if (!isCurrentUser && form.isFieldTouched("active") && values.active !== user.active) body.active = values.active;
      const role = isCurrentUser ? user.role : values.role;
      const finalActive = isCurrentUser ? user.active : values.active;
      // 授权开关同样仅在 touched 且值不同于初始时发送；目标角色为管理员时不发送，
      // 由后端清除残留标志并写提升撤销审计。最终状态为停用（finalActive === false，包括启用开关
      // 折腾一圈改回初始值、active 不进请求体的情况）时不得携带授权 true（停用状态不可授予，
      // 后端按最终生效状态判定必 422）；显式撤销（false 且不同于初始值）仍照常发送。
      const purchaseChanged = role !== "admin"
        && form.isFieldTouched("can_view_purchase")
        && values.can_view_purchase !== user.can_view_purchase
        && !(finalActive === false && values.can_view_purchase);
      if (purchaseChanged) body.can_view_purchase = values.can_view_purchase;
      if (Object.keys(body).length === 0) {
        // 什么都没改：不发 PATCH，也不走已保存回调。已保存回调会提示「账号已更新」，
        // 编辑自己时还会用列表里的旧数据触发 onCurrentUserChanged，覆盖当前登录状态。
        onUnchanged();
        onClose();
        return;
      }
      const updated = await updateUser(user.id, body);
      onSaved(updated);
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      open
      title="编辑账号"
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      cancelButtonProps={{ disabled: saving }}
      closable={!saving}
      maskClosable={false}
      keyboard={!saving}
      destroyOnHidden
      onOk={() => form.submit()}
      onCancel={() => { if (!saving) onClose(); }}
    >
      <Typography.Paragraph style={{ overflowWrap: "anywhere" }}>账号：{user.username}</Typography.Paragraph>
      {isCurrentUser && <Alert type="info" showIcon message="管理员不能禁用自己或降低自己的角色权限。" style={{ marginBottom: 16 }} />}
      <Form form={form} layout="vertical" preserve={false} initialValues={{ display_name: user.display_name, role: user.role, active: user.active, can_view_purchase: user.can_view_purchase }} onFinish={save} disabled={saving}>
        {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 16 }} />}
        <Form.Item name="display_name" label="显示名" rules={displayNameRules}>
          <Input autoComplete="off" maxLength={100} />
        </Form.Item>
        <Form.Item name="role" label="角色" rules={[{ required: true, message: "请选择角色" }]}>
          <Select options={roles} disabled={saving || isCurrentUser} />
        </Form.Item>
        <Form.Item name="active" label="账号状态" valuePropName="checked">
          <Switch checkedChildren="启用" unCheckedChildren="停用" disabled={saving || isCurrentUser} />
        </Form.Item>
        <Form.Item name="can_view_purchase" label="查看采购价" valuePropName="checked" extra={purchaseExtra}>
          <Switch checkedChildren="已授权" unCheckedChildren="未授权" disabled={saving || targetRole === "admin" || targetActive === false} />
        </Form.Item>
        <button type="submit" hidden disabled={saving}>保存</button>
      </Form>
    </Modal>
  );
}

function ResetPasswordModal({ user, isCurrentUser, onClose, onSaved }: { user: User; isCurrentUser: boolean; onClose: () => void; onSaved: () => void }) {
  const [form] = Form.useForm<{ password: string }>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(values: { password: string }) {
    if (saving) return;
    setSaving(true);
    setError(null);
    try {
      await resetUserPassword(user.id, values.password);
      form.resetFields();
      onSaved();
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      open
      title="重置密码"
      okText="重置密码"
      cancelText="取消"
      confirmLoading={saving}
      cancelButtonProps={{ disabled: saving }}
      closable={!saving}
      maskClosable={false}
      keyboard={!saving}
      destroyOnHidden
      onOk={() => form.submit()}
      onCancel={() => { if (!saving) { form.resetFields(); onClose(); } }}
    >
      <Typography.Paragraph style={{ overflowWrap: "anywhere" }}>账号：{user.username}</Typography.Paragraph>
      <Alert type="info" showIcon message={isCurrentUser ? "重置后，当前账号会退出登录，请使用新密码重新登录。" : "重置后，该账号已有登录会失效，需要使用新密码重新登录。"} style={{ marginBottom: 16 }} />
      <Form form={form} layout="vertical" preserve={false} onFinish={save} disabled={saving}>
        {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 16 }} />}
        <Form.Item name="password" label="新密码" rules={passwordRules} extra="8～128 个字符，保存后原密码失效。">
          <Input.Password autoComplete="new-password" maxLength={128} />
        </Form.Item>
        <button type="submit" hidden disabled={saving}>重置密码</button>
      </Form>
    </Modal>
  );
}

type Dialog = { type: "create" } | { type: "edit" | "password"; user: User } | null;

export default function AccountsPage({ currentUser, onCurrentUserChanged, onCurrentUserPasswordReset }: AccountsPageProps) {
  const [users, setUsers] = useState<User[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [reload, setReload] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<Dialog>(null);
  const [notice, noticeHolder] = message.useMessage();

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    listUsers(page, pageSize, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        setUsers(result.items);
        setTotal(result.total);
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) setError(errorMessage(cause));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [page, pageSize, reload]);

  function saved(user: User, created: boolean) {
    if (user.id === currentUser.id) onCurrentUserChanged?.(user);
    setDialog(null);
    if (created) setPage(1);
    setReload((value) => value + 1);
    void notice.success(created ? "账号已创建" : "账号已更新");
  }

  const columns: TableColumnsType<User> = [
    {
      title: "账号", dataIndex: "username", width: 200,
      render: (username: string, user) => (
        <Space size={4} wrap style={{ overflowWrap: "anywhere" }}>
          <span>{username}</span>
          {user.id === currentUser.id && <Tag color="blue">当前账号</Tag>}
        </Space>
      ),
    },
    { title: "显示名", dataIndex: "display_name", width: 160, ellipsis: true },
    { title: "角色", dataIndex: "role", width: 110, render: (role: User["role"]) => role === "admin" ? "管理员" : "普通员工" },
    {
      title: "查看采购价", dataIndex: "can_view_purchase", width: 110,
      render: (granted: boolean, user) => user.role === "admin"
        ? <Tag>默认可见</Tag>
        : <Tag color={granted ? "green" : "default"}>{granted ? "已授权" : "未授权"}</Tag>,
    },
    { title: "状态", dataIndex: "active", width: 90, render: (active: boolean) => <Tag color={active ? "green" : "default"}>{active ? "启用" : "停用"}</Tag> },
    {
      title: "创建时间（北京）", dataIndex: "created_at", width: 180,
      render: (value: string) => {
        const date = new Date(value);
        return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString("zh-CN", { hour12: false, timeZone: "Asia/Shanghai" });
      },
    },
    {
      title: "操作", key: "actions", width: 180,
      render: (_, user) => (
        <Space size={4}>
          <Button size="small" onClick={() => setDialog({ type: "edit", user })} aria-label={`编辑账号 ${user.username}`}>编辑</Button>
          <Button size="small" onClick={() => setDialog({ type: "password", user })} aria-label={`重置账号 ${user.username} 的密码`}>重置密码</Button>
        </Space>
      ),
    },
  ];

  return (
    <section aria-labelledby="accounts-title" style={{ minWidth: 0, width: "100%" }}>
      {noticeHolder}
      <div className="page-header">
        <div>
          <h1 id="accounts-title">账号管理</h1>
          <p className="sub">创建员工账号，管理角色、启停状态、采购价授权和密码。</p>
        </div>
        <Space wrap>
          <Button icon={<ReloadOutlined aria-hidden="true" />} loading={loading} onClick={() => setReload((value) => value + 1)}>刷新</Button>
          <Button type="primary" icon={<PlusOutlined aria-hidden="true" />} onClick={() => setDialog({ type: "create" })}>新建账号</Button>
        </Space>
      </div>
      {error && <Alert type="error" showIcon message={error} action={<Button size="small" onClick={() => setReload((value) => value + 1)}>重试</Button>} style={{ marginBottom: 16 }} />}
      <Table<User>
        rowKey="id"
        columns={columns}
        dataSource={users}
        loading={loading}
        scroll={{ x: 1020 }}
        style={{ maxWidth: "100%" }}
        locale={{ emptyText: error ? "账号列表暂时无法显示" : "暂无账号" }}
        pagination={{
          current: page, pageSize, total,
          responsive: true,
          showSizeChanger: true,
          pageSizeOptions: [20, 50, 100],
          showTotal: (count) => `共 ${count} 个账号`,
          onChange: (nextPage, nextPageSize) => { setPage(nextPageSize === pageSize ? nextPage : 1); setPageSize(nextPageSize); },
        }}
      />
      {dialog?.type === "create" && <CreateUserModal onClose={() => setDialog(null)} onSaved={(user) => saved(user, true)} />}
      {dialog?.type === "edit" && <EditUserModal user={dialog.user} isCurrentUser={dialog.user.id === currentUser.id} onClose={() => setDialog(null)} onUnchanged={() => { void notice.info("未修改"); }} onSaved={(user) => saved(user, false)} />}
      {dialog?.type === "password" && <ResetPasswordModal
        user={dialog.user}
        isCurrentUser={dialog.user.id === currentUser.id}
        onClose={() => setDialog(null)}
        onSaved={() => {
          setDialog(null);
          if (dialog.user.id === currentUser.id) {
            if (onCurrentUserPasswordReset) onCurrentUserPasswordReset();
            else setReload((value) => value + 1);
          } else {
            void notice.success("密码已重置，该账号需重新登录");
          }
        }}
      />}
    </section>
  );
}
