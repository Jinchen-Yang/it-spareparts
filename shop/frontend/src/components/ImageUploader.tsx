import { useEffect, useRef, useState, type ChangeEvent } from "react";
import { Button, Space, Typography } from "antd";
import { CameraOutlined, UploadOutlined } from "@ant-design/icons";
import { IMAGE_MIME_TYPES, MAX_IMAGE_BYTES, type ImageRegistration } from "../api/images";
import type { MatchedPn } from "../api/uploads";
import { UploadBoundary, useUploads } from "../uploads/GlobalUploadProvider";
import { isUploading } from "../uploads/PnUploadQueue";
import { IMAGE_SELECTION_LIMIT_MESSAGE, MAX_IMAGES_PER_SELECTION } from "../uploads/uploadLimits";
import { PnUploadStrip } from "./PnDropUpload";

export interface ImageUploaderProps {
  pnId: string;
  pn?: MatchedPn;
  onRegistered?: (result: ImageRegistration) => void;
  onQueued?: (ids: number[]) => void;
  disabled?: boolean;
  isDefect?: boolean;
  onBusyChange?: (busy: boolean) => void;
  source?: "phone" | "upload";
  prepareFile?: (file: File, signal?: AbortSignal) => Promise<File>;
  camera?: boolean;
  cameraLabel?: string;
}
function UploadInput({ pnId, pn, onRegistered, onQueued, disabled = false, isDefect = false, onBusyChange, source = "upload", prepareFile, camera = false, cameraLabel = "拍下一面" }: ImageUploaderProps) {
  const { queue, items } = useUploads();
  const [selectionError, setSelectionError] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null), cameraInput = useRef<HTMLInputElement>(null);
  const callbacks = useRef({ onRegistered, onBusyChange }); callbacks.current = { onRegistered, onBusyChange };
  const relevant = items.filter((item) => item.pn?.id === pnId);
  const busy = relevant.some(isUploading);
  useEffect(() => queue?.subscribeRegistered((target, result) => { if (target.id === pnId) callbacks.current.onRegistered?.(result); }), [queue, pnId]);
  useEffect(() => { callbacks.current.onBusyChange?.(busy); }, [busy]);
  useEffect(() => () => callbacks.current.onBusyChange?.(false), []);

  function selectFiles(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.currentTarget.files ?? []); event.currentTarget.value = "";
    if (disabled || !queue || !files.length) return;
    if (files.length > MAX_IMAGES_PER_SELECTION) { setSelectionError(IMAGE_SELECTION_LIMIT_MESSAGE); return; }
    setSelectionError(null);
    const target = pn || { id: pnId, pn_display: pnId, pn_norm: pnId, brand: null, category_major: null };
    const ids = queue.add(target, files.map((file) => ({ file, relativePath: file.name })), { source, isDefect, prepare: !!prepareFile });
    if (ids.length) onQueued?.(ids);
  }
  return <section aria-label="上传图片" style={{ minWidth: 0 }}>
    <Space wrap className={camera ? "capture-upload-actions" : undefined}>
      {camera && <Button type="primary" size="large" icon={<CameraOutlined aria-hidden="true" />} disabled={disabled || !queue} onClick={() => cameraInput.current?.click()}>{cameraLabel}</Button>}
      <Button size={camera ? "large" : undefined} icon={<UploadOutlined aria-hidden="true" />} disabled={disabled || !queue} onClick={() => fileInput.current?.click()}>{camera ? "相册多选" : "选择图片"}</Button>
      {!camera && <Typography.Text type="secondary">JPEG、PNG 或 WebP，单张不超过 {MAX_IMAGE_BYTES / 1024 / 1024} MB，每次最多 10 张，可分次追加。切换页面不影响上传。</Typography.Text>}
    </Space>
    {camera && <Typography.Paragraph type="secondary" className="capture-upload-hint">相册每次最多 10 张。加入队列后可继续拍摄或切换零件。</Typography.Paragraph>}
    {selectionError && <div className="pn-upload-error" role="alert">{selectionError}</div>}
    <input ref={fileInput} aria-label="选择上传图片" type="file" multiple accept={prepareFile ? "image/*" : IMAGE_MIME_TYPES.join(",")} disabled={disabled || !queue} onChange={selectFiles} hidden />
    {camera && <input ref={cameraInput} type="file" accept="image/*" capture="environment" aria-label="拍摄下一面" disabled={disabled || !queue} onChange={selectFiles} hidden />}
    {queue && relevant.length > 0 && <PnUploadStrip items={relevant.slice(-10)} actions={{ retry: (id) => queue.retry(id), cancel: (id) => queue.cancel(id), remove: (id) => queue.remove(id), previewLoaded: (id) => queue.previewLoaded(id), pause: (id) => queue.pause(id), resume: (id) => queue.resume(id) }} />}
    {relevant.length > 10 && <Typography.Text type="secondary">此处显示最近 10 张，全部任务可在右下角上传面板查看。</Typography.Text>}
  </section>;
}
export default function ImageUploader(props: ImageUploaderProps) { return <UploadBoundary><UploadInput {...props} /></UploadBoundary>; }
