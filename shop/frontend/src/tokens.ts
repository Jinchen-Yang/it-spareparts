// 与 it-spareparts 镜像语义结构，保留商城灰白外观；新增颜色只在此定义。
const shadow = {
  card: "0 2px 6px rgba(24,24,27,.04), 0 12px 32px rgba(24,24,27,.08)",
  input: "0 2px 10px rgba(0,0,0,0.04)",
  none: "none",
};

const color = {
  page: "#F6F6F6",
  surface: "#FFFFFF",
  inset: "#F4F4F5",
  header: "#FFFFFF",
  accent: "#3F3F46",
  accentStrong: "#27272A",
  accentSoft: "#F4F4F5",
  accentSoftBorder: "#D4D4D8",
  signal: "#52525B", // 商城兼容扩展：既有主要按钮 hover 色。
  text: "#18181B",
  text2: "#52525B",
  text3: "#6B6B73",
  text4: "#A1A1AA",
  border: "#D4D4D8",
  borderSoft: "#E4E4E7",
  danger: "#B42318",
  warning: "#A15C00",
  success: "#237447",
  shadow: shadow.card, // COLORS.shadow 兼容；新代码使用 tokens.shadow.card。
  hover: "#F4F4F5",
  scrollbar: "#D4D4D8",
  scrollbarHover: "#A1A1AA",
  onAccentSoft: "rgba(255,255,255,0.25)",
  onAccentSoftBorder: "rgba(255,255,255,0.4)",
  tag: {
    danger: { text: "#B42318", background: "#FFF3F2", border: "#F0C5C1" },
    warning: { text: "#A15C00", background: "#FFF8EB", border: "#EAD2A6" },
    success: { text: "#237447", background: "#F0F8F3", border: "#B8DCC5" },
    // 既有贴码识别「待确认新 PN」蓝色；普通强调/操作仍为中性灰。
    info: { text: "#145AB8", background: "#EEF5FF", border: "#BED3F1" },
  },
};

export const tokens = {
  color: {
    ...color,
    status: {
      pending: color.warning,
      ai: color.accent,
      confirmed: color.success,
      manual: color.warning,
      failed: color.danger,
    },
  },
  space: { xs: 4, sm: 8, md: 12, lg: 16, xl: 24, xxl: 32 },
  fontSize: { xs: 12, sm: 13, md: 14, lg: 16, xl: 20, xxl: 24 },
  radius: { sm: 4, md: 6, lg: 8 },
  shadow,
  breakpoint: { xs: 480, sm: 576, md: 768, lg: 992, xl: 1200, xxl: 1600, mobile: 700 },
  layout: { headerHeight: 64, contentPadding: 22, mobileContentPadding: 16 },
} as const;
export const mobileMediaQuery = `(max-width: ${tokens.breakpoint.mobile}px)`;

// 与主站 frontend/src/tokens.ts 对齐。商城专用控件和手机断点继续使用原值。
export const unifiedColors = {
  ...tokens.color,
  page: "#F4F1EC", inset: "#F6F3EE",
  accent: "#3E6FD1", accentStrong: "#2C56AE", accentSoft: "#EEF3FC", accentSoftBorder: "#DBE6F8",
  signal: "#2C56AE", text: "#2A2722", text2: "#6B665E", text3: "#787264", text4: "#B6B0A6",
  border: "#E9E5DE", borderSoft: "#F0EDE7", hover: "#F7F5F1",
  danger: "#BE564B", warning: "#B07C33", success: "#4F875C",
};

/** 保留商城 text2/text3 命名，其余驼峰转短横线；尺寸以 px 映射。 */
function cssVariables(value: object, prefix: string, unit = ""): Record<string, string> {
  return Object.fromEntries(Object.entries(value).flatMap(([key, item]) => {
    const name = `${prefix}-${key.replace(/([a-z])([A-Z])/g, "$1-$2").toLowerCase()}`;
    return typeof item === "object"
      ? Object.entries(cssVariables(item, name, unit))
      : [[name, `${item}${typeof item === "number" ? unit : ""}`]];
  }));
}

export const unifiedVariables = cssVariables(unifiedColors, "--c");

// index.css :root 是此映射的静态副本；designTokens.test.ts 逐键阻止漂移。
export const tokenCssVariables: Record<string, string> = {
  ...cssVariables(tokens.color, "--c"),
  ...cssVariables(tokens.space, "--c-space", "px"),
  ...cssVariables(tokens.fontSize, "--c-font-size", "px"),
  ...cssVariables(tokens.radius, "--c-radius", "px"),
  ...cssVariables(tokens.shadow, "--c-shadow"),
  ...cssVariables(tokens.breakpoint, "--c-breakpoint", "px"),
  ...cssVariables(tokens.layout, "--c-layout", "px"),
  // PR1 手机紧凑顶栏比桌面低一个 sm 间距：64 - 8 = 56px。
  "--c-layout-mobile-header-height": `${tokens.layout.headerHeight - tokens.space.sm}px`,
};
