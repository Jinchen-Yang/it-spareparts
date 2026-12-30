import { cleanup, render } from "../../../test/antdRender";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, vi } from "vitest";
import MaintenanceHomePage from "../MaintenanceHomePage";

export const getBoardProjects = vi.fn();
export const searchBoardProjects = vi.fn();
export const downloadSparePartLines = vi.fn();
const validateSparePartLines = vi.fn();
export const applySparePartLines = vi.fn();

vi.mock("../../../api/maintenanceBossBoard", async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    "../../../api/maintenanceBossBoard",
  );
  return {
    ...actual,
    getBoardProjects: (...args: unknown[]) => getBoardProjects(...args),
    searchBoardProjects: (...args: unknown[]) => searchBoardProjects(...args),
  };
});

vi.mock("../../../api/maintenanceWorkbooks", async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    "../../../api/maintenanceWorkbooks",
  );
  return {
    ...actual,
    downloadSparePartLines: (...args: unknown[]) => downloadSparePartLines(...args),
    validateSparePartLines: (...args: unknown[]) => validateSparePartLines(...args),
    applySparePartLines: (...args: unknown[]) => applySparePartLines(...args),
    saveBlob: vi.fn(),
  };
});


const stat = <T,>(value: T) => ({ state: "ready" as const, value, as_of: null });

/** 取最后一次调用的首个入参（tsconfig 的 lib 早于 es2022，没有 Array.at）。 */
export function lastArg(mock: { mock: { calls: unknown[][] } }) {
  const calls = mock.mock.calls;
  return calls[calls.length - 1]?.[0];
}

export function row(id: string, name = id) {
  return {
    project_id: id, project_code: name, display_name: name,
    lifecycle: "ongoing", is_archived: false,
    contract_nos: [`XSDD-${id}`], project_manager: "李经理",
    salesperson: "王销售",
    contract_amount_inc_tax: stat("1000.00"),
    known_apply_cost_ex_tax: stat("500.00"),
    procured_qty: stat("1.000"),
    collection_preview_inc_tax: stat("100.00"),
    cost_ratio_pct: stat("50.0"),
    card_status: "normal" as const,
    has_activity_in_window: true, pre_delivery_order_count: 0,
    orders_ytd: stat(1), lines_ytd: stat(1),
    known_apply_cost_inc_tax: stat({
      actual_amount: "565.00", estimated_amount: "0", known_amount: "565.00",
      missing_lines: 0, coverage_pct: 100, quality: "actual_only" as const,
    }),
    shipped_qty: { state: "not_imported" as const, value: null, as_of: null },
    returned_good_qty: { state: "not_imported" as const, value: null, as_of: null },
    returned_bad_qty: { state: "not_imported" as const, value: null, as_of: null },
  };
}

export const page = (rows: unknown[]) => ({
  data: { rows, total: rows.length, page: 1, page_size: 20, sort: "name",
          window: { from: "2026-01-01", to: "2026-08-16" } },
});

beforeEach(() => {
  vi.clearAllMocks();
  getBoardProjects.mockReset();
  searchBoardProjects.mockReset();
  localStorage.clear();
  // IntersectionObserver 在 jsdom 里不存在：无限加载靠它，测试里给个惰性桩
  (globalThis as unknown as { IntersectionObserver: unknown }).IntersectionObserver =
    class {
      observe() {}
      disconnect() {}
    };
  getBoardProjects.mockResolvedValue(page([row("p1", "项目一"), row("p2", "项目二")]));
  searchBoardProjects.mockResolvedValue(page([row("p2", "项目二")]));
  validateSparePartLines.mockResolvedValue({ valid: true });
  applySparePartLines.mockResolvedValue({
    cost_refills: 1,
    site_return_flags: 0,
    expense_updates: 0,
    collection_creates: 0,
    collection_voids: 0,
  });
});

afterEach(cleanup);

export function renderPage() {
  return render(
    <MemoryRouter>
      <MaintenanceHomePage />
    </MemoryRouter>,
  );
}

export function observeScroll() {
  type Callback = (entries: Array<{ isIntersecting: boolean }>) => void;
  const observers = new Set<Callback>();
  (globalThis as unknown as { IntersectionObserver: unknown }).IntersectionObserver =
    class {
      constructor(private callback: Callback) {}
      observe() { observers.add(this.callback); }
      disconnect() { observers.delete(this.callback); }
    };
  // Typography 也使用 IntersectionObserver，向仍在观察的目标统一派发。
  return () => [...observers].forEach((callback) => callback([{ isIntersecting: true }]));
}
