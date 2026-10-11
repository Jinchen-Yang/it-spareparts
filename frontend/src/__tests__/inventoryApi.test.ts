import { afterEach, expect, it, vi } from "vitest";
import { ApiError, onUnauthorized, setCsrfToken } from "../api/client";
import { exportInventory, getSkippedImportRows, previewImport } from "../api/inventory";

afterEach(() => { vi.unstubAllGlobals(); setCsrfToken(null); onUnauthorized(null); });
it("Excel 传原始文件字节与CSRF，不编码为JSON", async () => {
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ id: "batch" })));
  vi.stubGlobal("fetch", fetch); setCsrfToken("token");
  const file = new File(["excel-binary"], "实物.xlsx"); await previewImport(file);
  expect(fetch.mock.calls[0][0]).toBe(`/api/imports/preview?filename=${encodeURIComponent(file.name)}`);
  const options = fetch.mock.calls[0][1]; expect(options.body).toBe(file);
  expect(options.headers.get("Content-Type")).toBe("application/octet-stream");
  expect(options.headers.get("X-CSRF-Token")).toBe("token");
});
it("CSV导出按文件响应处理，401仍触发全局清登录", async () => {
  const expire = vi.fn(); onUnauthorized(expire);
  vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(new Response("PN,数量\nA,5", { headers: { "Content-Type": "text/csv" } })).mockResolvedValueOnce(new Response(JSON.stringify({ detail: "登录已失效" }), { status: 401 })));
  const file = await exportInventory("stock"); expect(await file.text()).toBe("PN,数量\nA,5");
  await expect(exportInventory("stock")).rejects.toBeInstanceOf(ApiError); expect(expire).toHaveBeenCalledTimes(1);
});
it("重复文件的结构化冲突能显示明确原因", async () => {
  setCsrfToken("token"); vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: { message: "相同内容的文件已导入", batch_id: "batch" } }), { status: 409 })));
  await expect(previewImport(new File(["x"], "x.xlsx"))).rejects.toMatchObject({ status: 409, message: "相同内容的文件已导入", detail: { message: "相同内容的文件已导入", batch_id: "batch" } });
});

it("跳过明细使用独立分页请求，编码批次标识且401沿用登录处理", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({ items: [{ row_number: 22, reason_code: "missing_pn" }], total: 21, page: 2, page_size: 20 }))).mockResolvedValueOnce(new Response(JSON.stringify({ detail: "登录已失效" }), { status: 401 }));
  vi.stubGlobal("fetch", fetch);
  const controller = new AbortController();
  const result = await getSkippedImportRows("批次/id", 2, controller.signal);
  expect(fetch.mock.calls[0][0]).toBe(`/api/imports/${encodeURIComponent("批次/id")}/skipped-rows?page=2&page_size=20`);
  expect(result.items).toEqual([{ row_number: 22, reason_code: "missing_pn" }]);
  expect(fetch.mock.calls[0][1].signal).toBeInstanceOf(AbortSignal);
  const expired = vi.fn(); onUnauthorized(expired);
  await expect(getSkippedImportRows("batch")).rejects.toBeInstanceOf(ApiError);
  expect(expired).toHaveBeenCalledTimes(1);
});
