import { useEffect, useRef, useState, type DragEvent } from "react";
import { Button, Space } from "antd";
import { UploadOutlined } from "@ant-design/icons";
import type { MatchedPn } from "../api/uploads";
import { collectDroppedFiles, type SelectedFile } from "../uploads/collectFiles";
import { canCancelUpload, canPauseUpload, isUploading, type PnUploadItem } from "../uploads/PnUploadQueue";
import { IMAGE_SELECTION_LIMIT_MESSAGE, MAX_IMAGES_PER_SELECTION } from "../uploads/uploadLimits";

export interface UploadActions {
  retry: (id: number) => void;
  pause?: (id: number) => void;
  resume?: (id: number) => void;
  cancel: (id: number) => void;
  remove: (id: number) => void;
  previewLoaded: (id: number) => void;
}

function statusLabel(item: PnUploadItem) {
  switch (item.stage) {
    case "queued": return item.uploaded ? "等待确认" : "等待上传";
    case "preparing": return "处理照片中";
    case "paused": return "已暂停";
    case "waiting_cloud": return "等待云服务恢复";
    case "signing": return "准备上传";
    case "uploading": return `上传中 ${item.progress}%`;
    case "registering": return item.intake ? "文件已传完，提交收件箱" : "已上传，正在确认归档";
    case "receiving": return "服务器接收中，尚未确认保存";
    case "done": if (item.intake) return item.inbox?.status === "assigned" ? "已归入 PN 图集" : item.inbox?.status === "assigning" ? "共享已保存，后台归档中" : "共享已保存，等待归类"; return item.restored ? "已恢复到图集" : "已加入图集";
    case "duplicate": return "已有同图，已合并";
    case "failed": return item.uploaded ? "已上传，归档待重试" : "上传失败";
    case "cancelled": return "已取消";
  }
}

export function UploadPreview({ item, loaded }: { item: PnUploadItem; loaded: () => void }) {
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const remote = item.image?.thumbnail_status === "ready" ? item.image.thumb_url : item.inbox?.thumb_url;
  const src = remote && remote !== failedUrl ? remote : item.previewUrl;
  return src ? <img src={src} alt={`${(item.pn?.pn_display || "待归类")}：${item.image?.filename || item.name}`} draggable={false} loading="lazy" decoding="async" referrerPolicy="no-referrer" onLoad={() => { if (src === remote) loaded(); }} onError={() => { if (src === remote) setFailedUrl(src); }} /> : <span className="pn-upload-no-preview">{item.stage === "cancelled" ? "已取消" : "暂无预览"}</span>;
}

export function PnUploadStrip({ items, actions }: { items: PnUploadItem[]; actions: UploadActions }) {
  return <ul className="pn-upload-strip" aria-label="本次上传图片">{items.map((item) => <li key={item.id} className={`pn-upload-photo is-${item.stage}`}>
    <div className="pn-upload-preview"><UploadPreview item={item} loaded={() => actions.previewLoaded(item.id)} /></div>
    <span className="pn-upload-name" title={item.image?.filename || item.name}>{item.image?.filename || item.name}</span>
    <span className="pn-upload-status" role="status">{statusLabel(item)}</span>
    {item.stage === "uploading" && <progress value={item.progress} max={100} aria-label={`${item.name} 上传进度`} />}
    {(item.error || item.stage === "paused") && <span className={["waiting_cloud", "paused"].includes(item.stage) ? "pn-upload-notice" : "pn-upload-error"} role={["waiting_cloud", "paused"].includes(item.stage) ? "status" : "alert"}>{item.stage === "paused" ? "手动暂停，点击继续恢复。" : item.error}</span>}
    <Space size={4} wrap>
      {item.stage === "failed" && item.retryable && <Button size="small" onClick={() => actions.retry(item.id)} aria-label={`重试 ${(item.pn?.pn_display || "待归类")} ${item.name}`}>重试</Button>}
      {canPauseUpload(item) && actions.pause && <Button size="small" onClick={() => actions.pause?.(item.id)}>暂停</Button>}
      {item.stage === "paused" && actions.resume && <Button size="small" onClick={() => actions.resume?.(item.id)}>继续</Button>}
      {canCancelUpload(item) && <Button size="small" onClick={() => actions.cancel(item.id)} aria-label={`取消 ${(item.pn?.pn_display || "待归类")} ${item.name}`}>取消</Button>}
      {!isUploading(item) && item.stage !== "paused" && item.stage !== "waiting_cloud" && <Button size="small" type="text" onClick={() => actions.remove(item.id)} aria-label={`收起 ${(item.pn?.pn_display || "待归类")} ${item.name}`}>收起</Button>}
    </Space>
  </li>)}</ul>;
}

/** 整条 PN 都是投放目标；选择按钮只作为键盘操作的辅助入口。 */
export default function PnDropUpload({ pn, children, items, add, actions, enabled = true, mobile = false }: { pn: MatchedPn; children: React.ReactNode; items: PnUploadItem[]; add: (pn: MatchedPn, files: SelectedFile[]) => void; actions: UploadActions; enabled?: boolean; mobile?: boolean }) {
  const [active, setActive] = useState(false);
  const [issues, setIssues] = useState<string[]>([]);
  const input = useRef<HTMLInputElement>(null);
  const collecting = useRef(new Set<AbortController>());
  const dragDepth = useRef(0);
  useEffect(() => () => { for (const controller of collecting.current) controller.abort(); }, []);

  function addSelection(files: SelectedFile[]) {
    if (files.length > MAX_IMAGES_PER_SELECTION) { setIssues([IMAGE_SELECTION_LIMIT_MESSAGE]); return; }
    setIssues([]);
    if (files.length) add(pn, files);
  }

  async function drop(event: DragEvent<HTMLLIElement>) {
    event.preventDefault(); event.stopPropagation();
    dragDepth.current = 0; setActive(false);
    if (!event.dataTransfer.types.includes("Files")) return;
    const controller = new AbortController();
    collecting.current.add(controller);
    const files: SelectedFile[] = [];
    const readIssues: string[] = [];
    setIssues([]);
    try {
      await collectDroppedFiles(event.dataTransfer, {
        signal: controller.signal,
        onFile: (file) => {
          files.push(file);
          if (files.length > MAX_IMAGES_PER_SELECTION) {
            setIssues([IMAGE_SELECTION_LIMIT_MESSAGE]);
            controller.abort();
          }
        },
        onIssue: (issue) => readIssues.push(`${issue.relativePath}：${issue.message}`),
      });
      if (!controller.signal.aborted) {
        if (readIssues.length) setIssues([...readIssues, "本次未上传，请重新选择可读取的图片。"]);
        else addSelection(files);
      }
    } catch (error) {
      if (!controller.signal.aborted) setIssues((values) => [...values, error instanceof Error ? error.message : "文件读取失败，请重试。"]);
    } finally { collecting.current.delete(controller); }
  }

  if (!enabled) return <li className="pn-drop-row">{children}</li>;
  return <li className={`pn-drop-row${active ? " is-drop-active" : ""}`} aria-label={`向 ${pn.pn_display} 拖入图片`}
    onDragEnter={(event) => { if (event.dataTransfer.types.includes("Files")) { event.preventDefault(); dragDepth.current += 1; setActive(true); } }}
    onDragOver={(event) => { if (event.dataTransfer.types.includes("Files")) { event.preventDefault(); event.dataTransfer.dropEffect = "copy"; } }}
    onDragLeave={() => { dragDepth.current = Math.max(0, dragDepth.current - 1); if (!dragDepth.current) setActive(false); }} onDrop={(event) => void drop(event)}>
    {children}
    <div className="pn-drop-content">
      <div className="pn-drop-hint"><UploadOutlined aria-hidden="true" /><span>{active ? `松开，上传到 ${pn.pn_display}` : mobile ? "选择照片，直接加入此 PN 图集 · 每次最多 10 张" : "把照片拖到此商品卡片，自动加入此 PN 图集 · 每次最多 10 张"}</span><Button size={mobile ? "middle" : "small"} onClick={() => input.current?.click()} aria-label={`为 ${pn.pn_display} 选择图片`}>选择图片</Button></div>
      <input ref={input} type="file" multiple hidden accept="image/jpeg,image/png,image/webp" aria-label={`${pn.pn_display} 图片文件`} onChange={(event) => { const files = Array.from(event.currentTarget.files || [], (file) => ({ file, relativePath: file.name })); event.currentTarget.value = ""; addSelection(files); }} />
      {items.length > 0 && <PnUploadStrip items={items} actions={actions} />}
      {issues.length > 0 && <div className="pn-upload-error" role="alert">{issues.join("；")}<Button size="small" type="text" onClick={() => setIssues([])}>收起提示</Button></div>}
    </div>
  </li>;
}
