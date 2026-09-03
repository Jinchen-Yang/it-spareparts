import { Suspense, useMemo } from "react";
import { Layout, Menu, Select, Space, Spin, Tag, Tooltip, Typography } from "antd";
import { Link, Outlet, useLocation, useNavigate } from "react-router-dom";
import { NAV, findNavByPath } from "./nav";
import { useCurrentUser, useStoreVersion } from "./api/useStore";
import { login } from "./api";
import { store } from "./mock/store";
import { ROLE_LABEL } from "./domain/types";
import { COLORS } from "./theme";

const { Header, Sider, Content } = Layout;

export default function AppShell() {
  const loc = useLocation();
  const nav = useNavigate();
  const user = useCurrentUser();
  useStoreVersion();
  const current = findNavByPath(loc.pathname);

  const items = useMemo(
    () =>
      NAV.map((g) => ({
        key: g.key,
        type: "group" as const,
        label: g.label,
        children: g.items
          .filter((i) => !i.roles || i.roles.includes(user.role))
          .map((i) => ({
            key: i.key,
            icon: i.icon,
            disabled: i.stage === "M2",
            label:
              i.stage === "M2" ? (
                <Tooltip title="M2 可选扩展，不在本次范围；业务确认后再做" placement="right">
                  <span>{i.label}</span>
                </Tooltip>
              ) : (
                <Link to={i.path}>
                  {i.label}
                  {i.stage === "M1" && <Tag color="orange" style={{ marginLeft: 6, fontSize: 10, lineHeight: "16px" }}>M1</Tag>}
                </Link>
              ),
          })),
      })),
    [user.role],
  );

  return (
    <Layout style={{ minHeight: "100vh" }}>
      <Header style={{ display: "flex", alignItems: "center", justifyContent: "space-between", borderBottom: `1px solid ${COLORS.border}`, padding: "0 20px" }}>
        <Space size={12}>
          <div style={{ width: 28, height: 28, borderRadius: 8, background: COLORS.accent, color: "#fff", display: "flex", alignItems: "center", justifyContent: "center", fontWeight: 700 }}>S</div>
          <Typography.Text strong style={{ fontSize: 16 }}>备件变卖</Typography.Text>
          <Typography.Text type="secondary">spareparts-shop · 原型（数据为样例，刷新即重置）</Typography.Text>
        </Space>
        <Space size={12}>
          <span className="muted" style={{ fontSize: 12 }}>以谁的身份查看：</span>
          <Select
            size="small"
            style={{ width: 200 }}
            value={user.userId}
            options={store.users.map((u) => ({ value: u.userId, label: `${u.name} · ${u.title}（${ROLE_LABEL[u.role]}）` }))}
            onChange={(v) => login(v).then(() => { if (current?.roles && !current.roles.includes(store.users.find((u) => u.userId === v)!.role)) nav("/ready"); })}
          />
        </Space>
      </Header>
      <Layout>
        <Sider width={228} style={{ borderRight: `1px solid ${COLORS.border}`, background: COLORS.surface }} breakpoint="lg" collapsedWidth={0}>
          <Menu mode="inline" selectedKeys={current ? [current.key] : []} items={items} style={{ border: 0, padding: "8px 8px" }} />
        </Sider>
        <Content>
          <Suspense fallback={<div style={{ padding: 60, textAlign: "center" }}><Spin /></div>}>
            <Outlet />
          </Suspense>
        </Content>
      </Layout>
    </Layout>
  );
}
