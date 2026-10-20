import { Link } from "react-router-dom";
import { useLayoutEffect, useRef, useState } from "react";
import { UploadPreview } from "./PnDropUpload";
import { Button, Progress, Space } from "antd";
import { DownOutlined, UpOutlined, CloudUploadOutlined } from "@ant-design/icons";
import { canCancelUpload, canPauseUpload, isUnfinished, isUploading, type PnUploadItem, type PnUploadQueue } from "../uploads/PnUploadQueue";

export const formatBytes = (bytes: number) => bytes >= 1024 * 1024 ? `${(bytes / 1024 / 1024).toFixed(1)} MB` : bytes >= 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${Math.round(bytes)} B`;
export const formatEta = (seconds: number | null) => seconds === null ? "计算中" : seconds < 60 ? `${Math.ceil(seconds)} 秒` : `${Math.ceil(seconds / 60)} 分钟`;
const labels = { queued: "等待上传", preparing: "处理照片", signing: "准备续传", uploading: "上传中", registering: "确认归档", receiving: "服务器接收中，尚未确认保存", waiting_cloud: "等待云服务恢复", paused: "已暂停", done: "已完成", duplicate: "已有同图", failed: "上传失败", cancelled: "已取消" };

export function uploadTotals(items: PnUploadItem[]) {
  const effective = items.filter((item) => item.stage !== "cancelled");
  const total = effective.reduce((sum, item) => sum + (item.totalBytes || 0), 0);
  const loaded = effective.reduce((sum, item) => sum + Math.min(item.bytes || 0, item.totalBytes || 0), 0);
  const speed = effective.reduce((sum, item) => sum + (isUploading(item) ? item.speed || 0 : 0), 0);
  return { total, loaded, speed, count: effective.length, completed: effective.filter((item) => ["done", "duplicate"].includes(item.stage)).length, progress: total ? Math.round(loaded / total * 100) : 0, remaining: effective.filter(isUnfinished).length,
    eta: speed && !effective.some((item) => ["paused", "failed", "waiting_cloud"].includes(item.stage)) ? Math.max(0, total - loaded) / speed : null };
}

export default function FloatingUploadPanel({ queue, items, storageNotice, restoring }: { queue: PnUploadQueue; items: PnUploadItem[]; storageNotice: string | null; restoring: boolean }) {
  const [expanded, setExpanded] = useState(false);
  const [page, setPage] = useState(0);
  const panel = useRef<HTMLElement>(null);
  const visiblePanel = items.length > 0;
  useLayoutEffect(() => {
    const element = panel.current;
    if (!visiblePanel || !element) return;
    const style = document.documentElement.style;
    const measure = () => style.setProperty("--upload-panel-height", `${element.getBoundingClientRect().height}px`);
    measure();
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(element);
    return () => { observer?.disconnect(); style.removeProperty("--upload-panel-height"); };
  }, [visiblePanel]);
  if (!items.length) return null;
  const totals = uploadTotals(items);
  const shared = items.filter((item) => item.intake && item.stage === "done").length;
  const etaText = items.some((item) => item.stage === "waiting_cloud") ? "等待云服务恢复" : items.some((item) => item.stage === "failed") ? "待重试" : items.some((item) => item.stage === "paused") ? "暂停中" : formatEta(totals.eta);
  const transferText = !totals.remaining ? shared ? "共享已保存，可继续归类" : "归档完成" : items.some((item) => item.stage === "receiving") ? "服务器接收中，尚未确认保存" : items.some((item) => item.stage === "waiting_cloud") ? "等待服务恢复，任务已保留" : items.some((item) => item.stage === "uploading") ? `文件传输 ${totals.progress}% · ${formatBytes(totals.speed)}/秒` : items.some((item) => item.stage === "registering") ? "文件已传完，登记中" : items.some((item) => item.stage === "failed") ? "待重试，尚未全部归档" : items.some((item) => item.stage === "paused") ? "已暂停，进度已保留" : "正在准备上传";
  const currentPage = Math.min(page, Math.floor((items.length - 1) / 100));
  const visible = [...items.filter(isUnfinished), ...items.filter((item) => !isUnfinished(item))].slice(currentPage * 100, (currentPage + 1) * 100);
  return <aside ref={panel} className={`global-upload-panel${expanded ? " is-expanded" : ""}`} aria-label="全局上传面板">
    <button className="global-upload-bar" type="button" onClick={() => setExpanded((value) => !value)} aria-expanded={expanded} aria-controls="global-upload-details">
      <CloudUploadOutlined aria-hidden="true" /><span><strong>{totals.remaining ? `待完成 ${totals.remaining} 张` : "上传已完成"}</strong><small>{shared ? `已归档 ${totals.completed - shared} · 共享已保存 ${shared} / 共 ${totals.count}` : `已归档 ${totals.completed}/${totals.count}`} · {transferText}</small></span>{expanded ? <DownOutlined aria-hidden="true" /> : <UpOutlined aria-hidden="true" />}
    </button>
    {storageNotice && <p className="global-upload-storage-warning pn-upload-error" role="alert">{storageNotice}</p>}
    {expanded && <div id="global-upload-details" className="global-upload-details">
      <div className="global-upload-summary"><span>文件传输 {formatBytes(totals.loaded)} / {formatBytes(totals.total)}</span><span>{totals.remaining ? items.some((item) => item.stage === "registering") && totals.progress === 100 ? "等待归档完成" : `预计剩余：${etaText}` : "已完成"}</span></div>
      <Progress percent={totals.progress} showInfo={false} strokeColor="var(--c-success)" size="small" />
      {restoring && <p role="status">正在恢复本账户的上传任务…</p>}
      {!storageNotice && <p className="global-upload-note">切换页面继续上传。刷新后可恢复已保存任务；暂停保留已完成分片。</p>}
      <Space wrap size={4} className="global-upload-actions">
        <Button size="small" disabled={!items.some(canPauseUpload)} onClick={() => queue.pauseAll()}>全部暂停</Button>
        <Button size="small" disabled={!items.some((item) => item.stage === "paused")} onClick={() => queue.resumeAll()}>全部继续</Button>
        <Button size="small" disabled={!items.some((item) => item.stage === "failed" && item.retryable)} onClick={() => queue.retryAll()}>重试失败</Button>
        <Button size="small" disabled={!items.some((item) => !isUnfinished(item))} onClick={() => queue.clearFinished()}>清理已完成</Button>
      </Space>
      <ul className="global-upload-files" aria-label="全局上传任务">{visible.map((item) => <li key={item.id}>
        <UploadPreview item={item} loaded={() => queue.previewLoaded(item.id)} />
        <div className="global-upload-file"><strong className="pn-text">{(item.pn?.pn_display || "待归类")}</strong><span className="global-upload-name" title={item.name}>{item.name}</span>
          <span role="status">{item.intake && item.stage === "done" ? item.inbox?.status === "assigned" ? "已归档" : "共享已保存" : item.intake && item.stage === "registering" ? "文件已传完，提交收件箱" : labels[item.stage]}{item.stage === "uploading" ? ` · 文件传输 ${item.progress}%` : ""}</span>
          {item.stage === "uploading" && <><progress max={100} value={item.progress} aria-label={`${item.name} 上传进度`} /><small>{formatBytes(item.speed || 0)}/秒 · 剩余 {formatEta(item.eta ?? null)}</small></>}
          {(item.error || item.stage === "paused") && <span role={["waiting_cloud", "paused"].includes(item.stage) ? "status" : "alert"} className={["waiting_cloud", "paused"].includes(item.stage) ? "pn-upload-notice" : "pn-upload-error"}>{item.stage === "paused" ? "手动暂停，点击继续恢复。" : item.error}</span>}
          {item.inboxId && <Link to={`/inbox?item=${encodeURIComponent(item.inboxId)}`}>查看共享任务</Link>}
          <Space wrap size={4}>
            {canPauseUpload(item) && <Button size="small" onClick={() => queue.pause(item.id)} aria-label={`暂停 ${(item.pn?.pn_display || "待归类")} ${item.name}`}>暂停</Button>}
            {item.stage === "paused" && <Button size="small" onClick={() => queue.resume(item.id)} aria-label={`继续 ${(item.pn?.pn_display || "待归类")} ${item.name}`}>继续</Button>}
            {item.stage === "failed" && item.retryable && <Button size="small" onClick={() => queue.retry(item.id)} aria-label={`重试 ${(item.pn?.pn_display || "待归类")} ${item.name}`}>重试</Button>}
            {item.stage === "failed" && item.restartRequired && !item.localFileMissing && <Button size="small" onClick={() => queue.restart(item.id)}>重新上传</Button>}
            {item.stage === "failed" && item.localFileMissing && (!item.inboxId || item.restartRequired) && <Link to={item.source === "phone" ? "/m/capture" : "/upload"}>重新选择图片</Link>}
            {canCancelUpload(item) && <Button size="small" type="text" onClick={() => queue.cancel(item.id)} aria-label={`取消 ${(item.pn?.pn_display || "待归类")} ${item.name}`}>取消</Button>}
          </Space>
        </div>
      </li>)}</ul>
      {items.length > 100 && <Space><Button size="small" disabled={!currentPage} onClick={() => setPage(currentPage - 1)}>上一页</Button><small>第 {currentPage + 1} 页 · 共 {items.length} 项</small><Button size="small" disabled={(currentPage + 1) * 100 >= items.length} onClick={() => setPage(currentPage + 1)}>下一页</Button></Space>}
    </div>}
  </aside>;
}
