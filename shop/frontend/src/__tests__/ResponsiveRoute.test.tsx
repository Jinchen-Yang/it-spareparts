// @vitest-environment jsdom
import { cleanup, render, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import App from "../App";
import { json, product } from "./export-fixtures";

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
it.each([
  [701, "/m/pn?stock=all&q=SYNTH#list", "/pn?stock=all&q=SYNTH#list"],
  [1024, "/m/pn/pn-export?grade=bad", "/pn/pn-export?grade=bad"],
  [700, "/pn?stock=all&q=SYNTH", "/m/pn?stock=all&q=SYNTH"],
  [375, "/pn/pn-export?grade=bad", "/m/pn/pn-export?grade=bad"],
  [1024, "/m/capture", "/m/capture"],
  [1024, "/m/pn/pn-export/photos?grade=bad", "/m/pn/pn-export/photos?grade=bad"],
] as const)("宽度 %i 访问 %s 保留查询与可用页面", async (width, path, expected) => {
  window.history.replaceState({}, "", path);
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: query === "(max-width: 700px)" && width <= 700, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() })));
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url === "/api/auth/me") return json({ user: { id: "u", role: "user", display_name: "合成员工" }, csrf_token: "synthetic" });
    if (url === "/api/pn/pn-export") return json(product);
    if (url === "/api/system/cloud-images") return json({ state: "ready" });
    if (url.includes("/runs")) return json({ runs: [], requests: [], latest_job: null, threshold: 0.7 });
    return json({ items: [], total: 0 });
  }));
  render(<App />);
  await waitFor(() => expect(document.querySelector(".product-page")).toBeTruthy());
  await waitFor(() => expect(`${location.pathname}${location.search}${location.hash}`).toBe(expected));
});
