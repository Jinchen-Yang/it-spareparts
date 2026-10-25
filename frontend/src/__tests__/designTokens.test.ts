import { readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { tokens, tokenCssVariables } from "../tokens";
import { COLORS, themeConfig } from "../theme";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const css = readFileSync(join(root, "index.css"), "utf8");
function keys(value: object) { return Object.keys(value).sort(); }
function cssSources(directory: string): string[] {
  return readdirSync(directory, { withFileTypes: true }).flatMap(entry => {
    const path = join(directory, entry.name);
    return entry.isDirectory() ? cssSources(path) : path.endsWith(".css") ? [readFileSync(path, "utf8")] : [];
  });
}

describe("两仓设计 token 公共契约 (itsp 408 / #68)", () => {
  it("镜像 itsp 完整键名，仅保留商城 signal 扩展", () => {
    expect(keys(tokens)).toEqual(keys({ color: 0, space: 0, fontSize: 0, radius: 0, shadow: 0, breakpoint: 0, layout: 0 }));
    expect(keys(tokens.color)).toEqual("page surface inset header accent accentStrong accentSoft accentSoftBorder text text2 text3 text4 border borderSoft danger warning success shadow hover scrollbar scrollbarHover onAccentSoft onAccentSoftBorder tag status signal".split(" ").sort());
    expect(keys(tokens.color.tag)).toEqual(["danger", "info", "success", "warning"]);
    for (const tag of Object.values(tokens.color.tag)) expect(keys(tag)).toEqual(["background", "border", "text"]);
    expect(keys(tokens.color.status)).toEqual(["ai", "confirmed", "failed", "manual", "pending"]);
    expect(tokens.space).toEqual({ xs: 4, sm: 8, md: 12, lg: 16, xl: 24, xxl: 32 });
    expect(tokens.fontSize).toEqual({ xs: 12, sm: 13, md: 14, lg: 16, xl: 20, xxl: 24 });
    expect(tokens.radius).toEqual({ sm: 4, md: 6, lg: 8 });
    expect(keys(tokens.shadow)).toEqual(["card", "input", "none"]);
    expect(tokens.breakpoint).toEqual({ mobile: 700, xs: 480, sm: 576, md: 768, lg: 992, xl: 1200, xxl: 1600 });
    expect(tokens.layout).toEqual({ headerHeight: 64, contentPadding: 22, mobileContentPadding: 16 });
    expect(tokenCssVariables["--c-layout-mobile-header-height"]).toBe("56px");
  });

  it("COLORS 兼容导出和 AntD 使用 token，保留 13px 字号和原控件圆角", () => {
    expect(COLORS).toBe(tokens.color);
    expect(COLORS.shadow).toBe(tokens.shadow.card);
    expect(themeConfig.token).toMatchObject({
      colorPrimary: tokens.color.accent, colorBgLayout: tokens.color.page,
      colorSuccess: tokens.color.success, colorError: tokens.color.danger,
      colorWarning: tokens.color.warning, colorBorderSecondary: tokens.color.borderSoft,
      colorSuccessBg: tokens.color.tag.success.background, colorSuccessBorder: tokens.color.tag.success.border,
      colorWarningBg: tokens.color.tag.warning.background, colorErrorBg: tokens.color.tag.danger.background,
      colorTextQuaternary: tokens.color.text4,
      borderRadius: tokens.radius.md, borderRadiusLG: tokens.radius.lg, borderRadiusSM: tokens.radius.sm,
      fontSize: tokens.fontSize.sm,
    });
    expect(themeConfig.components?.Layout?.headerHeight).toBe(tokens.layout.headerHeight);
  });

  it("顶栏 CSS 与主题共享高度映射，保持 PR1 桌面与手机尺寸", () => {
    const navigation = readFileSync(join(root, "components/AppNavigation.css"), "utf8");
    const desktop = navigation.match(/\.app-layout > \.app-header\s*\{([^}]+)\}/)?.[1] ?? "";
    expect(desktop).toContain("height: var(--c-layout-header-height)");
    expect(desktop).toContain("min-height: var(--c-layout-header-height)");
    const mobile = navigation.slice(navigation.indexOf("@media (--shop-mobile)"));
    expect(mobile).toContain("min-height: var(--c-layout-mobile-header-height)");
    expect(mobile).toContain("height: var(--c-layout-mobile-header-height)");
    expect(css).toMatch(/\.app-header\s*\{[^}]*min-height: var\(--c-layout-header-height\)/);
    expect(css).toMatch(/\.global-upload-bar\s*\{[^}]*background: var\(--c-success\)/);
  });

  it("index.css :root 与映射逐键一致，全部样式表使用的 --c-* 都有定义", () => {
    const block = css.match(/:root\s*\{([^}]+)\}/)?.[1] ?? "";
    const declarations = [...block.matchAll(/(--c-[\w-]+):\s*([^;]+);/g)];
    const definitions = Object.fromEntries(declarations.map(([, name, value]) => [name, value.trim()]));
    expect(declarations).toHaveLength(Object.keys(definitions).length);
    expect(definitions).toEqual(tokenCssVariables);
    expect(definitions["--c-text2"]).toBe(tokens.color.text2);
    expect(definitions["--c-text3"]).toBe(tokens.color.text3);
    for (const source of cssSources(root)) for (const [, name] of source.matchAll(/var\((--c-[\w-]+)/g)) {
      expect(definitions, name).toHaveProperty(name);
    }
  });
});
