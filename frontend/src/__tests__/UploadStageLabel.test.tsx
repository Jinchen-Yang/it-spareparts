// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import FloatingUploadPanel from "../components/FloatingUploadPanel";
import { PnUploadStrip } from "../components/PnDropUpload";
import { PnUploadQueue, type PnUploadItem } from "../uploads/PnUploadQueue";

afterEach(cleanup);
const variants: [Partial<PnUploadItem>, string][] = [
  [{ stage: "queued" }, "等待上传"],
  [{ stage: "queued", uploaded: true }, "等待确认"],
  [{ stage: "preparing" }, "处理照片中"],
  [{ stage: "signing" }, "准备上传"],
  [{ stage: "uploading", progress: 42 }, "上传中 42%"],
  [{ stage: "registering" }, "已上传，正在确认归档"],
  [{ stage: "receiving" }, "服务器接收中，尚未确认保存"],
  [{ stage: "waiting_cloud" }, "等待云服务恢复"],
  [{ stage: "paused" }, "已暂停"],
  [{ stage: "done" }, "已加入图集"],
  [{ stage: "done", restored: true }, "已恢复到图集"],
  [{ stage: "duplicate" }, "已有同图，已合并"],
  [{ stage: "failed" }, "上传失败"],
  [{ stage: "failed", uploaded: true }, "已上传，归档待重试"],
  [{ stage: "cancelled" }, "已取消"],
  [{ stage: "registering", intake: { groupId: "g", recognize: false } }, "文件已传完，提交收件箱"],
  [{ stage: "done", intake: { groupId: "g", recognize: false } }, "共享已保存，等待归类"],
  ...(["assigned", "assigning"] as const).map((status): [Partial<PnUploadItem>, string] => [
    { stage: "done", intake: { groupId: "g", recognize: false }, inbox: { status } as PnUploadItem["inbox"] },
    status === "assigned" ? "已归入 PN 图集" : "共享已保存，后台归档中",
  ]),
];

it.each(variants)("卡片与全局面板对同一状态显示同一准确文案：%j", (variant, label) => {
  const queue = new PnUploadQueue(vi.fn(), vi.fn());
  const item: PnUploadItem = { id: 1, pn: null, name: "合成.jpg", stage: "queued", progress: 0, uploaded: false, retryable: false, ...variant };
  render(<><FloatingUploadPanel queue={queue} items={[item]} storageNotice={null} restoring={false} /><PnUploadStrip items={[item]} actions={{ retry: vi.fn(), cancel: vi.fn(), remove: vi.fn(), previewLoaded: vi.fn() }} /></>);
  fireEvent.click(screen.getByRole("button", { name: /待完成|上传已完成/ }));
  expect(screen.getAllByRole("status").filter((node) => node.textContent === label)).toHaveLength(2);
  queue.dispose();
});
