// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ConfigProvider } from "antd";
import ImportPage from "../pages/ImportPage";
import StockPanel from "../components/StockPanel";
import PriceReference from "../components/PriceReference";
import { ApiError, adjustStock, confirmImport, exportInventory, getImport, getImportConfiguration, getPriceReference, getSkippedImportRows, listImports, previewImport, revertImport, type ImportBatch, type PageResult, type SkippedImportRow, type PriceReference as PriceResult, type Sku } from "../api";

vi.mock("../api", async (importOriginal) => ({ ...await importOriginal<typeof import("../api")>(), getImportConfiguration: vi.fn(), listImports: vi.fn(), getImport: vi.fn(), getSkippedImportRows: vi.fn(), previewImport: vi.fn(), confirmImport: vi.fn(), revertImport: vi.fn(), adjustStock: vi.fn(), exportInventory: vi.fn(), getStockLedger: vi.fn(), getPriceReference: vi.fn() }));
const batch: ImportBatch = { id: "batch", file_name: "实物.xlsx", rows: 5, total_rows: 5, skipped_count: 0, summary: [{ pn: "PN-1", grade: "bad", quantity: 5 }], status: "previewed", adapter_version: "fixture", file_sha256: "a".repeat(64), created_at: "2026-10-11T00:00:00Z", applied_at: null, reverted_at: null };
const sku: Sku = { id: "sku", pn_id: "pn", grade: "bad", title: "", description: "", qty_on_hand: 7, stock_revision: 3, desc_status: "pending", desc_confidence: null };
const configured = { configured: true, adapter_version: "project-recovery", message: "已支持项目回收台账，仅支持 .xlsx；维保订单号模板暂不支持。", max_file_bytes: 10 * 1024 ** 2, max_rows: 5000 };
function view(component: React.ReactNode) { return <ConfigProvider theme={{ token: { motion: false } }}>{component}</ConfigProvider>; }
beforeEach(() => {
  configure({ asyncUtilTimeout: 10_000 });
  const computedStyle = window.getComputedStyle.bind(window);
  vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computedStyle(element));
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn() })));
  vi.mocked(getImportConfiguration).mockResolvedValue({ configured: false, adapter_version: null, message: "等待业务方 Excel 样例确认列映射，当前不能入账", max_file_bytes: 10 * 1024 ** 2, max_rows: 5000 });
  vi.mocked(listImports).mockResolvedValue({ items: [batch], total: 1, page: 1, page_size: 20 });
  vi.mocked(getImport).mockResolvedValue(batch);
  vi.mocked(getSkippedImportRows).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 20 });
});
afterEach(() => { cleanup(); vi.resetAllMocks(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it("没有真实模板时停留在待样例状态，不能用隐藏文件控件绕过", async () => {
  render(view(<ImportPage />));
  await screen.findByText("等待 Excel 样例");
  expect((screen.getByRole("button", { name: "选择 Excel 并预览" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("选择库存 Excel 文件"), { target: { files: [new File(["fake"], "test.xlsx")] } });
  expect(previewImport).not.toHaveBeenCalled();
}, 60_000);
it("已配置时说明回收台账口径，xlsx 上传只生成预览", async () => {
  vi.mocked(getImportConfiguration).mockResolvedValue(configured);
  vi.mocked(previewImport).mockResolvedValue(batch);
  render(view(<ImportPage />));
  await screen.findByText("已支持项目回收台账（.xlsx），可先上传预览。");
  expect(screen.getByText(configured.message)).toBeTruthy();
  fireEvent.click(screen.getByText("导入规则与注意事项"));
  expect(screen.getByText(/每条实物明细计 1 件，按 PN 归集/)).toBeTruthy();
  expect(screen.getByText(/SN 空白不影响计数；「台账」工作表的汇总数量不参与计数/)).toBeTruthy();
  expect(screen.getByText(/缺少 PN 或好坏件的行自动跳过，正常行继续生成预览/)).toBeTruthy();
  expect((screen.getByRole("button", { name: "选择 Excel 并预览" }) as HTMLButtonElement).disabled).toBe(false);
  const input = screen.getByLabelText("选择库存 Excel 文件") as HTMLInputElement;
  expect(input.accept).toBe(".xlsx");
  const file = new File(["excel-binary"], "回收台账.XLSX");
  fireEvent.change(input, { target: { files: [file] } });
  await waitFor(() => expect(previewImport).toHaveBeenCalledExactlyOnceWith(file, expect.any(AbortSignal)));
  await screen.findByText("+5");
  expect(confirmImport).not.toHaveBeenCalled();
}, 60_000);
it.each(["回收台账.xls", "回收台账.XLS", "回收台账.xlsx.csv"])("上传前拒绝不支持的文件 %s", async (fileName) => {
  vi.mocked(getImportConfiguration).mockResolvedValue(configured);
  render(view(<ImportPage />));
  await screen.findByText(configured.message);
  fireEvent.change(screen.getByLabelText("选择库存 Excel 文件"), { target: { files: [new File(["excel-binary"], fileName)] } });
  await screen.findByText("仅支持 .xlsx 文件；.xls 文件请先另存为 .xlsx 后再上传。");
  expect(previewImport).not.toHaveBeenCalled();
  expect(confirmImport).not.toHaveBeenCalled();
}, 60_000);
it("xlsx 内容不合法时显示错误，不创建预览且允许重新上传", async () => {
  vi.mocked(getImportConfiguration).mockResolvedValue(configured);
  const detail = "备件明细第 12 行：提货日期格式无效，请使用 Excel 日期或年月日";
  vi.mocked(previewImport).mockRejectedValueOnce(new ApiError(422, detail)).mockResolvedValueOnce(batch);
  render(view(<ImportPage />));
  await screen.findByText(configured.message);
  const input = screen.getByLabelText("选择库存 Excel 文件") as HTMLInputElement;
  fireEvent.change(input, { target: { files: [new File(["invalid-excel"], "回收台账.xlsx")] } });
  await screen.findByText(detail);
  expect(getImport).not.toHaveBeenCalled();
  expect(confirmImport).not.toHaveBeenCalled();
  expect(input.value).toBe("");
  fireEvent.change(input, { target: { files: [new File(["corrected-excel"], "回收台账.xlsx")] } });
  await screen.findByText("+5");
  expect(previewImport).toHaveBeenCalledTimes(2);
  expect(screen.queryByText(detail)).toBeNull();
  expect(confirmImport).not.toHaveBeenCalled();
}, 60_000);
it("退出页面后取消台账上传，旧预览不会再读取批次", async () => {
  vi.mocked(getImportConfiguration).mockResolvedValue(configured);
  const pending = deferred<ImportBatch>(); vi.mocked(previewImport).mockReturnValue(pending.promise);
  const { unmount } = render(view(<ImportPage />));
  await screen.findByText(configured.message);
  fireEvent.change(screen.getByLabelText("选择库存 Excel 文件"), { target: { files: [new File(["excel-binary"], "回收台账.xlsx")] } });
  await waitFor(() => expect(previewImport).toHaveBeenCalledTimes(1));
  const signal = vi.mocked(previewImport).mock.calls[0][1];
  const reads = vi.mocked(listImports).mock.calls.length;
  unmount(); expect(signal?.aborted).toBe(true);
  await act(async () => pending.resolve(batch));
  expect(listImports).toHaveBeenCalledTimes(reads);
  expect(getImport).not.toHaveBeenCalled();
}, 60_000);
it("查看预览不直接增加数量，必须明确确认整批入库", async () => {
  vi.mocked(confirmImport).mockResolvedValue({ ...batch, status: "applied" });
  render(view(<ImportPage />));
  fireEvent.click(await screen.findByRole("button", { name: "查看批次" }));
  await screen.findByText("+5");
  expect(confirmImport).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "确认整批入库" }));
  await waitFor(() => expect(confirmImport).toHaveBeenCalledExactlyOnceWith("batch", expect.any(AbortSignal)));
}, 60_000);
it("缺失行预览显示总数及固定原因，不显示原始值且一次确认仅入库正常行", async () => {
  const partial = { ...batch, total_rows: 8, skipped_count: 3 };
  vi.mocked(getImport).mockResolvedValue(partial);
  vi.mocked(confirmImport).mockResolvedValue({ ...partial, status: "applied" });
  vi.mocked(getSkippedImportRows).mockResolvedValue({ items: [
    { row_number: 3, reason_code: "missing_pn", sn: "PRIVATE-SN-NEVER-RENDER", source_company: "PRIVATE-SOURCE-NEVER-RENDER" },
    { row_number: 8, reason_code: "missing_grade" },
    { row_number: 12, reason_code: "missing_pn_and_grade" },
  ] as SkippedImportRow[], total: 3, page: 1, page_size: 20 });
  render(view(<ImportPage />));
  expect(getSkippedImportRows).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByRole("button", { name: "查看批次" }));
  const dialog = await screen.findByRole("dialog");
  expect(await within(dialog).findByText("非空明细 8 行 · 可入库 5 件 · 跳过 3 行")).toBeTruthy();
  await within(dialog).findByText("第 12 行");
  expect(within(dialog).getByText("缺少 PN")).toBeTruthy();
  expect(within(dialog).getByText("缺少好坏件")).toBeTruthy();
  expect(within(dialog).getByText("缺少 PN 和好坏件")).toBeTruthy();
  expect(within(dialog).getByText("补录时只上传此前跳过且已补齐的明细，避免将原正常行重复入账。")).toBeTruthy();
  expect(document.body.textContent).not.toContain("PRIVATE-SN");
  expect(document.body.textContent).not.toContain("PRIVATE-SOURCE");
  expect(confirmImport).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole("button", { name: "确认整批入库" }));
  await waitFor(() => expect(confirmImport).toHaveBeenCalledExactlyOnceWith("batch", expect.any(AbortSignal)));
}, 60_000);
it("全部缺失时保留零行预览和跳过原因，不能确认入库", async () => {
  vi.mocked(getImport).mockResolvedValue({ ...batch, rows: 0, summary: [], total_rows: 2, skipped_count: 2 });
  vi.mocked(getSkippedImportRows).mockResolvedValue({ items: [{ row_number: 2, reason_code: "missing_pn" }, { row_number: 9, reason_code: "missing_pn_and_grade" }], total: 2, page: 1, page_size: 20 });
  render(view(<ImportPage />));
  fireEvent.click(await screen.findByRole("button", { name: "查看批次" }));
  await screen.findByText("没有可入库明细");
  await screen.findByText("第 9 行");
  expect(screen.getByText("非空明细 2 行 · 可入库 0 件 · 跳过 2 行")).toBeTruthy();
  const confirm = screen.getByRole("button", { name: "确认整批入库" }) as HTMLButtonElement;
  expect(confirm.disabled).toBe(true); fireEvent.click(confirm);
  expect(confirmImport).not.toHaveBeenCalled();
  expect(screen.queryByText("+5")).toBeNull();
}, 60_000);
it("历史批次兼容旧计数并按需加载撤销批次的跳过行", async () => {
  const { total_rows: _total, skipped_count: _skipped, ...legacy } = batch;
  const oldBatch = legacy as ImportBatch;
  const reverted = { ...batch, id: "reverted", file_name: "已撤销.xlsx", status: "reverted" as const, total_rows: 6, skipped_count: 1 };
  vi.mocked(listImports).mockResolvedValue({ items: [oldBatch, reverted], total: 2, page: 1, page_size: 20 });
  vi.mocked(getImport).mockImplementation(async (id) => id === "batch" ? oldBatch : reverted);
  vi.mocked(getSkippedImportRows).mockResolvedValue({ items: [{ row_number: 18, reason_code: "missing_grade" }], total: 1, page: 1, page_size: 20 });
  render(view(<ImportPage />));
  const buttons = await screen.findAllByRole("button", { name: "查看批次" });
  expect(screen.getByText("非空明细 5 行 · 可入库 5 件 · 跳过 0 行")).toBeTruthy();
  expect(getSkippedImportRows).not.toHaveBeenCalled();
  fireEvent.click(buttons[1]);
  await screen.findByText("第 18 行");
  expect(getSkippedImportRows).toHaveBeenCalledExactlyOnceWith("reverted", 1, expect.any(AbortSignal));
  expect(screen.getByText("本批已撤销。同内容文件仍保留防重记录，不能再次导入。")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "确认整批入库" })).toBeNull();
}, 60_000);
it("跳过明细翻页后切换批次回到第一页，取消旧请求并忽略迟到结果", async () => {
  const partial = { ...batch, total_rows: 26, skipped_count: 21 };
  const other = { ...partial, id: "other", file_name: "另一批.xlsx" };
  const pending = deferred<PageResult<SkippedImportRow>>();
  vi.mocked(listImports).mockResolvedValue({ items: [partial, other], total: 2, page: 1, page_size: 20 });
  vi.mocked(getImport).mockImplementation(async (id) => id === "batch" ? partial : other);
  vi.mocked(getSkippedImportRows).mockImplementation((id, page) => {
    if (id === "batch" && page === 2) return pending.promise;
    return Promise.resolve({ items: [{ row_number: id === "batch" ? 3 : 90, reason_code: "missing_pn" }], total: 21, page: page ?? 1, page_size: 20 });
  });
  render(view(<ImportPage />));
  fireEvent.click((await screen.findAllByRole("button", { name: "查看批次" }))[0]);
  await screen.findByText("第 3 行");
  const report = screen.getByRole("region", { name: "跳过明细" });
  fireEvent.click(within(report).getByTitle("2"));
  await waitFor(() => expect(getSkippedImportRows).toHaveBeenCalledWith("batch", 2, expect.any(AbortSignal)));
  const oldSignal = vi.mocked(getSkippedImportRows).mock.calls[1][2];
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Close" }));
  await waitFor(() => expect(oldSignal?.aborted).toBe(true));
  fireEvent.click((await screen.findAllByRole("button", { name: "查看批次" }))[1]);
  await screen.findByText("第 90 行");
  expect(getSkippedImportRows).toHaveBeenLastCalledWith("other", 1, expect.any(AbortSignal));
  await act(async () => pending.resolve({ items: [{ row_number: 999, reason_code: "missing_grade" }], total: 21, page: 2, page_size: 20 }));
  expect(screen.queryByText("第 999 行")).toBeNull();
  expect(screen.getByText("第 90 行")).toBeTruthy();
}, 60_000);
it("跳过明细读取失败可重试，离开页面后取消读取", async () => {
  const partial = { ...batch, total_rows: 6, skipped_count: 1 };
  const pending = deferred<PageResult<SkippedImportRow>>();
  vi.mocked(getImport).mockResolvedValue(partial);
  vi.mocked(getSkippedImportRows).mockRejectedValueOnce(new ApiError(503, "跳过明细暂不可用")).mockReturnValueOnce(pending.promise);
  const { unmount } = render(view(<ImportPage />));
  fireEvent.click(await screen.findByRole("button", { name: "查看批次" }));
  await screen.findByText("跳过明细暂不可用");
  fireEvent.click(screen.getByRole("button", { name: "重试跳过明细" }));
  await waitFor(() => expect(getSkippedImportRows).toHaveBeenCalledTimes(2));
  const signal = vi.mocked(getSkippedImportRows).mock.calls[1][2];
  unmount(); expect(signal?.aborted).toBe(true);
  await act(async () => pending.resolve({ items: [{ row_number: 91, reason_code: "missing_pn" }], total: 1, page: 1, page_size: 20 }));
  expect(screen.queryByText("第 91 行")).toBeNull();
}, 60_000);
it("撤销必须填写原因，库存冲突保持批次与错误可见", async () => {
  vi.mocked(getImport).mockResolvedValue({ ...batch, status: "applied" });
  vi.mocked(revertImport).mockRejectedValue(new ApiError(409, "库存不足，尚未修改任何库存"));
  render(view(<ImportPage />));
  fireEvent.click(await screen.findByRole("button", { name: "查看批次" }));
  fireEvent.click(await screen.findByRole("button", { name: "撤销整批入库" }));
  fireEvent.click(screen.getByRole("button", { name: "确认整批撤销" }));
  await screen.findByText("请填写撤销原因"); expect(revertImport).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("撤销原因"), { target: { value: "  导入批次有误  " } });
  fireEvent.click(screen.getByRole("button", { name: "确认整批撤销" }));
  await screen.findByText("库存不足，尚未修改任何库存");
  expect(revertImport).toHaveBeenCalledExactlyOnceWith("batch", "导入批次有误", expect.any(AbortSignal));
}, 60_000);
it("盘点发送读取时的版本，409禁止覆盖，必须刷新后重新确认", async () => {
  const onChanged = vi.fn(), onReload = vi.fn().mockResolvedValue(undefined);
  vi.mocked(adjustStock).mockRejectedValue(new ApiError(409, "库存版本已变化"));
  render(view(<StockPanel sku={sku} onChanged={onChanged} onReload={onReload} />));
  fireEvent.click(screen.getByRole("button", { name: "盘点改数" }));
  fireEvent.change(screen.getByLabelText("实际数量"), { target: { value: "9" } });
  fireEvent.change(screen.getByLabelText("调整原因"), { target: { value: "复核实物" } });
  fireEvent.click(screen.getByRole("button", { name: "确认盘点数量" }));
  await screen.findByText("库存版本已变化");
  expect(adjustStock).toHaveBeenCalledExactlyOnceWith("sku", { quantity: 9, expected_revision: 3, reason: "复核实物" }, expect.any(AbortSignal));
  expect(onChanged).not.toHaveBeenCalled();
  expect((screen.getByRole("button", { name: "确认盘点数量" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "刷新数量" }));
  await waitFor(() => expect(onReload).toHaveBeenCalledTimes(1));
}, 60_000);

function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>((done) => { resolve = done; }); return { promise, resolve }; }
it("确认处理中ESC不能切换批次，迟到结果不能串进另一弹窗", async () => {
  const pending = deferred<ImportBatch>(); vi.mocked(confirmImport).mockReturnValue(pending.promise);
  render(view(<ImportPage />));
  fireEvent.click(await screen.findByRole("button", { name: "查看批次" }));
  fireEvent.click(await screen.findByRole("button", { name: "确认整批入库" }));
  await waitFor(() => expect(confirmImport).toHaveBeenCalledTimes(1));
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape", code: "Escape", keyCode: 27 });
  expect(screen.getByRole("dialog")).toBeTruthy();
  expect((screen.getByRole("button", { name: "查看批次", hidden: true }) as HTMLButtonElement).disabled).toBe(true);
  await act(async () => pending.resolve({ ...batch, status: "applied" }));
}, 60_000);
it("退出页面后取消CSV读取，旧响应不会再触发下载", async () => {
  const pending = deferred<Blob>(); vi.mocked(exportInventory).mockReturnValue(pending.promise);
  const createObjectURL = vi.fn().mockReturnValue("blob:offline");
  const OriginalURL = URL;
  vi.stubGlobal("URL", class extends OriginalURL { static createObjectURL = createObjectURL; static revokeObjectURL = vi.fn(); });
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
  const { unmount } = render(view(<ImportPage />));
  fireEvent.click(screen.getByRole("button", { name: "导出库存数量" }));
  const signal = vi.mocked(exportInventory).mock.calls[0][1]; expect(signal?.aborted).toBe(false);
  unmount(); expect(signal?.aborted).toBe(true);
  await act(async () => pending.resolve(new Blob(["PN,数量\nA,5"])));
  expect(createObjectURL).not.toHaveBeenCalled(); expect(click).not.toHaveBeenCalled();
}, 60_000);

it("盘点期间资料刷新仍使用打开弹窗时的数量版本", async () => {
  const onChanged = vi.fn(), onReload = vi.fn().mockResolvedValue(undefined);
  vi.mocked(adjustStock).mockRejectedValue(new ApiError(409, "库存版本已变化"));
  const { rerender } = render(view(<StockPanel sku={sku} onChanged={onChanged} onReload={onReload} />));
  fireEvent.click(screen.getByRole("button", { name: "盘点改数" }));
  fireEvent.change(screen.getByLabelText("实际数量"), { target: { value: "9" } });
  fireEvent.change(screen.getByLabelText("调整原因"), { target: { value: "复核实物" } });
  rerender(view(<StockPanel sku={{ ...sku, stock_revision: 4, qty_on_hand: 10 }} onChanged={onChanged} onReload={onReload} />));
  fireEvent.click(screen.getByRole("button", { name: "确认盘点数量" }));
  await screen.findByText("库存版本已变化");
  expect(adjustStock).toHaveBeenCalledExactlyOnceWith("sku", { quantity: 9, expected_revision: 3, reason: "复核实物" }, expect.any(AbortSignal));
  expect(onChanged).not.toHaveBeenCalled();
}, 60_000);

it("登录退出卸载后取消盘点请求，迟到结果不再修改详情", async () => {
  const pending = deferred<Sku>(), onChanged = vi.fn();
  vi.mocked(adjustStock).mockReturnValue(pending.promise);
  const { unmount } = render(view(<StockPanel sku={sku} onChanged={onChanged} onReload={vi.fn()} />));
  fireEvent.click(screen.getByRole("button", { name: "盘点改数" }));
  fireEvent.change(screen.getByLabelText("调整原因"), { target: { value: "复核" } });
  fireEvent.click(screen.getByRole("button", { name: "确认盘点数量" }));
  await waitFor(() => expect(adjustStock).toHaveBeenCalledTimes(1));
  const signal = vi.mocked(adjustStock).mock.calls[0][2];
  unmount(); expect(signal?.aborted).toBe(true);
  await act(async () => pending.resolve({ ...sku, stock_revision: 4 }));
  expect(onChanged).not.toHaveBeenCalled();
}, 60_000);

it("登录退出卸载后取消入账请求，旧响应不再重新读取批次", async () => {
  const pending = deferred<ImportBatch>(); vi.mocked(confirmImport).mockReturnValue(pending.promise);
  const { unmount } = render(view(<ImportPage />));
  fireEvent.click(await screen.findByRole("button", { name: "查看批次" }));
  fireEvent.click(await screen.findByRole("button", { name: "确认整批入库" }));
  await waitFor(() => expect(confirmImport).toHaveBeenCalledTimes(1));
  const signal = vi.mocked(confirmImport).mock.calls[0][1];
  const reads = vi.mocked(listImports).mock.calls.length;
  unmount(); expect(signal?.aborted).toBe(true);
  await act(async () => pending.resolve({ ...batch, status: "applied" }));
  expect(listImports).toHaveBeenCalledTimes(reads);
}, 60_000);

function salesAverageResult(): PriceResult {
  return {
    pn: "DEMO-PN",
    purchase_restricted: false,
    reference_only: true,
    prices: [
      {
        kind: "sale", amount: "150.67", currency: "CNY", occurred_at: "2026-10-19T00:00:00+08:00", source: "itsp销售均价",
        tax_basis: "inc_tax", sample_count: 2, order_count: 2,
        window: { start: "2026-09-20", end: "2026-10-19" },
        latest_sale_date: "2026-10-19", oldest_sale_date: "2026-10-12", nominal_sample_count: 0,
      },
      {
        kind: "sale", amount: "133.33", currency: "CNY", occurred_at: "2026-10-19T00:00:00+08:00", source: "itsp销售均价",
        tax_basis: "ex_tax", sample_count: 2, order_count: 2,
        window: { start: "2026-09-20", end: "2026-10-19" },
        latest_sale_date: "2026-10-19", oldest_sale_date: "2026-10-12", nominal_sample_count: 0,
      },
    ],
    calculation: {
      method: "time_decay_qty_weighted", decay: "exponential_half_life", window_days: 30,
      half_life_days: "7", date_basis: "order_date", timezone: "Asia/Shanghai",
      window: { start: "2026-09-20", end: "2026-10-19" },
      order_statuses: ["已生效"], counts_revenue_only: true, positive_qty_only: true,
      include_zero_prices: false, exclude_confirmed_source_error: true,
      sales_unit_price_basis: "inc_tax", tax_policy: "order_rate_or_13pct",
      fallback_tax_rate: "0.13", currency: "CNY", sample_count: 2, order_count: 2,
      latest_sale_date: "2026-10-19", oldest_sale_date: "2026-10-12",
    },
  };
}

function purchaseAverageResult(): PriceResult {
  const result = salesAverageResult();
  result.prices.push(
    {
      kind: "purchase", amount: "113.00", currency: "CNY", occurred_at: "2026-10-18T00:00:00+08:00", source: "itsp采购均价",
      tax_basis: "inc_tax", sample_count: 3, order_count: 1,
      window: { start: "2026-09-20", end: "2026-10-19" },
      latest_sale_date: "2026-10-18", oldest_sale_date: "2026-10-10", nominal_sample_count: 0,
    },
    {
      kind: "purchase", amount: "100.00", currency: "CNY", occurred_at: "2026-10-18T00:00:00+08:00", source: "itsp采购均价",
      tax_basis: "ex_tax", sample_count: 3, order_count: 1,
      window: { start: "2026-09-20", end: "2026-10-19" },
      latest_sale_date: "2026-10-18", oldest_sale_date: "2026-10-10", nominal_sample_count: 1,
    },
  );
  return result;
}

it("采购均价展示双税基、独立采购样本和日期，不显示采购暂无数据", async () => {
  vi.mocked(getPriceReference).mockResolvedValue(purchaseAverageResult());
  render(view(<PriceReference pnId="pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText("采购均价（近 30 天，时间衰减）含税");
  expect(screen.getByText("采购均价（近 30 天，时间衰减）不含税")).toBeTruthy();
  expect(screen.getByText("113.00 CNY")).toBeTruthy();
  expect(screen.getByText("100.00 CNY")).toBeTruthy();
  expect(screen.getAllByText("样本 3 行 / 1 单")).toHaveLength(2);
  expect(screen.getAllByText("最近采购日 2026-10-18")).toHaveLength(2);
  expect(screen.getAllByText("最旧采购日 2026-10-10")).toHaveLength(2);
  expect(screen.getByText("其中 1 行按名义 13% 推算未税，不代表实际票面税率")).toBeTruthy();
  expect(screen.getAllByText("样本 2 行 / 2 单")).toHaveLength(2);
  expect(screen.queryByText(/采购价：.*暂无数据/)).toBeNull();
  expect(screen.queryByText("最近销售日 2026-10-18")).toBeNull();
}, 60_000);

it.each([true, false])("采购窗口与名义样本独立于销售 calculation（带销售口径：%s）", async (withCalculation) => {
  const result = purchaseAverageResult();
  for (const row of result.prices) {
    if (row.kind === "purchase") row.window = { start: "2026-10-06", end: "2026-10-19" };
  }
  if (!withCalculation) delete result.calculation;
  vi.mocked(getPriceReference).mockResolvedValue(result);
  render(view(<PriceReference pnId="pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText("采购均价（近 14 天，时间衰减）含税");
  expect(screen.getByText("采购均价（近 14 天，时间衰减）不含税")).toBeTruthy();
  expect(screen.getAllByText("样本 3 行 / 1 单")).toHaveLength(2);
  expect(screen.getByText("其中 1 行按名义 13% 推算未税，不代表实际票面税率")).toBeTruthy();
  expect(screen.queryByText(/采购均价（近 30 天/)).toBeNull();
  expect(screen.queryByText(/采购价：.*暂无数据/)).toBeNull();
}, 60_000);

it.each([
  { restricted: false, withCalculation: true },
  { restricted: false, withCalculation: false },
  { restricted: true, withCalculation: true },
  { restricted: true, withCalculation: false },
])("无采购条目时不推断采购样本窗口（采购受限：$restricted，带销售口径：$withCalculation）", async ({ restricted, withCalculation }) => {
  const result = salesAverageResult();
  result.purchase_restricted = restricted;
  if (!withCalculation) delete result.calculation;
  vi.mocked(getPriceReference).mockResolvedValue(result);
  render(view(<PriceReference pnId="pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText("销售均价（含税）");
  const emptyMessage = "采购价：暂无数据";
  const purchaseMessage = screen.getByText(/^采购价：/);
  expect(purchaseMessage.textContent).toBe(restricted ? "采购价：无权查看" : emptyMessage);
  expect(purchaseMessage.textContent).not.toMatch(/近|天|样本/);
  expect(screen.queryByText(/无合格采购样本/)).toBeNull();
  expect(screen.queryByText(restricted ? emptyMessage : "采购价：无权查看")).toBeNull();
}, 60_000);

it("销售均价展示双税基、样本、窗口、时间衰减口径与最近最旧销售日", async () => {
  vi.mocked(getPriceReference).mockResolvedValue(salesAverageResult());
  render(view(<PriceReference pnId="pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText("销售均价（含税）");
  expect(screen.getByText("销售均价（不含税）")).toBeTruthy();
  expect(screen.getByText("150.67 CNY")).toBeTruthy();
  expect(screen.getByText("133.33 CNY")).toBeTruthy();
  expect(screen.getAllByText("样本 2 行 / 2 单")).toHaveLength(2);
  expect(screen.getAllByText("窗口 2026-09-20 至 2026-10-19").length).toBeGreaterThan(0);
  expect(screen.getAllByText("最近销售日 2026-10-19")).toHaveLength(2);
  expect(screen.getAllByText("最旧销售日 2026-10-12")).toHaveLength(2);
  expect(screen.getByText(/销售均价口径：近 30 天 · 半衰期 7 天 · 时间衰减数量加权/)).toBeTruthy();
  expect(screen.getByText(/仅计营收 · 仅正数量 · 排除零价 · 排除已确认源错误/)).toBeTruthy();
  expect(screen.queryByText(/推算未税/)).toBeNull();
}, 60_000);

it.each([
  { kind: "purchase", includedLabel: "采购均价（近 30 天，时间衰减）含税", excludedLabel: "采购均价（近 30 天，时间衰减）不含税", rate: "13%" },
  { kind: "sale", includedLabel: "销售均价（含税）", excludedLabel: "销售均价（不含税）", rate: "9%" },
])("名义样本按行税基标明推算方向（$kind）", async ({ kind, includedLabel, excludedLabel, rate }) => {
  const result = purchaseAverageResult();
  result.calculation!.fallback_tax_rate = "0.09";
  for (const row of result.prices) {
    if (row.kind === kind) row.nominal_sample_count = 1;
  }
  vi.mocked(getPriceReference).mockResolvedValue(result);
  render(view(<PriceReference pnId="pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  const included = within(await screen.findByRole("row", { name: new RegExp(`^${includedLabel} `) }));
  const excluded = within(screen.getByRole("row", { name: new RegExp(`^${excludedLabel} `) }));
  expect(included.getByText(`其中 1 行按名义 ${rate} 推算含税，不代表实际票面税率`)).toBeTruthy();
  expect(included.queryByText(/推算未税/)).toBeNull();
  expect(excluded.getByText(`其中 1 行按名义 ${rate} 推算未税，不代表实际票面税率`)).toBeTruthy();
  expect(excluded.queryByText(/推算含税/)).toBeNull();
}, 60_000);

it("未税名义样本明确标注按 13% 推算", async () => {
  const result = salesAverageResult();
  result.prices[1].nominal_sample_count = 1;
  vi.mocked(getPriceReference).mockResolvedValue(result);
  render(view(<PriceReference pnId="pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText("其中 1 行按名义 13% 推算未税，不代表实际票面税率");
}, 60_000);

it("合法空销售样本保留口径并显示暂无数据，不伪造价格", async () => {
  const result = salesAverageResult();
  result.prices = [];
  result.calculation!.sample_count = 0;
  result.calculation!.order_count = 0;
  result.calculation!.latest_sale_date = null;
  result.calculation!.oldest_sale_date = null;
  vi.mocked(getPriceReference).mockResolvedValue(result);
  render(view(<PriceReference pnId="pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText("售价：暂无数据");
  expect(screen.getByText(/^采购价：/).textContent).toBe("采购价：暂无数据");
  expect(screen.queryByText(/采购价：.*(?:近|天|样本)/)).toBeNull();
  expect(screen.getByText(/销售均价口径：近 30 天 · 半衰期 7 天/)).toBeTruthy();
  expect(screen.queryByRole("table")).toBeNull();
  expect(screen.queryByText("暂无历史价格")).toBeNull();
  expect(screen.queryByText("0.00 CNY")).toBeNull();
}, 60_000);

it("旧格式缺少销售均价字段时不推断税基、样本或口径", async () => {
  vi.mocked(getPriceReference).mockResolvedValue({
    pn: "PN-1", purchase_restricted: false, reference_only: true,
    prices: [{ kind: "sale", amount: "88.00", currency: "CNY", occurred_at: "2026-10-11T03:04:05Z", source: "旧历史记录", nominal_sample_count: 1 }],
  });
  render(view(<PriceReference pnId="pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText("88.00 CNY");
  expect(screen.getByText("销售")).toBeTruthy();
  expect(screen.getByText("旧历史记录")).toBeTruthy();
  expect(screen.queryByText(/销售均价口径/)).toBeNull();
  expect(screen.queryByText("销售均价（含税）")).toBeNull();
  expect(screen.queryByText(/样本 .* 行 \/ .* 单/)).toBeNull();
  expect(screen.queryByText(/最近销售日/)).toBeNull();
  expect(screen.queryByText(/推算未税/)).toBeNull();
}, 60_000);

it("逐笔行即使带销售口径和名义样本数，缺少税基仍不显示推算提示", async () => {
  const result = purchaseAverageResult();
  for (const row of result.prices) {
    delete row.tax_basis;
    row.nominal_sample_count = 1;
  }
  vi.mocked(getPriceReference).mockResolvedValue(result);
  render(view(<PriceReference pnId="pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText(/销售均价口径：近 30 天/);
  expect(screen.getAllByText("采购")).toHaveLength(2);
  expect(screen.getAllByText("销售")).toHaveLength(2);
  expect(screen.queryByText(/其中 .* 行按/)).toBeNull();
}, 60_000);

it("刷新时先清除旧销售均价口径与样本，避免与新响应混淆", async () => {
  const pending = deferred<PriceResult>();
  vi.mocked(getPriceReference).mockResolvedValueOnce(salesAverageResult()).mockReturnValueOnce(pending.promise);
  render(view(<PriceReference pnId="pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText(/销售均价口径：近 30 天/);
  const refresh = screen.getByRole("button", { name: /刷\s*新/ });
  await waitFor(() => expect(refresh.classList.contains("ant-btn-loading")).toBe(false));
  fireEvent.click(refresh);
  await waitFor(() => expect(screen.queryByText(/销售均价口径/)).toBeNull());
  expect(screen.queryByText("销售均价（含税）")).toBeNull();
  expect(screen.queryByText("样本 2 行 / 2 单")).toBeNull();
  await act(async () => pending.resolve({ pn: "PN-1", purchase_restricted: false, reference_only: true, prices: [] }));
  await screen.findByText("售价：暂无数据");
  expect(screen.queryByText(/销售均价口径/)).toBeNull();
}, 60_000);

it("参考价按需只读加载，不可用时保留说明，退出后丢弃旧结果", async () => {
  vi.mocked(getPriceReference).mockRejectedValueOnce(new ApiError(503, "参考价数据源未配置"));
  const pending = deferred<PriceResult>(); vi.mocked(getPriceReference).mockReturnValueOnce(pending.promise);
  const { unmount } = render(view(<PriceReference pnId="pn" />));
  expect(getPriceReference).not.toHaveBeenCalled();
  expect(screen.getByText("历史采购价和售价仅供参考，不是本商品的定价。")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText("参考价数据源未配置");
  const refresh = screen.getByRole("button", { name: /刷\s*新/ });
  await waitFor(() => expect(refresh.classList.contains("ant-btn-loading")).toBe(false));
  fireEvent.click(refresh);
  await waitFor(() => expect(getPriceReference).toHaveBeenCalledTimes(2));
  const signal = vi.mocked(getPriceReference).mock.calls[1][1];
  unmount(); expect(signal?.aborted).toBe(true);
  await act(async () => pending.resolve({ pn: "PN-1", prices: [{ kind: "purchase", amount: "100.00", currency: "CNY", occurred_at: "2026-10-11T00:00:00Z", source: "历史记录" }], reference_only: true, purchase_restricted: false }));
  expect(screen.queryByText("100.00 CNY")).toBeNull();
}, 60_000);

it("参考价 409 显示多型号提示及处理方式，隐藏刷新，切换 PN 后恢复查询", async () => {
  const message = "该 PN 在主数据库中对应多个型号，无法给出参考价";
  vi.mocked(getPriceReference)
    .mockRejectedValueOnce(new ApiError(409, message))
    .mockResolvedValueOnce(purchaseAverageResult());
  const { rerender } = render(view(<PriceReference pnId="ambiguous-pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText(message);
  expect(screen.queryByRole("button", { name: /刷\s*新/ })).toBeNull();
  expect(screen.getByText("请在主数据库处理别名或合并后再查询。")).toBeTruthy();
  expect(screen.queryByText(/暂无数据/)).toBeNull();
  rerender(view(<PriceReference pnId="resolved-pn" />));
  await screen.findByText("采购均价（近 30 天，时间衰减）含税");
  expect(screen.queryByText(message)).toBeNull();
  expect(screen.queryByText("请在主数据库处理别名或合并后再查询。")).toBeNull();
  expect(screen.getByRole("button", { name: /刷\s*新/ })).toBeTruthy();
  expect(getPriceReference).toHaveBeenLastCalledWith("resolved-pn", expect.any(AbortSignal));
}, 60_000);

it("采购价受限时明确显示无权查看，并保留历史售价", async () => {
  vi.mocked(getPriceReference).mockResolvedValue({
    pn: "PN-1", purchase_restricted: true, reference_only: true,
    prices: [{ kind: "sale", amount: "250.00", currency: "CNY", occurred_at: "2026-10-11T00:00:00Z", source: "历史销售记录" }],
  });
  render(view(<PriceReference pnId="pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText("采购价：无权查看");
  expect(screen.getByText("250.00 CNY")).toBeTruthy();
  expect(screen.getByText("历史销售记录")).toBeTruthy();
  expect(screen.queryByText("采购价：暂无数据")).toBeNull();
  expect(screen.queryByText("售价：暂无数据")).toBeNull();
}, 60_000);

it.each([true, false])("参考价记录为空时区分采购权限与售价无数据（采购受限：%s）", async (purchaseRestricted) => {
  vi.mocked(getPriceReference).mockResolvedValue({ pn: "PN-1", purchase_restricted: purchaseRestricted, reference_only: true, prices: [] });
  render(view(<PriceReference pnId="pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText(purchaseRestricted ? "采购价：无权查看" : "采购价：暂无数据");
  expect(screen.getByText("售价：暂无数据")).toBeTruthy();
  expect(screen.queryByText(purchaseRestricted ? "采购价：暂无数据" : "采购价：无权查看")).toBeNull();
  expect(screen.queryByRole("table")).toBeNull();
  expect(screen.queryByText("暂无历史价格")).toBeNull();
}, 60_000);

it.each([
  { kind: "sale" as const, missing: "采购价：暂无数据", present: "售价：暂无数据" },
  { kind: "purchase" as const, missing: "售价：暂无数据", present: "采购价：暂无数据" },
])("有权查询但只有 $kind 记录时分别显示另一类价格暂无数据", async ({ kind, missing, present }) => {
  vi.mocked(getPriceReference).mockResolvedValue({
    pn: "PN-1", purchase_restricted: false, reference_only: true,
    prices: [{ kind, amount: "123.00", currency: "CNY", occurred_at: "2026-10-11T00:00:00Z", source: "历史价格记录" }],
  });
  render(view(<PriceReference pnId="pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText(missing);
  expect(screen.getByText("123.00 CNY")).toBeTruthy();
  expect(screen.getByText("历史价格记录")).toBeTruthy();
  expect(screen.getByText(kind === "purchase" ? "采购" : "销售")).toBeTruthy();
  expect(screen.queryByText(/均价（/)).toBeNull();
  expect(screen.queryByText(/样本 .* 行 \/ .* 单/)).toBeNull();
  expect(screen.queryByText(present)).toBeNull();
  expect(screen.queryByText("采购价：无权查看")).toBeNull();
}, 60_000);

it("刷新为采购价受限后清除旧采购记录并保留新售价", async () => {
  const pending = deferred<PriceResult>();
  vi.mocked(getPriceReference).mockResolvedValueOnce({
    pn: "PN-1", purchase_restricted: false, reference_only: true,
    prices: [
      { kind: "purchase", amount: "100.00", currency: "CNY", occurred_at: "2026-10-11T00:00:00Z", source: "管理员可见采购记录" },
      { kind: "sale", amount: "250.00", currency: "CNY", occurred_at: "2026-10-12T00:00:00Z", source: "旧销售记录" },
    ],
  }).mockReturnValueOnce(pending.promise);
  render(view(<PriceReference pnId="pn" />));
  fireEvent.click(screen.getByRole("button", { name: "查看参考价" }));
  await screen.findByText("100.00 CNY");
  expect(screen.getByText("250.00 CNY")).toBeTruthy();
  expect(screen.queryByText("采购价：无权查看")).toBeNull();
  expect(screen.queryByText("采购价：暂无数据")).toBeNull();
  expect(screen.queryByText("售价：暂无数据")).toBeNull();
  const refresh = screen.getByRole("button", { name: /刷\s*新/ });
  await waitFor(() => expect(refresh.classList.contains("ant-btn-loading")).toBe(false));
  fireEvent.click(refresh);
  await waitFor(() => expect(screen.queryByText("100.00 CNY")).toBeNull());
  expect(screen.queryByText("管理员可见采购记录")).toBeNull();
  await act(async () => pending.resolve({
    pn: "PN-1", purchase_restricted: true, reference_only: true,
    prices: [{ kind: "sale", amount: "300.00", currency: "CNY", occurred_at: "2026-10-13T00:00:00Z", source: "刷新后的销售记录" }],
  }));
  await screen.findByText("采购价：无权查看");
  expect(screen.getByText("300.00 CNY")).toBeTruthy();
  expect(screen.getByText("刷新后的销售记录")).toBeTruthy();
  expect(screen.queryByText("100.00 CNY")).toBeNull();
  expect(screen.queryByText("管理员可见采购记录")).toBeNull();
  expect(screen.queryByText("旧销售记录")).toBeNull();
  expect(screen.queryByText("采购价：暂无数据")).toBeNull();
}, 60_000);
