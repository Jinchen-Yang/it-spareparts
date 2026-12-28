// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfigProvider } from "antd";
import PnMasterPanel from "../components/PnMasterPanel";
import { setCsrfToken } from "../api/client";
import { json } from "./export-fixtures";

beforeEach(() => {
  setCsrfToken("test-csrf");
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })));
  const computed = window.getComputedStyle.bind(window); vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computed(element));
});
afterEach(() => { cleanup(); setCsrfToken(null); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const view = (child: React.ReactNode) => <ConfigProvider theme={{ token: { motion: false } }}>{child}</ConfigProvider>;

const part = {
  part_id: 123,
  pn_std: "MASTER-STD",
  status: "active",
  merged_into_id: null,
  version: "v1",
  fields: { brand: "H3C" },
  specs: {},
  aliases: [
    { alias_id: 4, pn_raw: "SHOP-WRITE", pn_std: "MASTER-STD", part_id: 123, source: "shop", status: "active" },
    { alias_id: 5, pn_raw: "IMPORT-WRITE", pn_std: "MASTER-STD", part_id: 123, source: "import", status: "active" },
  ],
  master_source: "import",
};

it("渲染主档 PN、来源和别名，非 shop 别名不提供停用按钮", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json(part)));
  render(view(<PnMasterPanel pnId="pn-1" />));
  expect(await screen.findByText("主档 PN")).toBeTruthy();
  expect(screen.getByText("MASTER-STD")).toBeTruthy();
  expect(screen.getByText("itsp 导入")).toBeTruthy();
  expect(screen.getByText("SHOP-WRITE")).toBeTruthy();
  expect(screen.getByText("IMPORT-WRITE")).toBeTruthy();
  expect(screen.getAllByRole("button", { name: /停\s*用/ })).toHaveLength(1);
  expect(screen.getByText("不可在此停用")).toBeTruthy();
});

it("新增别名提交 pn_raw 并刷新列表", async () => {
  const updated = { ...part, aliases: [...part.aliases, { alias_id: 6, pn_raw: "NEW-ALIAS", pn_std: "MASTER-STD", part_id: 123, source: "shop", status: "active" }] };
  let aliases = part.aliases;
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).endsWith("/master") && init?.method === "GET") return json({ ...part, aliases });
    if (String(input).endsWith("/master/aliases") && init?.method === "POST") { aliases = updated.aliases; return json({ ...updated.aliases.at(-1), already_exists: false }); }
    return json({}, 404);
  });
  vi.stubGlobal("fetch", mock);
  render(view(<PnMasterPanel pnId="pn-1" />));
  await screen.findByText("SHOP-WRITE");
  fireEvent.change(screen.getByLabelText("新别名"), { target: { value: "NEW-ALIAS" } });
  fireEvent.click(screen.getByRole("button", { name: "新增别名" }));
  expect(await screen.findByText("NEW-ALIAS")).toBeTruthy();
  const call = mock.mock.calls.find(([url, init]) => String(url).endsWith("/master/aliases") && init?.method === "POST");
  expect(JSON.parse(String(call?.[1]?.body))).toEqual({ pn_raw: "NEW-ALIAS" });
});

it("停用 shop 别名走 DELETE", async () => {
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).includes("/master/aliases/4") && init?.method === "DELETE") return json({ deleted: true, alias_id: 4 });
    return json(part);
  });
  vi.stubGlobal("fetch", mock);
  render(view(<PnMasterPanel pnId="pn-1" />));
  await screen.findByText("SHOP-WRITE");
  fireEvent.click(screen.getByRole("button", { name: /停\s*用/ }));
  await screen.findByText("停用这个别名？");
  const buttons = screen.getAllByRole("button", { name: /停\s*用/ });
  fireEvent.click(buttons[buttons.length - 1]);
  await waitFor(() => expect(mock.mock.calls.some(([url, init]) => String(url).includes("/master/aliases/4") && init?.method === "DELETE")).toBe(true));
});

it("改名只提交主档 PN 与原因，成功后刷新仍显示主档 PN", async () => {
  let current = part;
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).endsWith("/master/rename") && init?.method === "POST") {
      const body = JSON.parse(String(init.body));
      current = { ...part, pn_std: body.new_pn_std, version: "v2" };
      return json(current);
    }
    return json(current);
  });
  vi.stubGlobal("fetch", mock);
  render(view(<PnMasterPanel pnId="pn-1" />));
  await screen.findByText("MASTER-STD");
  fireEvent.click(screen.getByRole("button", { name: "主档改名" }));
  const input = await screen.findByLabelText("新主档 PN");
  fireEvent.change(input, { target: { value: "RENAMED-STD" } });
  fireEvent.change(screen.getByLabelText("修改原因"), { target: { value: "型号纠错" } });
  fireEvent.click(screen.getByRole("button", { name: /保\s*存/ }));
  expect(await screen.findByText("RENAMED-STD")).toBeTruthy();
  const call = mock.mock.calls.find(([url, init]) => String(url).endsWith("/master/rename") && init?.method === "POST");
  expect(JSON.parse(String(call?.[1]?.body))).toEqual({ new_pn_std: "RENAMED-STD", reason: "型号纠错" });
});

it("404 时不显示主数据区块", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ detail: "未对接主数据" }, 404)));
  const { container } = render(view(<PnMasterPanel pnId="pn-1" />));
  await waitFor(() => expect(container.textContent).not.toContain("正在读取主数据"));
  expect(container.textContent).not.toContain("主档 PN");
});
