// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import PhoneCapturePage from "../pages/LegacyPhoneCapturePage";
import { useBatchCapture } from "../capture/useBatchCapture";
import type { CaptureGroup } from "../capture/BatchCaptureQueue";
import type { Pn } from "../api";
vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: "restore-user" } }) }));
vi.mock("../capture/useBatchCapture", () => ({ useBatchCapture: vi.fn() }));
beforeEach(() => vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() }))));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.resetAllMocks(); });
it.each([false, true])("恢复已有图 PN 的本地快照不谎称无图，fixed=%s 时也仅提供原PN图集入口", (fixed) => {
  const selected = { id: "pn-a", pn_display: "PN-A", has_image: true, main_image: null, images: [], specs: {}, brand: null, category_major: null, category_minor: null } as unknown as Pn;
  const group: CaptureGroup = { id: "group-a", order: 0, name: "标签.jpg", phase: "review", previewUrl: null, candidates: [], selected, newPn: null, fixed, ticketReady: true, expired: false, error: null, notice: "已恢复本地任务，请核对后继续。", busy: false, lookingUp: false, itemCategory: null, categoryConfidence: null };
  vi.mocked(useBatchCapture).mockReturnValue({ groups: [group], activeGroupId: group.id, activeGroup: group, nextConfirmId: group.id, ready: true, storageNotice: null, queue: null, selectGroup: vi.fn(), addPhotos: vi.fn(), lookup: vi.fn(), clearSelection: vi.fn(), chooseCandidate: vi.fn(), confirm: vi.fn(), retry: vi.fn(), remove: vi.fn() });
  render(<MemoryRouter><PhoneCapturePage /></MemoryRouter>);
  expect(screen.getByText("已有图片，打开 PN 图集查看")).toBeTruthy();
  expect(screen.queryByText("暂无通用图")).toBeNull();
  const gallery = screen.getByRole("link", { name: "查看已有 PN 图集" });
  expect(gallery.getAttribute("href")).toBe("/pn/pn-a");
  expect(gallery.getAttribute("target")).toBe("_blank");
  if (fixed) expect(screen.queryByLabelText("手动输入 PN")).toBeNull();
  expect(vi.mocked(useBatchCapture).mock.results[0].value.confirm).not.toHaveBeenCalled();
});
