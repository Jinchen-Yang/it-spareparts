// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import LegacyPhoneCapturePage from "../pages/LegacyPhoneCapturePage";
import { useBatchCapture } from "../capture/useBatchCapture";
import type { CaptureGroup } from "../capture/BatchCaptureQueue";
import type { Pn } from "../api";
vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: "restore-user" } }) }));
vi.mock("../capture/useBatchCapture", () => ({ useBatchCapture: vi.fn() }));
const pn = { id: "A", pn_display: "PN-A", has_image: false, images: [], specs: {} } as unknown as Pn;
const initial: CaptureGroup = { id: "old", order: 0, name: "旧贴码.jpg", phase: "review", previewUrl: null, candidates: [], selected: null, newPn: null, fixed: false, ticketReady: true, expired: false, error: null, notice: null, busy: false, lookingUp: false };
function restore(group: CaptureGroup) {
  const batch = { groups: [group], activeGroupId: group.id, activeGroup: group, nextConfirmId: group.id, ready: true, storageNotice: null, queue: null, selectGroup: vi.fn(), addPhotos: vi.fn(), lookup: vi.fn(), clearSelection: vi.fn(), chooseCandidate: vi.fn(), confirm: vi.fn(async () => {}), retry: vi.fn(), remove: vi.fn() };
  vi.mocked(useBatchCapture).mockReturnValue(batch); return batch;
}
beforeEach(() => vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() }))));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.resetAllMocks(); });
it("兼容页只恢复原组，已有绿候选去重最多五个，新蓝候选十个保留且不自动登记", () => {
  const known = Array.from({ length: 7 }, (_, i) => ({ raw_pn: "RAW", pn_norm: "RAW", confidence: .9, match_type: "similar" as const, pn: { ...pn, id: `${i}`, pn_display: `KNOWN-${i}` } }));
  const fresh = Array.from({ length: 10 }, (_, i) => ({ raw_pn: `NEW-${i}`, pn_norm: `NEW-${i}`, confidence: .7, match_type: "new" as const, pn: null }));
  const batch = restore({ ...initial, candidates: [known[0], ...known, ...fresh] });
  render(<MemoryRouter><LegacyPhoneCapturePage /></MemoryRouter>);
  const existing = screen.getByRole("list", { name: "可能对应的已有 PN" }), newList = screen.getByRole("list", { name: "可能的新 PN" });
  expect(within(existing).getAllByRole("button")).toHaveLength(5); expect(within(newList).getAllByRole("button")).toHaveLength(10);
  expect(existing.compareDocumentPosition(newList) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.click(within(existing).getByRole("button", { name: /KNOWN-1/ }));
  expect(batch.chooseCandidate).toHaveBeenCalledWith("old", known[1]); expect(batch.confirm).not.toHaveBeenCalled();
  expect(document.querySelector('input[type="file"]')).toBeNull(); expect(batch.addPhotos).not.toHaveBeenCalled();
});
it("旧记录选中PN只有明确确认才登记，确认传原group_id且先保持该组焦点", () => {
  const batch = restore({ ...initial, selected: pn });
  render(<MemoryRouter><LegacyPhoneCapturePage /></MemoryRouter>);
  expect(batch.confirm).not.toHaveBeenCalled(); fireEvent.click(screen.getByRole("button", { name: "确认是这个 PN，保存贴码照片" }));
  expect(batch.selectGroup).toHaveBeenCalledWith("old"); expect(batch.confirm).toHaveBeenCalledWith("old");
  expect(batch.selectGroup.mock.invocationCallOrder[0]).toBeLessThan(batch.confirm.mock.invocationCallOrder[0]);
});
it("旧记录仍允许编辑手动PN清旧选择，未知登记固定时不显示改挂输入", () => {
  let batch = restore({ ...initial, selected: pn });
  const view = render(<MemoryRouter><LegacyPhoneCapturePage /></MemoryRouter>);
  fireEvent.change(screen.getByLabelText("手动输入 PN"), { target: { value: "CHANGED" } }); expect(batch.clearSelection).toHaveBeenCalledWith("old");
  batch = restore({ ...initial, selected: pn, fixed: true }); view.rerender(<MemoryRouter><LegacyPhoneCapturePage /></MemoryRouter>);
  expect(screen.queryByLabelText("手动输入 PN")).toBeNull(); fireEvent.click(screen.getByRole("button", { name: "重试登记贴码照片" })); expect(batch.confirm).toHaveBeenCalledWith("old");
});
