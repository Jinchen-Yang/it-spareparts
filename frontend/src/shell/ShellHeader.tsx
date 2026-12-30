import { ArrowLeftOutlined, MenuOutlined, UserOutlined } from "@ant-design/icons";
import { Breadcrumb, Button, Dropdown, Layout, Tag, type MenuProps } from "antd";
import { useNavigate } from "react-router-dom";
import { NAV_GROUPS, type DetailRoute, type NavItem } from "../nav";
import { COLORS } from "../theme";
import { APP_VERSION } from "../version";

const { Header } = Layout;

export type ShellHeaderMode = "mobile" | "tablet" | "desktop";

/** Ant Design md starts at exactly 768px; lg starts at 992px.  The old desktop
 * action row overflowed the 544px content area at 768px (after the sider).
 * Tablet mode keeps the desktop sider but uses the compact user-menu header. */
export function shellHeaderMode(screens: { md?: boolean; lg?: boolean }): ShellHeaderMode {
  if (screens.md === false) return "mobile";
  if (screens.lg === false) return "tablet";
  return "desktop";
}

interface ShellHeaderProps {
  headerMode: ShellHeaderMode;
  active?: NavItem;
  detail?: DetailRoute;
  onOpenMenu: () => void;
  onChangePassword: () => void;
  onChangelog: () => void;
  onLogout: () => void;
}

export function ShellHeader({
  headerMode, active, detail, onOpenMenu, onChangePassword, onChangelog, onLogout,
}: ShellHeaderProps) {
  const navigate = useNavigate();
  const isMobile = headerMode === "mobile";
  const compactHeader = headerMode !== "desktop";
  const role = localStorage.getItem("role") || "";
  const name = localStorage.getItem("name") || "";
  const roleMap: Record<string, string> = {
    admin: "管理员", boss: "老板", sales: "销售", purchaser: "采购", readonly: "只读",
  };

  const group = NAV_GROUPS.find((g) => active && g.items.some((it) => it.key === active.key));
  const breadcrumbItems = active
    ? [
        ...(group?.label ? [{ title: group.label }] : []),
        { title: active.label },
        ...(detail ? [{ title: detail.label }] : []),
      ]
    : detail ? [{ title: detail.label }] : [];

  // 移动端把次级入口收进用户菜单，顶栏只留 菜单/标题/用户 三件事
  const userMenuItems: MenuProps["items"] = [
    {
      key: "who",
      disabled: true,
      label: (
        <span>
          {name || "未命名"}
          {role && (
            <Tag style={{ marginInlineStart: 8 }} color={role === "admin" ? "blue" : "default"}>
              {roleMap[role] || role}
            </Tag>
          )}
        </span>
      ),
    },
    { type: "divider" },
    { key: "changePw", label: "修改密码" },
    { key: "manual", label: "使用说明" },
    { key: "changelog", label: `更新日志 · v${APP_VERSION}` },
    { type: "divider" },
    { key: "logout", label: "退出登录" },
  ];
  const onUserMenu: MenuProps["onClick"] = ({ key }) => {
    if (key === "changePw") onChangePassword();
    else if (key === "manual") window.open("/manual.html", "_blank", "noopener");
    else if (key === "changelog") onChangelog();
    else if (key === "logout") onLogout();
  };

  return (
    <Header
      data-shell-header-mode={headerMode}
      style={{
        display: "flex", alignItems: "center", gap: 8,
        paddingInline: "var(--mb-shell-content-padding)",
        height: "var(--mb-shell-header-height)",
        lineHeight: "var(--mb-shell-header-height)",
        minWidth: 0,
      }}
    >
      {compactHeader ? (
        <>
          {isMobile && (
            <Button
              type="text"
              icon={<MenuOutlined />}
              aria-label="打开菜单"
              onClick={onOpenMenu}
            />
          )}
          {isMobile && detail && active && (
            <Button type="text" icon={<ArrowLeftOutlined />} aria-label="返回"
              onClick={() => {
                const index = (window.history.state as { idx?: number } | null)?.idx;
                if (typeof index === "number" && index > 0) navigate(-1);
                else navigate(active.path);
              }}>
              返回
            </Button>
          )}
          <span
            style={{
              flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis",
              whiteSpace: "nowrap", fontWeight: 600, fontSize: 15, color: COLORS.text,
            }}
          >
            {active?.label || "备件智能管理系统"}
          </span>
          <Dropdown menu={{ items: userMenuItems, onClick: onUserMenu }} trigger={["click"]}>
            <Button type="text" icon={<UserOutlined />} aria-label="用户菜单" />
          </Dropdown>
        </>
      ) : (
        <>
          <Breadcrumb items={breadcrumbItems} />
          <span style={{ flex: 1 }} />
          <Button
            type="text"
            onClick={onChangelog}
            title="查看更新日志"
            style={{ color: COLORS.text2, fontSize: 12.5, marginRight: 16, paddingInline: 0, whiteSpace: "nowrap" }}
          >
            v{APP_VERSION}
          </Button>
          <a
            href="/manual.html" target="_blank" rel="noopener"
            style={{ color: COLORS.text2, fontSize: 13, marginRight: 16, whiteSpace: "nowrap" }}
          >
            使用说明
          </a>
          <span style={{ display: "inline-flex", alignItems: "center", gap: 8, marginRight: 14, whiteSpace: "nowrap" }}>
            <span style={{ color: COLORS.text, fontSize: 13, fontWeight: 500 }}>{name || "未命名"}</span>
            {role && (
              <Tag style={{ marginInlineEnd: 0 }} color={role === "admin" ? "blue" : "default"}>
                {roleMap[role] || role}
              </Tag>
            )}
          </span>
          <Button onClick={onChangePassword} style={{ marginRight: 8 }}>修改密码</Button>
          <Button onClick={onLogout}>退出</Button>
        </>
      )}
    </Header>
  );
}
