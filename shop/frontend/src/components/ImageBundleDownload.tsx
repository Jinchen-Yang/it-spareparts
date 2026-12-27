import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Checkbox, Empty, Modal, Radio, Space, Spin, Typography } from "antd";
import { DownloadOutlined, ReloadOutlined } from "@ant-design/icons";
import { ApiError, getPn, type Grade, type Pn } from "../api";
import { createBundle, getBundle, getBundleOptions, type BundleOptions, type ImageBundle } from "../api/bundles";
import { exportableImages, formatBytes, imageBatches } from "../uploads/exportSelection";
import ImageThumbnail from "./ImageThumbnail";
import { shopUrl } from "../deployment";

function BundleDialog({ pn, grade, onClose, onPnChange, previousJob, onJobChange }: { pn: Pn; grade: Grade; onClose: () => void; onPnChange: (value: Pn) => void; previousJob: ImageBundle | null; onJobChange: (value: ImageBundle | null) => void }) {
  const [options, setOptions] = useState<BundleOptions | null>(null);
  const [gallery, setGallery] = useState(pn);
  const [subset, setSubset] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [watermark, setWatermark] = useState(false);
  const [job, setJob] = useState<ImageBundle | null>(previousJob);
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [pollStopped, setPollStopped] = useState(false);
  const [pollVersion, setPollVersion] = useState(0);
  const alive = useRef(true);
  const controller = useRef<AbortController | null>(null);
  const jobController = useRef<AbortController | null>(null);
  const images = exportableImages(gallery.images || [], grade);
  const chosen = subset ? images.filter((image) => selected.includes(image.id)) : images;
  const totalBytes = chosen.reduce((sum, image) => sum + image.bytes, 0);
  const overLimit = !!options && (chosen.length > options.limits.max_images || totalBytes > options.limits.max_bytes);
  const currentVersion = !!options && gallery.gallery_revision === options.gallery_revision;
  const pending = job?.status === "queued" || job?.status === "running";
  useEffect(() => { onJobChange(job); }, [job, onJobChange]);

  const loadOptions = useCallback(async () => {
    controller.current?.abort();
    const request = new AbortController(); controller.current = request;
    setLoading(true); setError(null); setOptions(null); setSelected([]);
    try {
      const [fresh, available] = await Promise.all([getPn(pn.id, request.signal), getBundleOptions(pn.id, grade, request.signal)]);
      if (request.signal.aborted || !alive.current) return;
      setGallery(fresh); onPnChange(fresh); setOptions(available);
      const eligible = exportableImages(fresh.images || [], grade);
      const oversized = available.image_count > available.limits.max_images || available.total_bytes > available.limits.max_bytes;
      setSubset(oversized);
      setSelected((oversized ? imageBatches(eligible, available.limits)[0] || [] : eligible).map((image) => image.id));
      if (fresh.gallery_revision !== available.gallery_revision) setError("图集刚刚发生变化，请刷新后再选择图片。");
    } catch (reason) { if (!request.signal.aborted && alive.current) setError(reason instanceof Error ? reason.message : "读取导出选项失败，请重试。"); }
    finally { if (!request.signal.aborted && alive.current) setLoading(false); }
  }, [pn.id, grade, onPnChange]);

  useEffect(() => { alive.current = true; void loadOptions(); return () => { alive.current = false; controller.current?.abort(); jobController.current?.abort(); }; }, [loadOptions]);

  const refreshJob = useCallback(async () => {
    if (!job) return false;
    jobController.current?.abort();
    const request = new AbortController(); jobController.current = request;
    try {
      const result = await getBundle(job.id, request.signal);
      if (request.signal.aborted || !alive.current) return false;
      setJob(result); setError(null);
      return true;
    } catch (reason) {
      if (!request.signal.aborted && alive.current) {
        setError(reason instanceof ApiError && reason.status === 410 ? "这个导出文件已过期，请重新生成。" : reason instanceof Error ? reason.message : "查询导出进度失败，请重试。");
        if (reason instanceof ApiError && reason.status === 410) setJob((value) => value ? { ...value, status: "failed", archives: [], error: "导出文件已过期，请重新生成。" } : value);
        if (reason instanceof ApiError && [401, 403, 404].includes(reason.status)) setJob(null);
        setPollStopped(true);
      }
      return false;
    }
  }, [job?.id]);

  useEffect(() => { if (previousJob?.id) void refreshJob(); }, [previousJob?.id, refreshJob]);

  useEffect(() => {
    if (!pending) return;
    let stopped = false;
    let count = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => {
      clearTimeout(timer);
      if (stopped || document.hidden) return;
      if (count >= 60) { setPollStopped(true); return; }
      timer = setTimeout(async () => { count += 1; if (await refreshJob()) schedule(); }, 2_000);
    };
    setPollStopped(false); schedule();
    document.addEventListener("visibilitychange", schedule);
    return () => { stopped = true; clearTimeout(timer); document.removeEventListener("visibilitychange", schedule); };
  }, [pending, refreshJob, pollVersion]);

  async function generate() {
    if (!options || !chosen.length || overLimit || !currentVersion) return;
    jobController.current?.abort();
    controller.current?.abort();
    const request = new AbortController(); controller.current = request;
    setCreating(true); setError(null); setNotice(null); setJob(null);
    try {
      const result = await createBundle(pn.id, { grade, expected_revision: options.gallery_revision, watermark: options.watermark_available && watermark, ...(subset ? { image_ids: chosen.map((image) => image.id) } : {}) }, request.signal);
      if (!request.signal.aborted && alive.current) { setJob(result); setPollVersion((value) => value + 1); }
    } catch (reason) {
      if (request.signal.aborted || !alive.current) return;
      if (reason instanceof ApiError && reason.status === 409) { await loadOptions(); if (alive.current) setNotice("图集已更新，已刷新图片；请重新核对选择后生成。"); }
      else setError(reason instanceof Error ? reason.message : "创建导出任务失败，请重试。");
    } finally { if (alive.current) setCreating(false); }
  }

  return <Modal title={`保存${grade === "good" ? "好件" : "坏件"}图片`} open onCancel={onClose} footer={null} width={620} destroyOnHidden>
    <Typography.Paragraph type="secondary">ZIP 按图集顺序打包；分包后每次点一个下载。下载和水印不会修改原图。需要单张水印图时，只选那张图片生成 ZIP。</Typography.Paragraph>
    {notice && <Alert className="form-alert" type="info" showIcon message={notice} />}
    {error && <Alert className="form-alert" type="error" showIcon message={error} />}
    {loading ? <div className="loading-panel"><Spin /><span>正在读取图片…</span></div> : <>
      {!options ? <Button onClick={() => void loadOptions()}>重新读取</Button> : <>
        <Typography.Paragraph>可导出 {options.image_count} 张 · {formatBytes(options.total_bytes)}</Typography.Paragraph>
        <Typography.Paragraph type="secondary">每次任务最多 {options.limits.max_images} 张 / {formatBytes(options.limits.max_bytes)}；大图库可选子集分批，图库本身不限这些数量。</Typography.Paragraph>
        <Radio.Group value={subset} onChange={(event) => setSubset(event.target.value)} disabled={creating || pending}><Radio.Button value={false}>整套图片</Radio.Button><Radio.Button value>选择部分图片</Radio.Button></Radio.Group>
        {subset && <div className="bundle-selection"><Space wrap>{imageBatches(images, options.limits).map((batch, index) => <Button key={index} size="small" disabled={creating || pending} onClick={() => setSelected(batch.map((image) => image.id))}>选择第 {index + 1} 批（{batch.length} 张）</Button>)}</Space><div className="bundle-image-options">{images.map((image, index) => <Checkbox key={image.id} checked={selected.includes(image.id)} disabled={creating || pending} onChange={(event) => setSelected((ids) => event.target.checked ? [...ids, image.id] : ids.filter((id) => id !== image.id))}><span className="bundle-choice"><span className="bundle-choice-thumb"><ImageThumbnail image={image} alt={`选择图片 ${index + 1}`} /></span><span>图片 {index + 1}<br />{formatBytes(image.bytes)}{image.is_defect ? " · 瑕疵" : ""}</span></span></Checkbox>)}</div></div>}
        {!images.length && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="这个视图暂无可保存的图片" />}
        <Typography.Paragraph className="bundle-selected-count">已选 {chosen.length} 张 · {formatBytes(totalBytes)}</Typography.Paragraph>
        {overLimit && <Alert className="form-alert" type="warning" showIcon message="本次选择超过任务限制，请选择部分图片，分批生成。" />}
        <Checkbox checked={watermark} disabled={!options.watermark_available || creating || pending} onChange={(event) => setWatermark(event.target.checked)}>在导出副本添加配置好的水印</Checkbox>
        {!options.watermark_available && <Typography.Paragraph type="secondary">当前未配置水印。</Typography.Paragraph>}
        <div className="bundle-actions"><Button type="primary" size="large" block disabled={!chosen.length || overLimit || !currentVersion || pending} loading={creating} onClick={() => void generate()}>{job ? "重新生成所选图片" : "生成 ZIP 下载"}</Button><Button disabled={creating || pending} onClick={() => void loadOptions()} icon={<ReloadOutlined aria-hidden="true" />}>刷新图集</Button></div>
      </>}
    </>}
    {job && <div className="bundle-result" aria-live="polite">
      <Typography.Paragraph>本次导出：{job.grade === "good" ? "好件" : "坏件"} · {job.image_count} 张 · {job.watermark ? "含水印" : "无水印"}</Typography.Paragraph>
      {pending && <Typography.Paragraph><Spin size="small" /> {job.status === "queued" ? "已排队，等待生成" : "正在生成 ZIP"}{pollStopped ? "，可手动刷新进度。" : "，会自动刷新。"}</Typography.Paragraph>}
      {job.status === "failed" && <Alert type="error" message={job.error || "生成失败，请重试。"} />}
      {job.status === "done" && <><Typography.Paragraph>已生成 {job.archives.length} 个分包，请逐个下载。链接过期时刷新下方状态；导出文件过期后重新生成。</Typography.Paragraph><ul className="bundle-archives">{job.archives.map((archive) => <li key={archive.part}><a href={shopUrl(archive.url)} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer" className="archive-download"><DownloadOutlined aria-hidden="true" /> 下载第 {archive.part} 包（{archive.image_count} 张 · {formatBytes(archive.bytes)}）</a><Typography.Text type="secondary">{archive.filename}</Typography.Text><Typography.Text type="secondary">链接到期：{new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", hour12: false, dateStyle: "short", timeStyle: "short" }).format(new Date(archive.expires_at))}（北京时间）</Typography.Text></li>)}</ul></>}
      <Button size="large" onClick={() => { setPollVersion((value) => value + 1); void refreshJob(); }}>刷新下载状态与链接</Button>
    </div>}
  </Modal>;
}

export default function ImageBundleDownload(props: { pn: Pn; grade: Grade; onPnChange: (value: Pn) => void }) {
  const [open, setOpen] = useState(false);
  const [job, setJob] = useState<ImageBundle | null>(null);
  return <><Button size="large" block icon={<DownloadOutlined aria-hidden="true" />} onClick={() => setOpen(true)}>{job && ["queued", "running"].includes(job.status) ? "查看图片下载进度" : "打包下载图片"}</Button>{open && <BundleDialog {...props} previousJob={job} onJobChange={setJob} onClose={() => setOpen(false)} />}</>;
}
