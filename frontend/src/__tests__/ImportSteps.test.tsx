// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ConfigProvider } from "antd";
import ImportPage from "../pages/ImportPage";
import { setCsrfToken } from "../api";

const json = (body: unknown) => new Response(JSON.stringify(body));
beforeEach(() => {
  setCsrfToken("synthetic");
  vi.stubGlobal("matchMedia", vi.fn(() => ({ matches: false, addListener: vi.fn(), removeListener: vi.fn() })));
  const computed = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computed(element));
});
afterEach(() => { cleanup(); setCsrfToken(null); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it("导入规则默认收起且保留全部说明；预览和确认成功分别推进步骤", async () => {
  let status = "previewed", confirmed = 0;
  const batch = () => ({ id: "batch", file_name: "合成.xlsx", rows: 1, total_rows: 1, skipped_count: 0, summary: [{ pn: "SYNTH", grade: "good", quantity: 1 }], status, created_at: "2026-10-20T00:00:00Z" });
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path.endsWith("/config")) return json({ configured: true, message: "合成模板可用", max_file_bytes: 1024 });
    if (path.includes("/confirm")) { status = "applied"; confirmed += 1; return json(batch()); }
    if (path.includes("/preview") || path.endsWith("/batch")) return json(batch());
    return json({ items: [], total: 0 });
  }));
  render(<ConfigProvider theme={{ token: { motion: false } }}><ImportPage /></ConfigProvider>);
  await screen.findByText("合成模板可用");
  expect(screen.getByLabelText("库存导入流程：选择文件")).toBeTruthy();
  expect(screen.queryByText(/每条实物明细计 1 件/)).toBeNull();
  fireEvent.click(screen.getByText("导入规则与注意事项"));
  expect(screen.getByText(/SN 空白不影响计数；「台账」工作表的汇总数量不参与计数/)).toBeTruthy();
  expect(screen.getByText(/可读取工作簿的原始资料和错误仍保留在管理员档案中/)).toBeTruthy();
  expect(screen.getByText(/相同文件不能重复导入；已入库的批次可填写原因整批撤销/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("选择库存 Excel 文件"), { target: { files: [new File(["synthetic"], "合成.xlsx")] } });
  await screen.findByLabelText("库存导入流程：核对预览");
  expect(confirmed).toBe(0);
  fireEvent.click((await screen.findByText("确认整批入库", { selector: "button *" })).closest("button")!);
  await waitFor(() => expect(confirmed).toBe(1));
  await screen.findByLabelText("库存导入流程：确认入库（已完成）");
}, 15_000);
