import type { Plugin } from "postcss";
import { tokens } from "../src/tokens";

/** CSS 变量不能用于 media 条件；在 Vite 的 PostCSS 阶段展开同一 token。 */
export function shopBreakpoints(mobile: number = tokens.breakpoint.mobile): Plugin {
  return {
    postcssPlugin: "shop-breakpoints",
    AtRule: {
      media(rule) {
        rule.params = rule.params
          .replace(/\(--shop-mobile\)/g, `(max-width: ${mobile}px)`)
          .replace(/\(--shop-desktop\)/g, `(min-width: ${mobile + 1}px)`);
      },
    },
  };
}
