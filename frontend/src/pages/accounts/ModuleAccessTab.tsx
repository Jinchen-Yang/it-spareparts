import { useEffect, useState } from "react";
import { Alert, App, Button, Checkbox, Descriptions, Divider, Drawer, Form, Input, Radio, Select, Space, Switch, Table, Tag, Typography } from "antd";
import { SearchOutlined } from "@ant-design/icons";
import { explainApiError } from "../../api/accounts";
import { getDirectory, grantModules, type Directory, type Person, type ShopUser } from "../../api/unified";

type Manager = { id: number; clearSession: () => void };

const displayUser = (user: ShopUser | Person) =>
  user.display_name ? `${user.display_name}（${user.username}）` : user.username;
const shopRole = (user: ShopUser) => user.role === "admin" ? "商城管理员" : "商城员工";

export default function ModuleAccessTab({ manager }: { manager: Manager }) {
  const [directory, setDirectory] = useState<Directory>();
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const [keyword, setKeyword] = useState("");
  const [target, setTarget] = useState<Person>();

  useEffect(() => {
    let current = true;
    setDirectory(undefined);
    setError("");
    void getDirectory().then(({ data }) => {
      if (current) setDirectory(data);
    }).catch((err) => {
      if (current) setError(explainApiError(err, "人员加载失败，请重试。"));
    });
    return () => { current = false; };
  }, [reload]);

  const refresh = () => { setTarget(undefined); setReload((n) => n + 1); };
  const rows = directory?.people.filter((p) =>
    [p.username, p.display_name, p.shop_user?.username, p.shop_user?.display_name]
      .some((s) => s?.toLowerCase().includes(keyword.trim().toLowerCase())));
  return <>
    <Space wrap style={{ marginBottom: 12, width: "100%", justifyContent: "space-between" }}>
      <Typography.Text type="secondary">主站职位模板只控制主站权限。停用全部模块请到「账号」停用该人员。</Typography.Text>
      <Input allowClear prefix={<SearchOutlined />} placeholder="姓名、主站或商城账号" value={keyword}
        onChange={(event) => setKeyword(event.target.value)} />
    </Space>
    {error ? <Alert type="error" showIcon message={error} action={<Button onClick={refresh}>重试</Button>} /> :
      <Table<Person> size="middle" rowKey="id" loading={!directory} dataSource={rows}
        pagination={{ hideOnSinglePage: true, defaultPageSize: 20 }} scroll={{ x: 650 }}
        columns={[
          { title: "人员 / 登录账号", render: (_, p) => <>
            <Typography.Text strong>{displayUser(p)}</Typography.Text>
            {p.id === manager.id && <Tag style={{ marginInlineStart: 6 }}>本人</Tag>}
          </> },
          { title: "全局状态", render: (_, p) => p.is_active ? "启用" : <Tag color="warning">已停用</Tag> },
          { title: "备件主站", render: (_, p) => p.itsp ? <Tag color="green">已开通</Tag> : <Tag>未开通</Tag> },
          { title: "电商子公司", render: (_, p) => p.shop_user
            ? <Space size={4} wrap>
              {p.pending ? <Tag color="orange">待激活</Tag> : p.shop && p.is_active && p.shop_user.active
                ? <Tag color="green">{shopRole(p.shop_user)}</Tag>
                : <Tag>{p.shop ? "已配置，未生效" : "已停用"}</Tag>}
              <span>{displayUser(p.shop_user)}</span>
              {p.pending && <Typography.Text type="secondary">请先到「账号」启用全局账号，再调整模块。</Typography.Text>}
            </Space> : <Typography.Text type="secondary">未绑定</Typography.Text> },
          { title: "操作", fixed: "right", width: 88, render: (_, p) => p.pending ? "—" :
            <Button type="link" size="small" aria-label={`设置 ${p.username} 的模块`} onClick={() => setTarget(p)}>设置</Button> },
        ]} />}
    {target && directory && <ModuleEditor person={target} available={directory.available}
      manager={manager} refresh={refresh} cancel={() => setTarget(undefined)} />}
  </>;
}

function ModuleEditor({ person, available, manager, refresh, cancel }: {
  person: Person;
  available: ShopUser[];
  manager: Manager;
  refresh: () => void;
  cancel: () => void;
}) {
  const { message } = App.useApp();
  const bound = person.shop_user;
  const [itsp, setItsp] = useState(person.itsp);
  const [shop, setShop] = useState(person.shop);
  const [mode, setMode] = useState<"bind" | "create" | "history">();
  const [confirmed, setConfirmed] = useState(false);
  const [selected, setSelected] = useState<ShopUser>();
  const [role, setRole] = useState<ShopUser["role"]>(bound?.role ?? "user");
  const [purchase, setPurchase] = useState(person.is_active && person.shop && !!bound?.active && bound.can_view_purchase);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const user = bound ?? selected;
  const self = person.id === manager.id;
  const history = mode === "history";
  const staged = !person.is_active && !bound && shop && selected?.active === true ? selected : null;
  const candidates = available.filter((item) => history ? item.active === false : item.active === true);
  const valid = history ? confirmed && selected?.active === false && itsp && !shop
    : (itsp || shop) && (!shop || !!user || mode === "create");
  const changed = history || itsp !== person.itsp || shop !== person.shop ||
    (shop && (role !== bound?.role || purchase !== bound?.can_view_purchase));

  const selectUser = (candidate?: ShopUser) => {
    setConfirmed(false);
    setSelected(candidate);
    setRole(candidate?.role ?? "user");
    setPurchase(person.is_active && !!candidate?.active && candidate.can_view_purchase);
  };

  const save = async () => {
    if (saving || !valid || !changed) return;
    setSaving(true);
    setError("");
    try {
      const { data } = await grantModules(person.id, {
        version: person.version, itsp, shop,
        shop_user_id: shop || history ? user?.id ?? null : bound?.id ?? null,
        shop_role: staged?.role ?? (shop ? role : user?.role ?? "user"),
        can_view_purchase: staged?.can_view_purchase ?? (person.is_active && shop && role === "user" && purchase),
        ...(history && { confirm_inactive: true }),
      });
      if (self) {
        message.success("你的模块授权已更新，请重新登录。");
        manager.clearSession();
      } else {
        if (data.pending) message.success("已保存待激活绑定。请先到「账号」启用全局账号，再调整模块。");
        else message.success(history ? "历史账号已绑定，商城仍停用。该人员需重新登录。" : "授权已更新，该人员需重新登录。");
        refresh();
      }
    } catch (err) {
      if ((err as { response?: { status?: number } }).response?.status === 409) {
        message.warning(explainApiError(err, "授权发生冲突，请核对刷新后的人员信息。"));
        refresh();
      } else {
        setError(explainApiError(err, "保存失败，请重试。"));
      }
    } finally {
      setSaving(false);
    }
  };
  return <Drawer title={`模块授权 · ${displayUser(person)}`} width={460}
    open onClose={cancel} closable={!saving} maskClosable={!saving} keyboard={!saving}
    footer={<Space style={{ display: "flex", justifyContent: "flex-end" }}>
      <Button onClick={cancel} disabled={saving}>取消</Button>
      <Button type="primary" loading={saving} disabled={!valid || !changed} onClick={save}>
        {history ? "确认绑定" : "保存授权"}
      </Button>
    </Space>}>
    <Space direction="vertical" size="middle" style={{ width: "100%" }}>
      {!person.is_active && <Alert showIcon type="info" message="账号已全局停用，重新启用后授权生效。" />}
      <div style={{ display: "flex", justifyContent: "space-between" }}>
        <Typography.Text strong>备件主站</Typography.Text>
        <Switch aria-label="备件主站" checked={itsp} onChange={setItsp} disabled={saving || history || person.role === "admin"} />
      </div>
      {person.role === "admin" && <Typography.Text type="secondary">主站管理员须保留主站权限。</Typography.Text>}
      <Divider style={{ margin: 0 }} />
      <div style={{ display: "flex", justifyContent: "space-between" }}>
        <Typography.Text strong>电商子公司</Typography.Text>
        <Switch aria-label="电商子公司" checked={shop} disabled={saving || history} onChange={(enabled) => {
          setShop(enabled);
          if (!bound) { setMode(undefined); selectUser(); }
        }} />
      </div>
      {!itsp && !shop && <Alert type="warning" message="至少保留一个模块。要停用全部模块，请到「账号」停用人员。" />}
      {!bound && !shop && itsp && !history && available.some((item) => item.active === false) &&
        <Button onClick={() => { setMode("history"); selectUser(); }}>绑定历史停用账号</Button>}
      {history && <Alert type="warning" showIcon message="此操作只绑定身份，商城保持停用，采购价权限关闭。"
        description="绑定后不能更换账号。如需复职，绑定完成后重新打开设置，单独启用电商子公司。" />}
      {!bound && shop &&
        <Radio.Group value={mode} disabled={saving} onChange={(event) => { setMode(event.target.value); selectUser(); }}>
          <Space wrap>
            <Radio value="bind">绑定已有商城账号</Radio>
            <Radio value="create">新建商城账号</Radio>
          </Space>
        </Radio.Group>}
      {(history || mode === "bind") && <Select style={{ width: "100%" }} showSearch
          filterOption={(input, option) => `${option?.label} ${option?.value}`.toLowerCase().includes(input.trim().toLowerCase())}
          placeholder={history ? "按姓名、账号或 UUID 查找停用人员" : "按姓名或账号查找未绑定人员"}
          disabled={saving} value={selected?.id}
          notFoundContent="没有可绑定的商城账号"
          options={candidates.map((item) => ({ label: displayUser(item), value: item.id }))}
          onChange={(id) => selectUser(candidates.find((item) => item.id === id))} />}
      {user && <div>
        <Typography.Text strong>{displayUser(user)}</Typography.Text>
        {history && <Tag style={{ marginLeft: 6 }}>原角色 · {shopRole(user)}</Tag>}
        <div><Typography.Text type="secondary" style={{ wordBreak: "break-all" }}>{user.id}</Typography.Text></div>
      </div>}
      {history && selected && <Checkbox disabled={saving} checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)}>
        已核对姓名、商城账号及 UUID，确认与主站账号 {person.username} 属于同一人
      </Checkbox>}
      {staged && <Descriptions size="small" column={1} title="原商城权限（只读）">
        <Descriptions.Item label="商城角色">{shopRole(staged)}</Descriptions.Item>
        <Descriptions.Item label="采购价权限">
          {staged.can_view_purchase ? "可查看商城采购价" : "未单独授权"}
        </Descriptions.Item>
      </Descriptions>}
      {shop && !staged && (user || mode === "create") && <Form layout="vertical" component="div" disabled={saving}>
        <Form.Item label="商城角色">
          <Radio.Group value={role} onChange={(event) => {
            setRole(event.target.value);
            if (event.target.value === "admin") setPurchase(false);
          }}>
            <Radio value="user">商城员工</Radio>
            <Radio value="admin">商城管理员</Radio>
          </Radio.Group>
        </Form.Item>
        {role === "user" && person.is_active && <Checkbox checked={purchase} onChange={(e) => setPurchase(e.target.checked)}>
          可查看商城采购价
        </Checkbox>}
      </Form>}
      {bound && !shop && <Typography.Text type="secondary">停用后保留绑定，取消商城采购价查看权限。</Typography.Text>}
      {!bound && shop && <Alert showIcon type="warning" message="保存后不能更换绑定，请核对人员身份。" />}
      {staged ? <Typography.Text type="secondary">保存后绑定待激活，原商城权限与任务保持不变。启用全局账号后可调整模块。</Typography.Text>
        : <Typography.Text type="secondary">{self ? "保存后你需要重新登录。" : "保存后该人员需重新登录。"}</Typography.Text>}
      {error && <Alert showIcon type="error" message={error} />}
    </Space>
  </Drawer>;
}
