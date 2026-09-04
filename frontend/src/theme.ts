import { theme, type ThemeConfig } from "antd";

/**
 * 「控制台」主题：深蓝黑底、冷色分层、电光蓝为主色、青色作数据高亮。
 * 与 it-spareparts 的暖白主题刻意区分；密度更高（控件 32px、字号 13）。
 * 所有页面 / 组件只引用这里的 COLORS 或 index.css 里的 --c-* 变量，不写死色值。
 */
export const COLORS = {
  page: "#0B1220",           // 画布底
  surface: "#111A2B",        // 卡片 / 面板
  inset: "#182439",          // 卡内嵌套 / 表头 / 悬浮
  header: "#0E1627",         // 顶栏 / 侧栏
  accent: "#4C8DFF",         // 主色：电光蓝
  accentStrong: "#8FB8FF",   // 关键数字 / 链接
  accentSoft: "#16233D",     // 蓝色提醒底
  accentSoftBorder: "#2A3F66",
  signal: "#22D3EE",         // 青色：数据 / 信号线，克制使用
  text: "#E7EEF9",
  text2: "#A3B3CC",
  text3: "#7C8DA8",
  border: "#24324B",
  borderSoft: "#1C2940",
  danger: "#F26D7D",
  warning: "#F5B14B",
  success: "#3DD598",
  shadow: "0 0 0 1px rgba(76,141,255,.08), 0 8px 24px rgba(0,0,0,.35)",
};

export const FONT_SANS = "'IBM Plex Sans', 'PingFang SC', 'Microsoft YaHei', 'Segoe UI', system-ui, sans-serif";
export const FONT_MONO = "'JetBrains Mono', 'SFMono-Regular', Menlo, Consolas, monospace";

export const themeConfig: ThemeConfig = {
  algorithm: theme.darkAlgorithm,
  token: {
    colorPrimary: COLORS.accent,
    colorInfo: COLORS.accent,
    colorSuccess: COLORS.success,
    colorWarning: COLORS.warning,
    colorError: COLORS.danger,
    colorBgBase: COLORS.page,
    colorBgLayout: COLORS.page,
    colorBgContainer: COLORS.surface,
    colorBgElevated: COLORS.inset,
    colorText: COLORS.text,
    colorTextSecondary: COLORS.text2,
    colorTextTertiary: COLORS.text3,
    colorTextQuaternary: "#5B6B85",
    colorBorder: COLORS.border,
    colorBorderSecondary: COLORS.borderSoft,
    colorLink: COLORS.accentStrong,
    colorLinkHover: COLORS.signal,
    borderRadius: 6,
    borderRadiusLG: 8,
    borderRadiusSM: 4,
    controlHeight: 32,
    fontSize: 13,
    fontFamily: FONT_SANS,
    boxShadow: COLORS.shadow,
    boxShadowSecondary: COLORS.shadow,
  },
  components: {
    Layout: { headerBg: COLORS.header, headerColor: COLORS.text, headerHeight: 52, bodyBg: COLORS.page, siderBg: COLORS.header },
    Menu: {
      darkItemBg: COLORS.header,
      darkSubMenuItemBg: COLORS.header,
      darkItemColor: COLORS.text2,
      darkItemHoverColor: COLORS.text,
      darkItemHoverBg: COLORS.inset,
      darkItemSelectedColor: COLORS.text,
      darkItemSelectedBg: COLORS.accentSoft,
      darkGroupTitleColor: COLORS.text3,
      itemBorderRadius: 6,
      itemHeight: 34,
      itemMarginBlock: 2,
      groupTitleFontSize: 11,
    },
    Card: { headerBg: COLORS.surface, colorBorderSecondary: COLORS.border, headerFontSize: 13, paddingLG: 16 },
    Table: { headerBg: COLORS.inset, headerColor: COLORS.text2, rowHoverBg: COLORS.inset, borderColor: COLORS.borderSoft, cellPaddingBlockSM: 6, headerSplitColor: "transparent" },
    Tag: { defaultBg: COLORS.inset, defaultColor: COLORS.text2 },
    Descriptions: { labelBg: COLORS.inset },
    Segmented: { itemSelectedBg: COLORS.accentSoft, itemSelectedColor: COLORS.accentStrong, trackBg: COLORS.inset },
    Tabs: { inkBarColor: COLORS.signal, itemSelectedColor: COLORS.text, itemColor: COLORS.text2 },
    Badge: { colorBgContainer: COLORS.surface },
    Timeline: { tailColor: COLORS.border },
    Input: { activeBorderColor: COLORS.accent, hoverBorderColor: COLORS.accentSoftBorder },
    Select: { optionSelectedBg: COLORS.accentSoft },
  },
};
