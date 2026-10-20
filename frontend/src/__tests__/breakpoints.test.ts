import { readFileSync } from "node:fs";
import { expect, it } from "vitest";
import postcss from "postcss";
import { shopBreakpoints } from "../../scripts/shopBreakpoints";
import { mobileMediaQuery, tokens } from "../tokens";

it("商城手机断点由 token 同时生成 JS 查询与原生 CSS media，700/701 不重叠", async () => {
  expect(mobileMediaQuery).toBe("(max-width: 700px)");
  expect(tokens.breakpoint.mobile).toBe(700);
  const css = await postcss([shopBreakpoints()]).process("@media (--shop-mobile){.a{display:none}} @media (--shop-desktop){.b{display:none}}", { from: undefined });
  expect(css.css).toContain("@media (max-width: 700px)");
  expect(css.css).toContain("@media (min-width: 701px)");
  const changed = await postcss([shopBreakpoints(720)]).process("@media (--shop-mobile){.a{display:none}} @media (--shop-desktop){.b{display:none}}", { from: undefined });
  expect(changed.css).toContain("@media (max-width: 720px)");
  expect(changed.css).toContain("@media (min-width: 721px)");
});

it.each(["index.css", "components/AppNavigation.css", "pages/ProductListPage.css"])("%s 不保留各自写死的 700/701 手机断点", async (file) => {
  const source = readFileSync(new URL(`../${file}`, import.meta.url), "utf8");
  expect(source).not.toMatch(/@media[^{]*(?:700|701)px/);
  const { css } = await postcss([shopBreakpoints()]).process(source, { from: undefined });
  expect(css).not.toContain("(--shop-mobile)");
  expect(css).not.toContain("(--shop-desktop)");
  expect(css).toContain("(max-width: 700px)");
});
