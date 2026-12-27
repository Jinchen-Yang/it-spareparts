// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { webcrypto } from "node:crypto";
import { cleanup, configure, fireEvent, render, screen, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { MemoryRouter } from "react-router-dom";
import { setCsrfToken, type WarehouseReceipt } from "../api";
import { PageCacheProvider } from "../cache/PageCache";
import WarehousePage from "../pages/WarehousePage";
import { parseReceipts } from "../pages/warehouse/ReceiptImport";

let actor = "admin-a";
vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: actor, role: "admin" } }) }));

beforeEach(() => {
  actor = "admin-a";
  vi.stubGlobal("crypto", webcrypto);
  configure({ asyncUtilTimeout: 10_000 });
  const computedStyle = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computedStyle(element));
  setCsrfToken("synthetic");
});

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  setCsrfToken(null);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const example = "\uFEFFPN\t档位\t库位\t数量\tSN\r\n001AB\t好件\tA1\t3\t\r\n\r\nB-02\t坏件\thold\t2\t01，02\r\n";
const lines = [
  { pn: "001AB", grade: "good", location: "A1", quantity: 3, serials: [] },
  { pn: "B-02", grade: "bad", location: "HOLD", quantity: 2, serials: ["01", "02"] },
];

it("兼容含表头的 Excel 粘贴、无 SN 的四列和货号前导零", () => {
  expect(parseReceipts(example)).toEqual(lines);
  expect(parseReceipts("001AB\tgood\tA1\t3")).toEqual([lines[0]]);
  expect(parseReceipts("P\t好件\tA\t399960")[0].quantity).toBe(399960);
});

it.each([
  ["", /至少/],
  ["PN\t档位\t库位\t数量\tSN", /至少/],
  ["P\t好件\tA\t1\tSN\t无关", /列/],
  ["P\t其他\tA\t1", /档位/],
  ["P\t坏件\t \t1", /库位/],
  ["P\t好件\tA\t0", /整数/],
  ["P\t好件\tA\t1e3", /整数/],
  ["P\t好件\tA\t399961", /整数/],
  ["P\t好件\tA\t2\tS", /需要 2 个/],
  ["P\t好件\tA\t1\tS\np\t坏件\tA\t1\tS", /第 2 行.*重复/],
  ["P-1\t好件\tA\t1\np－1\t坏件\tA\t1\tS", /第 2 行.*同一 PN/],
  ["P\t好件\tA\t1\n".repeat(101), /100 行/],
  ["P\t好件\tA\t501\t" + Array.from({ length: 501 }, (_, i) => i).join(","), /500 个/],
  [Array.from({ length: 5 }, (_, n) => "PN" + n + "\t好件\tA\t500\t" + Array.from({ length: 500 }, (_, i) => i).join(",")).join("\n"), /2000 个/],
] as const)("入库前拦截不合法明细 %#", (text, reason) => {
  expect(() => parseReceipts(text)).toThrow(reason);
});

function mount(send: (data: WarehouseReceipt) => Response, backend?: string) {
  const writes: WarehouseReceipt[] = [];
  vi.stubGlobal("fetch", vi.fn(async (path: string, options: RequestInit) => {
    if (path.startsWith("/api/warehouse/skus?")) return Response.json({
      enabled: true, backend, items: [], total: 0, page: 1, page_size: 20,
    });
    if (path !== "/api/warehouse/receipts" || options.method !== "POST") throw new Error("未登记请求");
    const data = JSON.parse(String(options.body));
    writes.push(data);
    return send(data);
  }));
  render(<MemoryRouter><ConfigProvider button={{ autoInsertSpace: false }} theme={{ token: { motion: false } }}>
    <PageCacheProvider><WarehousePage /></PageCacheProvider>
  </ConfigProvider></MemoryRouter>);
  return writes;
}

const click = (name: string) => fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name }));
const fill = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } });

it.each(["external", undefined])("外接库房及未返回库房类型时不提供批量入库 %s", async (backend) => {
  mount(() => Response.json({}), backend);
  await screen.findByText("订单核对");
  expect(screen.queryByText("批量入库")).toBeNull();
});

it("预览不入账，提交结果未知时保留同一单号和内容重试", async () => {
  let attempts = 0;
  const writes = mount((data) => ++attempts === 1 ? new Response("", { status: 502 })
    : Response.json({ request_id: data.request_id, replayed: true, lines: 2, quantity: 5 }), "shop");
  fireEvent.click(await screen.findByText("批量入库"));
  fill("入库明细", example);
  fill("入库备注", " 测试收货 ");
  click("核对明细");
  expect(await screen.findByText(/2 行.*5 件.*待检 2 件/)).toBeTruthy();
  expect(writes).toHaveLength(0);
  click("确认入库");
  await screen.findByText(/入库结果待核对/);
  expect(screen.queryByText("返回修改")).toBeNull();
  click("关闭并核对");
  fireEvent.click(await screen.findByText("继续核对入库"));
  click("重试原请求");
  await screen.findByText(/已入库.*未重复/);
  expect(writes).toEqual([
    { request_id: expect.any(String), notes: "测试收货", lines },
    writes[0],
  ]);
}, 30_000);

it("导入 TSV 和下载模板，业务拒绝后保留输入供更正", async () => {
  const writes = mount(() => Response.json({ detail: "第 1 行请先核对两档期初" }, { status: 409 }), "shop");
  fireEvent.click(await screen.findByText("批量入库"));
  const template = screen.getByRole("link", { name: /下载模板/ });
  expect(template.getAttribute("download")).toMatch(/\.tsv$/);
  const file = new File([example], "stock.tsv");
  fireEvent.change(screen.getByLabelText("选择入库文件"), { target: { files: [file] } });
  await screen.findByDisplayValue(/001AB/);
  fill("入库备注", "合成入库单");
  click("核对明细");
  await screen.findByText("确认入库");
  click("确认入库");
  await screen.findByText(/第 1 行请先核对两档期初/);
  expect(sessionStorage.length).toBe(0);
  expect((screen.getByLabelText("入库明细") as HTMLTextAreaElement).value).toContain("001AB");
  expect(writes[0].lines).toEqual(lines);
}, 30_000);

const privateLines = "ABC-009\t好件\tB-12\t1\tSYNTHETIC-SN-009";
const note = "模拟到货单 TS-009";
const success = (data: WarehouseReceipt) => Response.json({ request_id: data.request_id, replayed: true, lines: 1, quantity: 1 });
async function review(button = "批量入库", retry = "") {
  fireEvent.click(await screen.findByText(button));
  fill("入库明细", privateLines);
  fill("入库备注", note);
  if (retry) fill("原单号", retry);
  click("核对明细");
}

it("刷新后按管理员恢复原单，校验备注和明细，完成后清除暂存", async () => {
  let atDispatch = "";
  const first = mount(() => {
    atDispatch = JSON.stringify(sessionStorage);
    return new Response("", { status: 504 });
  }, "shop");
  await review();
  fireEvent.click(await screen.findByText("确认入库"));
  await screen.findByText(/入库结果待核对/);
  const id = first[0].request_id;
  expect(atDispatch).toContain(id);
  expect(atDispatch).not.toMatch(/ABC-009|B-12|SYNTHETIC-SN-009|TS-009/);
  cleanup();
  actor = "admin-b";
  const second = mount(success, "shop");
  await review();
  fireEvent.click(await screen.findByText("确认入库"));
  await screen.findByText(/未重复计入/);
  expect(second[0].request_id).not.toBe(id);
  expect(JSON.stringify(sessionStorage)).toContain(id);
  cleanup();
  actor = "admin-a";
  const retried = mount(success, "shop");
  fireEvent.click(await screen.findByText("继续核对入库"));
  expect((screen.getByLabelText("入库明细") as HTMLTextAreaElement).value).toBe("");
  fill("入库明细", privateLines);
  fill("入库备注", "备注有误");
  click("核对明细");
  await screen.findByText(/明细或备注与原单不一致/);
  expect(retried).toEqual([]);
  fill("入库备注", note);
  click("核对明细");
  fireEvent.click(await screen.findByText("重试原请求"));
  await screen.findByText(/未重复计入/);
  expect(retried).toEqual(first);
  expect(sessionStorage.length).toBe(0);
}, 30_000);

it("浏览器没有暂存时支持填写原 UUID，拒绝错误格式", async () => {
  const writes = mount(success, "shop");
  const id = crypto.randomUUID();
  await review("批量入库", "错误号码");
  await screen.findByText(/原单号.*UUID/);
  expect(writes).toHaveLength(0);
  fill("原单号", " " + id.toUpperCase() + " ");
  click("核对明细");
  fireEvent.click(await screen.findByText("重试原请求"));
  await screen.findByText(/未重复计入/);
  expect(writes[0].request_id).toBe(id);
  expect(sessionStorage.length).toBe(0);
}, 30_000);
