import PageSkeleton from "./components/PageSkeleton";
import PageErrorBoundary from "./components/PageErrorBoundary";
import { Suspense, useContext, useState, type CSSProperties, type ReactNode } from "react";
import { Outlet } from "react-router-dom";
import { Alert, Button, Drawer, Grid, Layout, Menu, Modal } from "antd";
import { ArrowRightOutlined, MenuFoldOutlined, MenuUnfoldOutlined, ShopOutlined } from "@ant-design/icons";
import { UnifiedContext } from "./UnifiedAccess";
import { COLORS, SHELL_LAYOUT } from "./theme";
import { APP_VERSION, CHANGELOG, LATEST } from "./version";
import type { NavItem } from "./nav";
import ChangePasswordModal from "./components/ChangePasswordModal";
import { TaxPolicyBoundary } from "./context/TaxBasis";
import { ShellHeader, shellHeaderMode } from "./shell/ShellHeader";
import { useShellNavigation } from "./shell/useShellNavigation";

export { shellHeaderMode, type ShellHeaderMode } from "./shell/ShellHeader";

const { Content, Sider } = Layout;

const SIDER_WIDTH = 224;
const SIDER_COLLAPSED = 72;

function Brand({ collapsed }: { collapsed?: boolean }) {
  return (
    <div
      style={{
        height: `var(--mb-shell-header-height, ${SHELL_LAYOUT.headerHeight}px)`, flexShrink: 0, display: "flex", alignItems: "center",
        justifyContent: collapsed ? "center" : "flex-start",
        gap: 8, padding: collapsed ? 0 : "0 20px",
        borderBottom: `1px solid ${COLORS.borderSoft}`,
        overflow: "hidden", whiteSpace: "nowrap",
      }}
    >
      <span
        style={{
          width: 22, height: 22, borderRadius: 7, flex: "none",
          background: COLORS.accent, display: "inline-flex",
          alignItems: "center", justifyContent: "center",
          color: "#F3F8FA", fontSize: 13, fontWeight: 500,
        }}
      >
        IT
      </span>
      {!collapsed && (
        <span style={{ color: COLORS.text, fontWeight: 600, fontSize: 15, letterSpacing: "-0.2px" }}>
          备件智能管理系统
        </span>
      )}
    </div>
  );
}

export default function AppShell({
  allowed,
  onLogout,
  onToken,
  notice,
}: {
  allowed: NavItem[];
  onLogout: () => void;
  onToken: (token: string) => void;
  notice?: ReactNode;
}) {
  const screens = Grid.useBreakpoint();
  // md 未计算完成(首帧 undefined)按桌面处理，避免闪抽屉
  const headerMode = shellHeaderMode(screens);
  const isMobile = headerMode === "mobile";
  const {
    pathname, active, detail, prefetchProject, drawerOpen, setDrawerOpen,
    menuItems, resolvedOpenKeys, onOpenChange, onMenuClick,
  } = useShellNavigation(allowed, isMobile);

  const [collapsed, setCollapsed] = useState(false);
  const membership = useContext(UnifiedContext);
  const compactLink = collapsed && !isMobile;
  const [changelogOpen, setChangelogOpen] = useState(false);
  const [changePwOpen, setChangePwOpen] = useState(false);
  const [showWhatsNew, setShowWhatsNew] = useState(
    () => localStorage.getItem("seen_version") !== APP_VERSION,
  );
  const dismissWhatsNew = () => {
    localStorage.setItem("seen_version", APP_VERSION);
    setShowWhatsNew(false);
  };

  const shopLink = membership?.shop === true && (
    <div style={{ padding: 12, borderTop: `1px solid ${COLORS.borderSoft}` }}>
      <Button
        href="/shop/" block icon={<ShopOutlined />} title="电商子公司" aria-label="电商子公司"
        style={{
          height: 40, background: COLORS.accentSoft, color: COLORS.accentStrong,
          border: "none", boxShadow: "none", justifyContent: compactLink ? "center" : "flex-start",
        }}
      >
        {!compactLink && <><span>电商子公司</span><ArrowRightOutlined style={{ marginLeft: "auto" }} /></>}
      </Button>
    </div>
  );

  const menu = (
    <Menu
      mode="inline"
      selectedKeys={active ? [active.key] : []}
      openKeys={resolvedOpenKeys}
      onOpenChange={onOpenChange}
      onClick={onMenuClick}
      items={menuItems}
      style={{ borderInlineEnd: "none", background: "transparent", padding: "8px 8px 16px" }}
    />
  );

  return (
    <Layout style={{
      minHeight: "100vh",
      "--mb-shell-header-height": `${SHELL_LAYOUT.headerHeight}px`,
      "--mb-shell-content-padding": `${isMobile ? SHELL_LAYOUT.mobileContentPadding : SHELL_LAYOUT.contentPadding}px`,
    } as CSSProperties}>
      {!isMobile && (
        <Sider
          theme="light"
          width={SIDER_WIDTH}
          collapsedWidth={SIDER_COLLAPSED}
          collapsible
          collapsed={collapsed}
          trigger={null}
          style={{
            position: "sticky", top: 0, height: "100vh",
            borderRight: `1px solid ${COLORS.border}`, background: COLORS.surface,
          }}
        >
          <div style={{ height: "100%", display: "flex", flexDirection: "column" }}>
            <Brand collapsed={collapsed} />
            <div style={{ flex: 1, overflowY: "auto", minHeight: 0 }}>{menu}</div>
            {shopLink}
            {/* 可访问的收起控件：真实 button（Tab 可聚焦、Enter/Space 生效、aria-* 齐全），
                取代 antd 默认的 <div> trigger（无语义、键盘不可达） */}
            <Button
              type="text"
              aria-label={collapsed ? "展开侧边栏" : "收起侧边栏"}
              aria-expanded={!collapsed}
              onClick={() => setCollapsed((c) => !c)}
              icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
              style={{
                height: 44, borderRadius: 0, flex: "none",
                borderTop: `1px solid ${COLORS.borderSoft}`,
                display: "flex", alignItems: "center",
                justifyContent: collapsed ? "center" : "flex-start",
                paddingInline: collapsed ? 0 : 20, color: COLORS.text2,
              }}
            >
              {!collapsed && "收起"}
            </Button>
          </div>
        </Sider>
      )}

      <Layout style={{ minWidth: 0 }}>
        <ShellHeader
          headerMode={headerMode}
          active={active}
          detail={detail}
          onOpenMenu={() => setDrawerOpen(true)}
          onChangePassword={() => setChangePwOpen(true)}
          onChangelog={() => setChangelogOpen(true)}
          onLogout={onLogout}
        />

        <Content style={{ padding: "var(--mb-shell-content-padding)", background: COLORS.page }}
          onMouseOver={prefetchProject} onFocus={prefetchProject}>
          {showWhatsNew && (
            <Alert
              type="success"
              showIcon
              closable
              onClose={dismissWhatsNew}
              style={{ marginBottom: 16 }}
              message={`本次更新 · v${APP_VERSION}（${LATEST.date}）`}
              description={
                <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>
                  {LATEST.items.map((it, i) => <li key={i}>{it}</li>)}
                </ul>
              }
              action={
                <Button size="small" type="link" onClick={() => setChangelogOpen(true)}>
                  完整日志
                </Button>
              }
            />
          )}
          {notice}
          <TaxPolicyBoundary>
            <PageErrorBoundary key={pathname}>
              <Suspense fallback={<PageSkeleton />}>
                <Outlet />
              </Suspense>
            </PageErrorBoundary>
          </TaxPolicyBoundary>
        </Content>
      </Layout>

      {isMobile && (
        <Drawer
          placement="left"
          open={drawerOpen}
          onClose={() => setDrawerOpen(false)}
          width={Math.min(280, window.innerWidth - 56)}
          styles={{ body: { padding: 0, display: "flex", flexDirection: "column" } }}
          title={null}
          closable={false}
        >
          <Brand />
          <div style={{ flex: 1, overflowY: "auto" }}>{menu}</div>
          {shopLink}
        </Drawer>
      )}

      <ChangePasswordModal
        open={changePwOpen}
        onClose={() => setChangePwOpen(false)}
        onChanged={onToken}
      />
      <Modal
        open={changelogOpen}
        onCancel={() => setChangelogOpen(false)}
        footer={null}
        title="更新日志"
      >
        {CHANGELOG.map((e) => (
          <div key={e.version} style={{ marginBottom: 14 }}>
            <div style={{ fontWeight: 600 }}>
              v{e.version}
              <span style={{ color: COLORS.text2, fontWeight: 400, fontSize: 12.5, marginLeft: 8 }}>
                {e.date}
              </span>
            </div>
            <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>
              {e.items.map((it, i) => <li key={i}>{it}</li>)}
            </ul>
          </div>
        ))}
      </Modal>
    </Layout>
  );
}
