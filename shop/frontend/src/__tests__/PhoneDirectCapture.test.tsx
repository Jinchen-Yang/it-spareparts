// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import LegacyPhoneCapturePage from "../pages/LegacyPhoneCapturePage";
import { useBatchCapture } from "../capture/useBatchCapture";
import type { CaptureGroup } from "../capture/BatchCaptureQueue";
import type { Pn } from "../api";
vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: "old-user" } }) }));
vi.mock("../capture/useBatchCapture", () => ({ useBatchCapture: vi.fn() }));
beforeEach(() => vi.stubGlobal("matchMedia", vi.fn((query: string) => ({ matches: false, media: query, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() }))));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.resetAllMocks(); });
it.each([false, true])("兼容入口不可新增本机照片，已完成=%s也必须跳新共享入口继续拍", (completed) => {
  const group: CaptureGroup = { id: "old", order: 0, name: "old.jpg", phase: "complete", previewUrl: null, candidates: [], selected: { id: "A", pn_display: "PN-A", specs: {} } as Pn, newPn: null, fixed: true, ticketReady: false, expired: false, error: null, notice: null, busy: false, lookingUp: false, itemCategory: null, categoryConfidence: null };
  const addPhotos = vi.fn();
  vi.mocked(useBatchCapture).mockReturnValue({ groups: completed ? [group] : [], activeGroupId: completed ? "old" : null, activeGroup: completed ? group : null, nextConfirmId: null, ready: true, storageNotice: null, queue: null, selectGroup: vi.fn(), addPhotos, lookup: vi.fn(), clearSelection: vi.fn(), chooseCandidate: vi.fn(), confirm: vi.fn(), retry: vi.fn(), remove: vi.fn() });
  render(<MemoryRouter><LegacyPhoneCapturePage /></MemoryRouter>);
  expect(screen.getByRole("link", { name: "前往共享拍照入口" }).getAttribute("href")).toBe("/m/capture");
  expect(document.querySelector('input[type="file"]')).toBeNull(); expect(screen.queryByRole("combobox")).toBeNull(); expect(addPhotos).not.toHaveBeenCalled();
  if (completed) expect(screen.getByRole("link", { name: "继续拍摄请使用共享入口" }).getAttribute("href")).toBe("/m/capture");
});
