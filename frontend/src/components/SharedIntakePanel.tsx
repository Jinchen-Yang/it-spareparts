import { useEffect, useRef, useState, type ChangeEvent, type DragEvent } from "react";
import { Alert, Button, Card, Checkbox, Space, Tag, Typography } from "antd";
import { CameraOutlined, FolderOpenOutlined, InboxOutlined, UploadOutlined } from "@ant-design/icons";
import { Link } from "react-router-dom";
import ProductSearch from "./ProductSearch";
import type { MatchedPn } from "../api/uploads";
import { useUploads } from "../uploads/GlobalUploadProvider";
import { collectDroppedFiles, collectSelectedFiles, type CollectionOptions, type SelectedFile } from "../uploads/collectFiles";
import { IMAGE_SELECTION_LIMIT_MESSAGE } from "../uploads/uploadLimits";

/** Both entry points put photos into the same durable server inbox. No filename/OCR auto-assignment. */
export default function SharedIntakePanel({ phone = false }: { phone?: boolean }) {
  const { queue, restoring } = useUploads();
  const [query, setQuery] = useState("");
  const [target, setTarget] = useState<MatchedPn | null>(null);
  const [recognize, setRecognize] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [reading, setReading] = useState(false);
  const camera = useRef<HTMLInputElement>(null), input = useRef<HTMLInputElement>(null), folder = useRef<HTMLInputElement>(null);
  const controller = useRef<AbortController | null>(null);
  const batch = useRef({ id: crypto.randomUUID(), nextOrder: 0 });
  const [lastGroup, setLastGroup] = useState<string | null>(null);
  const [groupNumber, setGroupNumber] = useState(1), [groupPhotos, setGroupPhotos] = useState(0);
  useEffect(() => () => controller.current?.abort(), []);

  async function collect(loader: (options: CollectionOptions) => Promise<unknown>) {
    if (controller.current) { setErrors(["正在读取上一批文件，请稍后重新拖入这一批。"]); return; }
    if (!queue || restoring) return;
    const abort = new AbortController(); controller.current = abort;
    // Snapshot the operator's explicit target before any asynchronous directory traversal.
    const pn = target ? { ...target } : null, groupId = batch.current.id, wantRecognition = !pn && recognize;
    setReading(true); setNotice(null); setErrors([]);
    let pending: SelectedFile[] = [], count = 0;
    const flush = () => {
      if (!pending.length) return;
      queue.add(pn, pending, { source: phone ? "phone" : "upload", prepare: phone, intake: { groupId, recognize: wantRecognition, clientOrder: batch.current.nextOrder } });
      batch.current.nextOrder += pending.length; count += pending.length; pending = []; setLastGroup(groupId); setGroupPhotos(batch.current.nextOrder);
    };
    try {
      await loader({ signal: abort.signal, onFile: (file) => { if (!abort.signal.aborted) { pending.push(file); if (pending.length === 10) flush(); } }, onIssue: (issue) => { if (!abort.signal.aborted) setErrors((items) => [...items, `${issue.relativePath}：${issue.message}`]); } });
      if (!abort.signal.aborted) { flush(); setNotice(count ? `已加入 ${count} 张本机上传任务${pn ? `，目标固定为 ${pn.pn_display}` : ""}。服务端确认保存后，其他员工可在共享收件箱接手。` : "没有可上传的照片。"); }
    } catch (error) { if (!abort.signal.aborted) setErrors([error instanceof Error ? error.message : "读取图片失败，请重试。"]); }
    finally { if (!abort.signal.aborted) setReading(false); if (controller.current === abort) controller.current = null; }
  }
  function selected(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.currentTarget.files || []); event.currentTarget.value = "";
    if (phone && files.length > 10) { setNotice(null); setErrors([IMAGE_SELECTION_LIMIT_MESSAGE]); return; }
    if (files.length) void collect((options) => collectSelectedFiles(files, options));
  }
  function drop(event: DragEvent<HTMLDivElement>) { event.preventDefault(); if (event.dataTransfer.types.includes("Files")) void collect((options) => collectDroppedFiles(event.dataTransfer, options)); }

  return <Card title={phone ? "拍照或选择照片" : "照片上传到共享收件箱"} className="shared-intake-card">
    {phone && <div className="intake-group"><Space wrap><strong>第 {groupNumber} 件 · 已加入 {groupPhotos} 张</strong><Button disabled={reading || !groupPhotos} onClick={() => { if (reading) return; batch.current = { id: crypto.randomUUID(), nextOrder: 0 }; setGroupNumber((value) => value + 1); setGroupPhotos(0); setTarget(null); setQuery(""); setNotice("已开始下一件，前一件继续后台上传。"); }}>下一件</Button></Space><p>同一件可继续拍 1–2 张；拍完点“下一件”，无需等识别或归档。组内照片仍需人工确认同属一个 PN。</p></div>}
    <ProductSearch label="选择上传目标 PN（可留空）" suggestionLabel="上传目标 PN 建议" value={query} limit={10} onChange={(value) => { setQuery(value); setTarget(null); }} onSelect={(pn) => { setTarget(pn); setQuery(pn.pn_display); }} />
    <div className="intake-target">{target ? <Space wrap><Tag color="green">已选 {target.pn_display}</Tag><span>上传后后台归入此 PN</span><Button onClick={() => { setTarget(null); setQuery(""); }}>改为待归类</Button></Space> : <Typography.Paragraph type="secondary">暂不选 PN 也可上传。文件名仅作为建议，稍后可手填、识别或明确新建 PN。</Typography.Paragraph>}</div>
    {!target && <Checkbox checked={recognize} onChange={(event) => setRecognize(event.target.checked)}>上传后用视觉模型识别 PN（仍需人工确认）</Checkbox>}
    <div className={phone ? "capture-photo-actions intake-actions" : "bulk-dropzone intake-actions"} onDragOver={(event) => { if (!phone && event.dataTransfer.types.includes("Files")) event.preventDefault(); }} onDrop={phone ? undefined : drop} aria-label="共享照片上传区">
      {!phone && <><InboxOutlined aria-hidden="true" /><Typography.Paragraph>拖入照片或文件夹；同一文件夹里的照片不会自动认作同款。</Typography.Paragraph></>}
      <Space wrap>
        {phone && <Button size="large" type="primary" icon={<CameraOutlined />} disabled={!queue || restoring || reading} onClick={() => camera.current?.click()}>拍照</Button>}
        <Button size={phone ? "large" : "middle"} icon={<UploadOutlined />} disabled={!queue || restoring || reading} onClick={() => input.current?.click()}>{phone ? "相册多选" : "选择图片"}</Button>
        {!phone && <Button icon={<FolderOpenOutlined />} disabled={!queue || restoring || reading} onClick={() => folder.current?.click()}>选择文件夹</Button>}
      </Space>
    </div>
    <input ref={camera} type="file" accept="image/*" capture="environment" aria-label="拍摄共享照片" hidden onChange={selected} />
    <input ref={input} type="file" multiple accept={phone ? "image/*" : "image/jpeg,image/png,image/webp"} aria-label="选择共享照片" hidden onChange={selected} />
    <input ref={folder} type="file" multiple {...{ webkitdirectory: "" }} aria-label="选择共享图片文件夹" hidden onChange={selected} />
    <Typography.Paragraph type="secondary">{phone ? "相册每次最多 10 张，可连续拍摄或分次追加。" : "JPEG、PNG、WebP，单张不超过 20 MB。"}未传完的文件在本机续传；“共享已保存”后换页面、换设备或换人均可接手。</Typography.Paragraph>
    {reading && <p role="status">正在读取文件…已加入的文件可在右下角查看进度。</p>}
    {notice && <Alert type="info" showIcon message={notice} />}
    {!!errors.length && <Alert type="error" showIcon message={errors.join("；")} />}
    <Space wrap><Link to="/inbox">打开全员共享图片收件箱</Link>{lastGroup && <Link to={`/inbox?group_id=${lastGroup}`}>按顺序处理本次照片</Link>}</Space>
  </Card>;
}
