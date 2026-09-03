import type { ThemeConfig } from "antd";

// 与 it-spareparts 同一套「暖白 · 极简蓝」主题，用户在两个系统间切换不用重新适应。
export const COLORS = {
  page: "#F4F1EC",
  surface: "#FFFFFF",
  inset: "#F6F3EE",
  header: "#FFFFFF",
  accent: "#3E6FD1",
  accentStrong: "#2C56AE",
  accentSoft: "#EEF3FC",
  accentSoftBorder: "#DBE6F8",
  text: "#2A2722",
  text2: "#6B665E",
  text3: "#787264",
  border: "#E9E5DE",
  borderSoft: "#F0EDE7",
  danger: "#BE564B",
  warning: "#B07C33",
  success: "#4F875C",
  shadow: "0 1px 2px rgba(40,33,24,.05), 0 4px 14px rgba(40,33,24,.05)",
};

export const themeConfig: ThemeConfig = {
  token: {
    colorPrimary: COLORS.accent,
    colorInfo: COLORS.accent,
    colorSuccess: COLORS.success,
    colorWarning: COLORS.warning,
    colorError: COLORS.danger,
    colorBgLayout: COLORS.page,
    colorBgContainer: COLORS.surface,
    colorBgElevated: COLORS.surface,
    colorText: COLORS.text,
    colorTextSecondary: COLORS.text2,
    colorTextTertiary: COLORS.text3,
    colorTextQuaternary: "#B6B0A6",
    colorBorder: COLORS.border,
    colorBorderSecondary: COLORS.borderSoft,
    colorLink: COLORS.accentStrong,
    colorLinkHover: COLORS.accent,
    borderRadius: 8,
    borderRadiusLG: 12,
    controlHeight: 36,
    fontSize: 14,
    fontFamily:
      "'PingFang SC', -apple-system, BlinkMacSystemFont, 'Microsoft YaHei', 'Segoe UI', sans-serif",
  },
  components: {
    Layout: { headerBg: COLORS.header, headerColor: COLORS.text, headerHeight: 56, bodyBg: COLORS.page, siderBg: COLORS.surface },
    Menu: {
      itemColor: COLORS.text2,
      itemSelectedColor: COLORS.accentStrong,
      itemSelectedBg: COLORS.accentSoft,
      itemHoverBg: COLORS.inset,
      itemBorderRadius: 8,
    },
    Card: { headerBg: COLORS.surface, boxShadowTertiary: COLORS.shadow },
    Table: { headerBg: COLORS.inset, headerColor: COLORS.text2, rowHoverBg: COLORS.inset, borderColor: COLORS.borderSoft },
    Tag: { defaultBg: COLORS.inset },
    Descriptions: { labelBg: COLORS.inset },
  },
};
