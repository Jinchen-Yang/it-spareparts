import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanupAntd, fireEvent, render, screen, waitFor, within } from "../../../test/antdRender";
import * as audience from "../../../api/audience";
import * as search from "../../../api/search";
import { presales, type Offer } from "../../../api/presales";
import { presalesPool } from "../../../api/presalesPool";
import NewInquiryPanel from "../NewInquiryPanel";
import { DirectQuote } from "../DirectQuote";

function part(id: number, pn: string): search.PartSuggestion {
  return { part_id: id, pn_std: pn, description: `描述 ${pn}`, match_type: "exact_pn", match_reason: "精确", matched_terms: [] };
}
function offer(price: string): Offer {
  return { id: 1, status: "published", unit_price: price, valid_from: "2025-02-01T00:00:00Z", is_tax_inclusive: true } as Offer;
}
beforeEach(() => {
  localStorage.clear();
  vi.spyOn(audience, "listAudiencePeople").mockResolvedValue([]);
  vi.spyOn(presales, "customers").mockResolvedValue([]);
  vi.spyOn(presales, "library").mockResolvedValue({});
});
afterEach(async () => { await cleanupAntd(); vi.restoreAllMocks(); });

describe("共用 PN 联想的售前入口", () => {
  it("多行粘贴后每行自动绑定精确 PN，空命中保留原文，并且报价跟随所在行", async () => {
    const lookup = vi.spyOn(search, "suggestParts").mockImplementation(async (q) =>
      q === "free" ? [] : [part(q === "first" ? 10 : 20, q.toUpperCase())]);
    vi.mocked(presales.library).mockImplementation(async ([id]) => ({ [id]: [offer(String(id + 1))] }));
    const create = vi.spyOn(presalesPool, "create").mockResolvedValue({ inquiry_id: 1, inquiry_no: "R1", line_count: 3 });
    render(<NewInquiryPanel onCreated={vi.fn()} />);
    fireEvent.paste(screen.getByRole("combobox", { name: "第 1 行 PN" }), {
      clipboardData: { getData: () => "first\nsecond\tfree" },
    });
    const second = screen.getByRole("combobox", { name: "第 2 行 PN" }).closest("tr")!;
    expect(await within(second).findByText("描述 SECOND")).toBeVisible();
    expect(await within(second).findByText(/最新.*21/)).toBeVisible();
    expect(lookup).toHaveBeenCalledTimes(3);
    fireEvent.click(screen.getByRole("button", { name: "提交询价" }));
    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({ lines: [
      expect.objectContaining({ pn_raw: "FIRST", part_id: 10 }), expect.objectContaining({ pn_raw: "SECOND", part_id: 20 }),
      expect.objectContaining({ pn_raw: "free", part_id: null }),
    ] })));
  });

  it("删去中间行后按显示顺序标记所有控件，后续修改仍归属正确的行", async () => {
    vi.spyOn(search, "suggestParts").mockResolvedValue([]);
    const create = vi.spyOn(presalesPool, "create").mockResolvedValue({ inquiry_id: 1, inquiry_no: "R1", line_count: 2 });
    render(<NewInquiryPanel onCreated={vi.fn()} />);
    fireEvent.paste(screen.getByRole("combobox", { name: "第 1 行 PN" }), {
      clipboardData: { getData: () => "AAA\nBBB\nCCC" },
    });
    fireEvent.click(screen.getByRole("button", { name: "删除第 2 行" }));
    const secondPn = screen.getByRole("combobox", { name: "第 2 行 PN" });
    expect(secondPn).toHaveValue("CCC");
    const second = within(secondPn.closest("tr")!);
    expect(second.getByRole("spinbutton", { name: "第 2 行数量" })).toBeVisible();
    expect(second.getByRole("checkbox", { name: "第 2 行要求 PN 一致" })).toBeChecked();
    expect(second.getByRole("checkbox", { name: "第 2 行坏件返回" })).toBeChecked();
    expect(second.getByRole("button", { name: "删除第 2 行" })).toBeVisible();
    fireEvent.change(second.getByRole("textbox", { name: "第 2 行备注" }), { target: { value: "第三条" } });
    fireEvent.click(screen.getByRole("button", { name: "提交询价" }));
    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({ lines: [
      expect.objectContaining({ pn_raw: "AAA", notes: null }), expect.objectContaining({ pn_raw: "CCC", notes: "第三条" }),
    ] })));
  });

  it("精确匹配一旦完成即可按型号身份提交，即使报价库还未返回", async () => {
    vi.spyOn(search, "suggestParts").mockResolvedValue([part(7, "PN7")]);
    vi.mocked(presales.library).mockReturnValue(new Promise(() => {}));
    const create = vi.spyOn(presalesPool, "create").mockResolvedValue({ inquiry_id: 1, inquiry_no: "R1", line_count: 1 });
    render(<NewInquiryPanel onCreated={vi.fn()} />);
    const input = screen.getByRole("combobox", { name: "第 1 行 PN" });
    fireEvent.change(input, { target: { value: "pn7" } });
    await within(input.closest("tr")!).findByText("描述 PN7");
    fireEvent.click(screen.getByRole("button", { name: "提交询价" }));
    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({
      lines: [expect.objectContaining({ pn_raw: "PN7", part_id: 7 })],
    })));
  });

  it("忽略上一型号的迟到报价回包", async () => {
    let finish!: (prices: Record<number, Offer[]>) => void;
    vi.spyOn(search, "suggestParts").mockImplementation(async (q) => [part(q === "OLD" ? 1 : 2, q)]);
    vi.mocked(presales.library).mockReturnValueOnce(new Promise((done) => { finish = done; })).mockResolvedValue({ 2: [offer("222")] });
    render(<NewInquiryPanel onCreated={vi.fn()} />);
    const input = screen.getByRole("combobox", { name: "第 1 行 PN" });
    fireEvent.change(input, { target: { value: "OLD" } });
    await waitFor(() => expect(presales.library).toHaveBeenCalledWith([1], expect.any(AbortSignal)));
    fireEvent.change(input, { target: { value: "NEW" } });
    await screen.findByText(/最新.*222/);
    await act(async () => finish({ 1: [offer("111")] }));
    expect(input).toHaveValue("NEW");
    expect(screen.queryByText(/最新.*111/)).toBeNull();
    expect(within(input.closest("tr")!).getByText("描述 NEW")).toBeVisible();
  });

  it("表格里的中文输入法确认后才查询，失败后可以重试", async () => {
    const lookup = vi.spyOn(search, "suggestParts").mockRejectedValueOnce(new Error("offline")).mockResolvedValue([part(3, "硬盘A")]);
    render(<NewInquiryPanel onCreated={vi.fn()} />);
    const input = screen.getByRole("combobox", { name: "第 1 行 PN" });
    fireEvent.focus(input);
    fireEvent.compositionStart(input);
    fireEvent.change(input, { target: { value: "ying" } });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 320)); });
    expect(lookup).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: "硬盘" } });
    fireEvent.compositionEnd(input);
    const retry = await screen.findByRole("button", { name: "重试检索" });
    expect(lookup).toHaveBeenCalledExactlyOnceWith("硬盘", 8, expect.any(AbortSignal));
    fireEvent.click(retry);
    expect(await screen.findByText("硬盘A", { selector: "b" })).toBeVisible();
  });

  it("主动报价的键盘选择绑定型号，改写文字后需重新选择", async () => {
    vi.spyOn(search, "suggestParts").mockResolvedValue([part(10, "A-10")]);
    render(<DirectQuote onDone={vi.fn()} onClose={vi.fn()} />);
    const input = screen.getByRole("combobox", { name: "主动报价 PN" });
    fireEvent.change(screen.getByRole("spinbutton", { name: "主动报价单价" }), { target: { value: "10" } });
    fireEvent.change(input, { target: { value: "A-" } });
    await screen.findByRole("option");
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(input).toHaveValue("A-10");
    expect(screen.getByRole("button", { name: /保\s*存/ })).toBeEnabled();
    fireEvent.change(input, { target: { value: "A-11" } });
    expect(screen.getByRole("button", { name: /保\s*存/ })).toBeDisabled();
  });
});
