import { theme, type ThemeConfig } from "antd";

/**
 * 灰白主题：浅灰画布、白色面板、深灰操作，状态信息保留红 / 黄 / 绿。
 * 保持现有信息密度（控件 32px、字号 13）。
 * 所有页面 / 组件只引用这里的 COLORS 或 index.css 里的 --c-* 变量，不写死色值。
 */
export const COLORS = {
  page: "#F6F6F6",           // 画布底
  surface: "#FFFFFF",        // 卡片 / 面板
  inset: "#F4F4F5",          // 卡内嵌套 / 表头 / 悬浮
  header: "#FFFFFF",         // 顶栏 / 侧栏
  accent: "#3F3F46",         // 主要操作
  accentStrong: "#27272A",   // 关键数字 / 链接
  accentSoft: "#F4F4F5",     // 选中项 / 提示底
  accentSoftBorder: "#D4D4D8",
  signal: "#52525B",
  text: "#18181B",
  text2: "#52525B",
  text3: "#6B6B73",
  border: "#D4D4D8",
  borderSoft: "#E4E4E7",
  danger: "#B42318",
  warning: "#A15C00",
  success: "#237447",
  shadow: "0 2px 6px rgba(24,24,27,.04), 0 12px 32px rgba(24,24,27,.08)",
};

export const FONT_SANS = "'IBM Plex Sans', 'PingFang SC', 'Microsoft YaHei', 'Segoe UI', system-ui, sans-serif";
export const FONT_MONO = "'JetBrains Mono', 'SFMono-Regular', Menlo, Consolas, monospace";

export const themeConfig: ThemeConfig = {
  algorithm: theme.defaultAlgorithm,
  token: {
    colorPrimary: COLORS.accent,
    colorPrimaryHover: COLORS.signal,
    colorPrimaryActive: COLORS.text,
    colorPrimaryBg: COLORS.accentSoft,
    colorPrimaryBgHover: COLORS.borderSoft,
    colorPrimaryBorder: COLORS.accentSoftBorder,
    colorInfo: COLORS.accent,
    colorInfoBg: COLORS.accentSoft,
    colorInfoBorder: COLORS.border,
    colorSuccess: COLORS.success,
    colorSuccessBg: "#F0F8F3",
    colorSuccessBorder: "#B8DCC5",
    colorWarning: COLORS.warning,
    colorWarningBg: "#FFF8EB",
    colorWarningBorder: "#EAD2A6",
    colorError: COLORS.danger,
    colorErrorBg: "#FFF3F2",
    colorErrorBorder: "#F0C5C1",
    colorBgBase: COLORS.page,
    colorBgLayout: COLORS.page,
    colorBgContainer: COLORS.surface,
    colorBgElevated: COLORS.inset,
    colorText: COLORS.text,
    colorTextSecondary: COLORS.text2,
    colorTextTertiary: COLORS.text3,
    colorTextPlaceholder: COLORS.text3,
    colorTextQuaternary: "#A1A1AA",
    colorBorder: COLORS.border,
    colorBorderSecondary: COLORS.borderSoft,
    colorLink: COLORS.accentStrong,
    colorLinkHover: COLORS.text,
    colorLinkActive: COLORS.text,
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
      itemBg: COLORS.header,
      itemColor: COLORS.text2,
      itemHoverColor: COLORS.text,
      itemHoverBg: COLORS.inset,
      itemSelectedColor: COLORS.text,
      itemSelectedBg: COLORS.accentSoft,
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
    Tabs: { inkBarColor: COLORS.accent, itemSelectedColor: COLORS.text, itemColor: COLORS.text2 },
    Badge: { colorBgContainer: COLORS.surface },
    Timeline: { tailColor: COLORS.border },
    Input: { activeBorderColor: COLORS.accent, hoverBorderColor: COLORS.accentSoftBorder },
    Select: { optionSelectedBg: COLORS.accentSoft },
  },
};
