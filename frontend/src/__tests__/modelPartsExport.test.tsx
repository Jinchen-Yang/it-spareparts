import EmbeddedPage, { type PoolView } from "@spareparts/model-parts-workbench";
import { cleanup, fireEvent, render, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

afterEach(cleanup);

it("整机池组件允许导出空分类，保留原始快照供主库核对", async () => {
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value(this: HTMLDialogElement) { this.open = true; } },
    close: { configurable: true, value(this: HTMLDialogElement) { this.open = false; } },
  });
  const view: PoolView = {
    canMaintain: true, maintenanceUrl: null,
    catalog: {
      version: 3, revision: 8, pending: [],
      models: [{ id: "m", name: "样机", brand: "样机", aliases: [] }],
      parts: [{ id: "15", pn: "P-1600", name: "电源", aliases: [], category: "", majorCategory: "", specs: [] }],
      members: [{ modelId: "m", partId: "15", membershipVersion: "a".repeat(64), groupName: null, evidence: [] }],
    },
  };
  const exportWorkbook = vi.fn().mockRejectedValue(new Error("模拟回执"));
  const { container } = render(<EmbeddedPage host={{ read: async () => view, command: vi.fn(), candidates: vi.fn(), exportWorkbook }} />);
  const page = within(container.firstElementChild!.shadowRoot!.querySelector<HTMLElement>(".pool-content")!);
  fireEvent.click(await page.findByRole("button", { name: "导出 Excel" }));
  fireEvent.click(page.getByRole("button", { name: "下载 Excel" }));
  expect(await page.findByRole("alert")).toHaveTextContent("模拟回执");
  expect(exportWorkbook.mock.calls[0][0].memberKeys).toEqual([
    { modelId: "m", partId: "15", membershipVersion: "a".repeat(64), groupName: null, majorCategory: "", category: "" },
  ]);
});
