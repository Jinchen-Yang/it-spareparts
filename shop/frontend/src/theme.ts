import { theme, type ThemeConfig } from "antd";
import { tokens, unifiedColors } from "./tokens";
import { unifiedMode } from "./deployment";

/**
 * 灰白主题：浅灰画布、白色面板、深灰操作，状态信息保留红 / 黄 / 绿。
 * 保持现有信息密度（控件 32px、字号 13）。
 * 所有页面 / 组件只引用这里的 COLORS 或 index.css 里的 --c-* 变量，不写死色值。
 */
export const COLORS = unifiedMode ? unifiedColors : tokens.color;

export const FONT_SANS = "'PingFang SC', 'Microsoft YaHei', 'Segoe UI', system-ui, sans-serif";
export const FONT_MONO = "'SFMono-Regular', Menlo, Consolas, monospace";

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
    colorSuccessBg: COLORS.tag.success.background,
    colorSuccessBorder: COLORS.tag.success.border,
    colorWarning: COLORS.warning,
    colorWarningBg: COLORS.tag.warning.background,
    colorWarningBorder: COLORS.tag.warning.border,
    colorError: COLORS.danger,
    colorErrorBg: COLORS.tag.danger.background,
    colorErrorBorder: COLORS.tag.danger.border,
    colorBgBase: COLORS.page,
    colorBgLayout: COLORS.page,
    colorBgContainer: COLORS.surface,
    colorBgElevated: COLORS.inset,
    colorText: COLORS.text,
    colorTextSecondary: COLORS.text2,
    colorTextTertiary: COLORS.text3,
    colorTextPlaceholder: COLORS.text3,
    colorTextQuaternary: COLORS.text4,
    colorBorder: COLORS.border,
    colorBorderSecondary: COLORS.borderSoft,
    colorLink: COLORS.accentStrong,
    colorLinkHover: COLORS.text,
    colorLinkActive: COLORS.text,
    borderRadius: tokens.radius.md,
    borderRadiusLG: tokens.radius.lg,
    borderRadiusSM: tokens.radius.sm,
    controlHeight: 32,
    fontSize: tokens.fontSize.sm,
    fontFamily: FONT_SANS,
    boxShadow: COLORS.shadow,
    boxShadowSecondary: COLORS.shadow,
  },
  components: {
    Layout: { headerBg: COLORS.header, headerColor: COLORS.text, headerHeight: tokens.layout.headerHeight, bodyBg: COLORS.page, siderBg: COLORS.header },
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
      itemBorderRadius: tokens.radius.md,
      itemHeight: 34,
      itemMarginBlock: 2,
      groupTitleFontSize: 11,
    },
    Card: { headerBg: COLORS.surface, colorBorderSecondary: COLORS.border, headerFontSize: tokens.fontSize.sm, paddingLG: tokens.space.lg },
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
