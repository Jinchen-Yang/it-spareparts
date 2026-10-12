import { useRef, useState, type ChangeEvent } from "react";
import { Alert, Button, Card, Input, Spin, Tag, Typography } from "antd";
import { CameraOutlined, CheckOutlined, ReloadOutlined, UploadOutlined } from "@ant-design/icons";
import { Link } from "react-router-dom";
import type { PnSuggestion } from "../api";
import { useAuth } from "../auth/AuthContext";
import { useCloudService } from "../components/CloudServiceProvider";
import ImageThumbnail from "../components/ImageThumbnail";
import ImageUploader from "../components/ImageUploader";
import ProductSearch from "../components/ProductSearch";
import { categoryLabel, shortSpecs } from "../components/productValues";
import { compressPhonePhoto } from "../capture/compressPhonePhoto";
import { useBatchCapture } from "../capture/useBatchCapture";
import type { CaptureGroup, CaptureGroupPhase } from "../capture/BatchCaptureQueue";
import { UploadBoundary, useUploads } from "../uploads/GlobalUploadProvider";

const phaseLabels: Record<CaptureGroupPhase, string> = { queued: "排队中", preparing: "处理照片", uploading: "上传中", recognizing: "识别中", review: "待确认", saving: "登记中", complete: "已归档", paused: "待继续", waiting_cloud: "等待云服务" };
type Batch = ReturnType<typeof useBatchCapture>;

export default function PhoneCapturePage() {
  return <UploadBoundary><PhoneCaptureContent /></UploadBoundary>;
}
function PhoneCaptureContent() {
  const { user } = useAuth();
  const { queue } = useUploads();
  const cloud = useCloudService();
  const batch = useBatchCapture({ userId: user!.id, acquireUploadSlot: (signal) => queue ? queue.acquireUploadSlot(signal) : Promise.reject(new Error("上传队列正在准备，请重试。")), cloudPausedMessage: cloud?.state === "paused" ? cloud.message || "图片服务暂不可用，任务已保留。" : null });
  const [query, setQuery] = useState("");
  const [directPn, setDirectPn] = useState<PnSuggestion | null>(null);
  const [selectionError, setSelectionError] = useState<string | null>(null);
  const cameraInput = useRef<HTMLInputElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const completed = batch.groups.filter((group) => group.phase === "complete").length;

  async function addPhotos(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.currentTarget.files || []); event.currentTarget.value = "";
    if (!files.length) return;
    setSelectionError(null);
    try { const ids = await batch.addPhotos(files); if (!batch.nextConfirmId && ids.length) batch.selectGroup(ids[0]); }
    catch (error) { setSelectionError(error instanceof Error ? error.message : "照片未加入，请重试。"); }
  }
  async function confirm(id: string) {
    batch.selectGroup(id);
    await batch.confirm(id);
  }

  return <div className="phone-capture-page">
    <div className="page-header"><div><h1>拍照建档</h1><div className="sub">知道 PN 直接拍；带标签的零件可先批量拍，再逐组确认。</div></div></div>
    <Card title="搜索 PN，直接拍照" className="capture-direct-card">
      <ProductSearch label="搜索拍摄 PN" suggestionLabel="拍摄 PN 搜索建议" value={query} onChange={(value) => { setQuery(value); setDirectPn(null); }} onSelect={(pn) => { setQuery(pn.pn_display); setDirectPn(pn); }} limit={10} />
      {directPn ? <section className="capture-direct-target" aria-label={`直接拍摄 ${directPn.pn_display}`}>
        <div className="capture-target-heading"><strong className="pn-text">{directPn.pn_display}</strong><Tag color="green">已选定</Tag><Button type="text" onClick={() => { setDirectPn(null); setQuery(""); }}>切换 PN</Button></div>
        <Typography.Paragraph type="secondary">{directPn.display_summary || directPn.summary || "描述待补充"}</Typography.Paragraph>
        <ImageUploader key={directPn.id} pnId={directPn.id} pn={directPn} source="phone" prepareFile={compressPhonePhoto} camera cameraLabel="拍照上传" />
      </section> : <Typography.Paragraph className="capture-upload-hint" type="secondary">输入即显示前 10 个候选，点选后照片直接归入该 PN。</Typography.Paragraph>}
    </Card>

    <Card title="拍标签，批量识别" className="capture-batch-card" extra={batch.groups.length ? <span className="capture-count">已归档 {completed}/{batch.groups.length}</span> : undefined}>
      <Typography.Paragraph type="secondary" className="capture-batch-hint">每张标签照单独一组，识别后按拍摄顺序确认。确认后可补拍其他面。</Typography.Paragraph>
      <div className="capture-photo-actions">
        <Button type="primary" size="large" block icon={<CameraOutlined aria-hidden="true" />} disabled={!batch.ready || !queue} onClick={() => cameraInput.current?.click()}>拍贴码面</Button>
        <Button size="large" block icon={<UploadOutlined aria-hidden="true" />} disabled={!batch.ready || !queue} onClick={() => fileInput.current?.click()}>相册多选标签照</Button>
      </div>
      <input ref={cameraInput} type="file" accept="image/*" capture="environment" aria-label="拍摄贴码照片" hidden disabled={!batch.ready || !queue} onChange={(event) => void addPhotos(event)} />
      <input ref={fileInput} type="file" accept="image/*" multiple aria-label="选择贴码照片" hidden disabled={!batch.ready || !queue} onChange={(event) => void addPhotos(event)} />
      <Typography.Paragraph type="secondary" className="capture-upload-hint">每次相册最多 10 张，可继续拍摄或分次追加。未确认的照片不会进入商品图集。</Typography.Paragraph>
      {!batch.ready && <p role="status">正在恢复本账户的贴码照片…</p>}
      {selectionError && <Alert type="error" showIcon message={selectionError} className="form-alert" />}
      {batch.storageNotice && <Alert type="warning" showIcon message={batch.storageNotice} className="form-alert" />}
      {!!batch.groups.length && <ol className="capture-group-strip" aria-label="按拍摄顺序的待确认组">{batch.groups.map((group) => <li key={group.id}>
        <button type="button" className={group.id === batch.activeGroupId ? "is-current" : ""} aria-current={group.id === batch.activeGroupId ? "step" : undefined} aria-label={`第 ${group.order + 1} 组 ${group.name} ${phaseLabels[group.phase]}`} onClick={() => batch.selectGroup(group.id)}>
          {group.previewUrl ? <img src={group.previewUrl} alt="" /> : <span className="capture-group-placeholder"><CheckOutlined /></span>}
          <strong>第 {group.order + 1} 组</strong><span>{phaseLabels[group.phase]}</span>
        </button>
      </li>)}</ol>}
    </Card>
    {batch.activeGroup && <CaptureGroupReview key={batch.activeGroup.id} group={batch.activeGroup} batch={batch} confirm={confirm} />}
    <Typography.Paragraph type="secondary" className="capture-local-note">没有 PN 标签的混合照片，可前往<Link to="/upload">批量上传</Link>按现有方式归类。</Typography.Paragraph>
  </div>;
}

function CaptureGroupReview({ group, batch, confirm }: { group: CaptureGroup; batch: Batch; confirm: (id: string) => Promise<void> }) {
  const [manualPn, setManualPn] = useState("");
  const seenPnIds = new Set<string>();
  const existingCandidates = group.candidates.filter((candidate) => {
    const id = candidate.pn?.id;
    if (!id || seenPnIds.has(id)) return false;
    seenPnIds.add(id); return true;
  }).slice(0, 5);
  const newCandidates = group.candidates.filter((candidate) => !candidate.pn);
  const canConfirm = group.id === batch.nextConfirmId;
  const confirmDisabled = group.busy || !group.ticketReady || !canConfirm || group.phase === "waiting_cloud";
  return <section className="capture-group-review" aria-label={`核对第 ${group.order + 1} 组`}>
    <div className="capture-review-heading"><h2>第 {group.order + 1} 组 · {phaseLabels[group.phase]}</h2>{(!group.fixed || group.phase === "complete") && <Button type="text" onClick={() => batch.remove(group.id)}>{group.phase === "complete" ? "收起记录" : "移除这组"}</Button>}</div>
    {group.error && <Alert type="error" showIcon message={group.error} className="form-alert" />}
    {group.notice && !(group.phase === "review" && group.candidates.length) && <Alert type={group.phase === "complete" ? "success" : "info"} showIcon message={group.notice} className="form-alert" />}
    {group.phase === "complete" && group.selected ? <>
      <Card title="正在拍摄这个 PN" extra={<Tag color="green">已确认</Tag>} className="capture-current-pn"><Typography.Title level={2} className="pn-text">{group.selected.pn_display}</Typography.Title><Typography.Paragraph>{group.selected.display_summary || group.selected.summary || "产品资料待补全"}</Typography.Paragraph><Link to={`/pn/${group.selected.id}`}>查看 PN 图集</Link>
        <ImageUploader key={group.selected.id} pnId={group.selected.id} pn={group.selected} source="phone" prepareFile={compressPhonePhoto} camera />
      </Card>
      {batch.nextConfirmId && <Button className="capture-next-pn" type="primary" size="large" block onClick={() => batch.selectGroup(batch.nextConfirmId)}>处理下一组</Button>}
      <Typography.Paragraph type="secondary" className="capture-upload-hint">补拍照片加入队列后可立即处理下一组，照片会继续归入当前 PN。</Typography.Paragraph>
    </> : <>
      <Card className="capture-photo-card">
        {group.previewUrl && <img src={group.previewUrl} alt={`第 ${group.order + 1} 组贴码照片`} className="capture-label-preview" />}
        {group.busy && <div className="capture-busy" role="status"><Spin /><span>{group.lookingUp ? "正在读取 PN 资料…" : `${phaseLabels[group.phase]}…可继续拍摄其他零件。`}</span></div>}
        {group.phase === "recognizing" && <Button size="large" block onClick={() => batch.clearSelection(group.id)}>跳过识别，手动输入 PN</Button>}
        {!group.busy && group.phase !== "waiting_cloud" && <Button size="large" block className="capture-retry" icon={<ReloadOutlined aria-hidden="true" />} onClick={() => batch.retry(group.id)}>{group.fixed ? "重试登记到已确认 PN" : group.ticketReady ? "重新识别这张照片" : "重新上传贴码照并识别"}</Button>}
      </Card>
      {!canConfirm && <Alert type="info" showIcon message="请先确认前面的照片，再处理这一组。" action={<Button onClick={() => batch.selectGroup(batch.nextConfirmId)}>回到待确认组</Button>} className="form-alert" />}
      {group.phase === "review" && !group.fixed && <Card title="确认照片上的 PN" className="capture-review">
        <section className="capture-candidate-group" aria-labelledby="capture-existing-heading">
          <Typography.Title level={4} id="capture-existing-heading">可能对应的已有 PN</Typography.Title>
          {existingCandidates.length ? <ul className="capture-candidates" aria-label="可能对应的已有 PN">{existingCandidates.map((candidate) => candidate.pn && <li key={`known:${candidate.pn.id}`}>
            <Button block size="large" disabled={group.busy} onClick={() => void batch.chooseCandidate(group.id, candidate)}><span className="pn-text">{candidate.pn.pn_display}</span><Tag color="green" className="capture-candidate-existing">已有资料</Tag></Button>
            {candidate.match_type === "similar" && <Typography.Paragraph className="capture-match-note">识别原值：<span className="pn-text">{candidate.raw_pn}</span> · 近似匹配，请核对</Typography.Paragraph>}
            {candidate.pn.brand && <Typography.Text type="secondary">{candidate.pn.brand} {categoryLabel(candidate.pn.category_major)}</Typography.Text>}
          </li>)}</ul> : <Typography.Paragraph type="secondary">暂无已有 PN 候选，可核对下方识别值或手动输入。</Typography.Paragraph>}
        </section>
        {!!newCandidates.length && <section className="capture-candidate-group" aria-labelledby="capture-new-heading"><Typography.Title level={4} id="capture-new-heading">可能的新 PN</Typography.Title>
          <ul className="capture-candidates" aria-label="可能的新 PN">{newCandidates.map((candidate) => <li key={`new:${candidate.pn_norm}`}><Button block size="large" disabled={group.busy} onClick={() => void batch.chooseCandidate(group.id, candidate)}><span className="pn-text">{candidate.raw_pn}</span><Tag color="blue" className="capture-candidate-new">待确认新 PN</Tag></Button></li>)}</ul>
        </section>}
        <Typography.Paragraph type="secondary" className="capture-manual-hint">候选不对？输入标签上的完整 PN 查找。</Typography.Paragraph>
        <Input.Search size="large" aria-label="手动输入 PN" placeholder="输入完整 PN" maxLength={256} value={manualPn} disabled={group.busy && !group.lookingUp} onChange={(event) => { setManualPn(event.target.value); batch.clearSelection(group.id); }} onSearch={() => void batch.lookup(group.id, manualPn)} enterButton="查找" />
      </Card>}
      {group.selected && <Card title={group.fixed ? "已固定本次归档 PN" : "核对已有 PN"} className="capture-pn-review">
        <div className="capture-pn-identity"><div className="capture-pn-thumbnail"><ImageThumbnail image={group.selected.main_image} alt={`${group.selected.pn_display} 已有图片`} emptyLabel={group.selected.has_image ? !group.selected.images?.length ? "已有图片，打开 PN 图集查看" : "暂无通用图" : "暂无图片"} /></div><div><Typography.Title level={2} className="pn-text">{group.selected.pn_display}</Typography.Title><Typography.Paragraph>{[group.selected.brand, categoryLabel(group.selected.category_major), categoryLabel(group.selected.category_minor)].filter(Boolean).join(" · ") || "品牌和品类待补全"}</Typography.Paragraph></div></div>
        {group.selected.has_image && !group.selected.main_image && !group.selected.images?.length && <Typography.Paragraph><Link to={`/pn/${group.selected.id}`} target="_blank" rel="noopener noreferrer">查看已有 PN 图集</Link></Typography.Paragraph>}
        {(group.selected.display_summary || group.selected.summary) && <Typography.Paragraph className="description-text">{group.selected.display_summary || group.selected.summary}</Typography.Paragraph>}
        {Object.keys(group.selected.specs || {}).length > 0 && <Typography.Paragraph type="secondary">{shortSpecs(group.selected.specs)}</Typography.Paragraph>}
        {!!group.selected.images?.filter((image) => !image.is_defect).length && <div className="capture-existing-images" aria-label="已有通用图片">{group.selected.images.filter((image) => !image.is_defect).slice(0, 4).map((image, index) => <ImageThumbnail key={image.id} image={image} alt={`已有通用图片 ${index + 1}`} />)}</div>}
        {group.fixed && <Typography.Paragraph type="secondary">登记已经提交，重试仍使用这个 PN。请勿把本次照片改挂到其他零件。</Typography.Paragraph>}
        <Button type="primary" size="large" block icon={<CheckOutlined aria-hidden="true" />} disabled={confirmDisabled} loading={group.phase === "saving"} onClick={() => void confirm(group.id)}>{group.fixed ? "重试登记贴码照片" : "确认是这个 PN，保存贴码照片"}</Button>
      </Card>}
      {group.newPn && !group.fixed && <Card title="确认新建 PN" className="capture-pn-review"><Typography.Title level={2} className="pn-text">{group.newPn}</Typography.Title><Typography.Paragraph>没有找到这个完整 PN。请确认标签上的编号无误，再新建并保存贴码照片。</Typography.Paragraph><Button type="primary" size="large" block disabled={confirmDisabled} loading={group.phase === "saving"} onClick={() => void confirm(group.id)}>确认新建这个 PN 并保存照片</Button></Card>}
    </>}
  </section>;
}
