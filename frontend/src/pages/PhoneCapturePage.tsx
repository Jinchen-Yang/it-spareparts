import { useRef, useState } from "react";
import { Alert, Button, Card, Input, Space, Spin, Tag, Typography } from "antd";
import { CameraOutlined, CheckOutlined, ReloadOutlined, UploadOutlined } from "@ant-design/icons";
import { Link } from "react-router-dom";
import ImageThumbnail from "../components/ImageThumbnail";
import ImageUploader from "../components/ImageUploader";
import { categoryLabel, shortSpecs } from "../components/productValues";
import { compressPhonePhoto } from "../capture/compressPhonePhoto";
import { usePhoneCapture } from "../capture/usePhoneCapture";
import { UploadBoundary, useUploads } from "../uploads/GlobalUploadProvider";

export default function PhoneCapturePage() {
  return <UploadBoundary><PhoneCaptureContent /></UploadBoundary>;
}
function PhoneCaptureContent() {
  const { queue } = useUploads();
  const capture = usePhoneCapture({ acquireUploadSlot: (signal) => queue ? queue.acquireUploadSlot(signal) : Promise.reject(new Error("上传队列正在准备，请重试。")) });
  const [manualPn, setManualPn] = useState("");
  const [appendBusy, setAppendBusy] = useState(false);
  const [appendCount, setAppendCount] = useState(0);
  const cameraInput = useRef<HTMLInputElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const phaseText = { start: "", preparing: "正在处理贴码照片…", uploading: "正在上传贴码照片…", recognizing: "正在识别 PN，可稍后点选候选…", review: "", saving: "正在登记贴码照片…", complete: "" }[capture.phase];
  const seenPnIds = new Set<string>();
  const existingCandidates = capture.candidates.filter((candidate) => {
    const id = candidate.pn?.id;
    if (!id || seenPnIds.has(id)) return false;
    seenPnIds.add(id); return true;
  }).slice(0, 5);
  const newCandidates = capture.candidates.filter((candidate) => !candidate.pn);

  function takeAnotherPn() {
    capture.reset(); setManualPn(""); setAppendCount(0);
    cameraInput.current?.click();
  }

  const inputs = <>
    <input ref={cameraInput} type="file" accept="image/*" capture="environment" aria-label="拍摄贴码照片" hidden disabled={capture.busy || appendBusy} onChange={(event) => { const file = event.currentTarget.files?.[0]; event.currentTarget.value = ""; if (file) { setManualPn(""); setAppendCount(0); void capture.choosePhoto(file); } }} />
    <input ref={fileInput} type="file" accept="image/*" aria-label="选择贴码照片" hidden disabled={capture.busy || appendBusy} onChange={(event) => { const file = event.currentTarget.files?.[0]; event.currentTarget.value = ""; if (file) { setManualPn(""); setAppendCount(0); void capture.choosePhoto(file); } }} />
  </>;

  return <div className="phone-capture-page">
    <div className="page-header"><div><h1>拍照建档</h1><div className="sub">先拍清楚贴码面，确认 PN 后再连续拍其他面。</div></div></div>
    {inputs}
    {capture.error && <Alert type="error" showIcon message={capture.error} className="form-alert" />}
    {capture.notice && <Alert type="info" showIcon message={capture.notice} className="form-alert" />}
    {capture.phase === "complete" && capture.selected ? <>
      <Card title="正在拍摄这个 PN" className="capture-current-pn"><Typography.Title level={2} className="pn-text">{capture.selected.pn_display}</Typography.Title><Typography.Paragraph>{[capture.selected.brand, categoryLabel(capture.selected.category_major), categoryLabel(capture.selected.category_minor)].filter(Boolean).join(" · ") || "产品资料待补全"}</Typography.Paragraph><Link to={`/pn/${capture.selected.id}`}>查看 PN 图集</Link></Card>
      <Card title="继续拍其他面" className="capture-next-card"><Typography.Paragraph type="secondary">正面、背面、接口等照片都会追加到上方 PN。切换零件前请点「拍另一个 PN」。</Typography.Paragraph>
        <ImageUploader key={capture.selected.id} pnId={capture.selected.id} pn={capture.selected} source="phone" prepareFile={compressPhonePhoto} camera onBusyChange={setAppendBusy} onRegistered={() => setAppendCount((value) => value + 1)} />
        {!!appendCount && <Typography.Paragraph className="capture-count" aria-live="polite">已完成 {appendCount} 次追加。</Typography.Paragraph>}
      </Card>
      <Button size="large" block disabled={appendBusy} onClick={takeAnotherPn}>拍另一个 PN</Button>
    </> : <>
      <Card>
        {capture.previewUrl && <img src={capture.previewUrl} alt="本次贴码照片" className="capture-label-preview" />}
        {capture.phase === "start" && <div className="capture-start"><CameraOutlined aria-hidden="true" /><Typography.Title level={2}>拍清楚 PN 标签</Typography.Title><Typography.Paragraph type="secondary">让标签尽量占满画面，避开反光。拍摄的照片会在确认 PN 后一起存入图集。</Typography.Paragraph></div>}
        {capture.busy && <div className="capture-busy" role="status"><Spin /><span>{capture.lookingUp ? "正在读取 PN 资料…" : phaseText}</span></div>}
        {capture.phase === "recognizing" && <Button size="large" block onClick={capture.skipRecognition}>跳过识别，手动输入 PN</Button>}
        {!capture.fixed && <div className="capture-photo-actions"><Button type="primary" size="large" block icon={<CameraOutlined aria-hidden="true" />} disabled={capture.busy} onClick={() => cameraInput.current?.click()}>{capture.hasPhoto ? "重拍贴码面" : "拍贴码面"}</Button><Button size="large" block icon={<UploadOutlined aria-hidden="true" />} disabled={capture.busy} onClick={() => fileInput.current?.click()}>从相册选择</Button></div>}
        {!capture.busy && capture.hasPhoto && !capture.ticketReady && <Button size="large" block type="primary" className="capture-retry" icon={<ReloadOutlined aria-hidden="true" />} onClick={() => void capture.retryUpload()}>{capture.fixed ? "重新上传并登记到已确认 PN" : "重新上传贴码照并识别"}</Button>}
        {capture.phase === "review" && capture.ticketReady && !capture.fixed && <Button size="large" block className="capture-retry" onClick={() => void capture.retryRecognition()}>重新识别这张照片</Button>}
      </Card>
      {capture.phase === "review" && !capture.fixed && <Card title="确认照片上的 PN" className="capture-review">
        <section className="capture-candidate-group" aria-labelledby="capture-existing-heading">
          <Typography.Title level={4} id="capture-existing-heading">可能对应的已有 PN</Typography.Title>
          {existingCandidates.length ? <ul className="capture-candidates" aria-label="可能对应的已有 PN">{existingCandidates.map((candidate) => candidate.pn && <li key={`known:${candidate.pn.id}`}>
            <Button block size="large" disabled={capture.busy} onClick={() => void capture.chooseCandidate(candidate)}><span className="pn-text">{candidate.pn.pn_display}</span><Tag color="green" className="capture-candidate-existing">已有资料</Tag></Button>
            {candidate.match_type === "similar" && <Typography.Paragraph className="capture-match-note">识别原值：<span className="pn-text">{candidate.raw_pn}</span> · 近似匹配，请核对</Typography.Paragraph>}
            {candidate.pn.brand && <Typography.Text type="secondary">{candidate.pn.brand} {categoryLabel(candidate.pn.category_major)}</Typography.Text>}
          </li>)}</ul> : <Typography.Paragraph type="secondary">暂无已有 PN 候选，可核对下方识别值或手动输入。</Typography.Paragraph>}
        </section>
        {!!newCandidates.length && <section className="capture-candidate-group" aria-labelledby="capture-new-heading">
          <Typography.Title level={4} id="capture-new-heading">可能的新 PN</Typography.Title>
          <ul className="capture-candidates" aria-label="可能的新 PN">{newCandidates.map((candidate) => <li key={`new:${candidate.pn_norm}`}>
            <Button block size="large" disabled={capture.busy} onClick={() => void capture.chooseCandidate(candidate)}><span className="pn-text">{candidate.raw_pn}</span><Tag color="blue" className="capture-candidate-new">待确认新 PN</Tag></Button>
          </li>)}</ul>
        </section>}
        <Typography.Paragraph type="secondary">候选不对或未识别到时，输入标签上的完整 PN。请核对字符后再确认。</Typography.Paragraph>
        <Input.Search size="large" aria-label="手动输入 PN" placeholder="输入完整 PN" maxLength={256} value={manualPn} disabled={capture.busy && !capture.lookingUp} onChange={(event) => { setManualPn(event.target.value); capture.clearSelection(); }} onSearch={() => void capture.lookup(manualPn)} enterButton="查找" />
      </Card>}
      {capture.selected && <Card title={capture.fixed ? "已固定本次归档 PN" : "核对已有 PN"} className="capture-pn-review">
        <div className="capture-pn-identity"><div className="capture-pn-thumbnail"><ImageThumbnail image={capture.selected.main_image} alt={`${capture.selected.pn_display} 已有图片`} emptyLabel={capture.selected.has_image ? "暂无通用图" : "暂无图片"} /></div><div><Typography.Title level={2} className="pn-text">{capture.selected.pn_display}</Typography.Title><Typography.Paragraph>{[capture.selected.brand, categoryLabel(capture.selected.category_major), categoryLabel(capture.selected.category_minor)].filter(Boolean).join(" · ") || "品牌和品类待补全"}</Typography.Paragraph></div></div>
        {(capture.selected.display_summary || capture.selected.summary) && <Typography.Paragraph className="description-text">{capture.selected.display_summary || capture.selected.summary}</Typography.Paragraph>}
        {Object.keys(capture.selected.specs || {}).length > 0 && <Typography.Paragraph type="secondary">{shortSpecs(capture.selected.specs)}</Typography.Paragraph>}
        {!!capture.selected.images?.filter((image) => !image.is_defect).length && <div className="capture-existing-images" aria-label="已有通用图片">{capture.selected.images.filter((image) => !image.is_defect).slice(0, 4).map((image, index) => <ImageThumbnail key={image.id} image={image} alt={`已有通用图片 ${index + 1}`} />)}</div>}
        {capture.fixed && <Typography.Paragraph type="secondary">登记已经提交，重试仍使用这个 PN。请勿把本次照片改挂到其他零件。</Typography.Paragraph>}
        <Button type="primary" size="large" block icon={<CheckOutlined aria-hidden="true" />} disabled={capture.busy || !capture.ticketReady} loading={capture.phase === "saving"} onClick={() => void capture.confirm()}>{capture.fixed ? "重试登记贴码照片" : "确认是这个 PN，保存贴码照片"}</Button>
      </Card>}
      {capture.newPn && !capture.fixed && <Card title="确认新建 PN" className="capture-pn-review"><Typography.Title level={2} className="pn-text">{capture.newPn}</Typography.Title><Typography.Paragraph>没有找到这个完整 PN。请确认标签上的编号无误，再新建并保存贴码照片。</Typography.Paragraph><Button type="primary" size="large" block disabled={capture.busy || !capture.ticketReady} loading={capture.phase === "saving"} onClick={() => void capture.confirm()}>确认新建这个 PN 并保存照片</Button></Card>}
      {capture.fixed && !capture.busy && <Button className="capture-restart" size="large" block onClick={takeAnotherPn}>{capture.hasPhoto ? "开始拍另一个 PN" : "重新拍照建档"}</Button>}
      <Typography.Paragraph className="capture-local-note" type="secondary">未完成的贴码照片仅保留在本页。离开后需重拍或重新选择，已经完成的图片会保留。</Typography.Paragraph>
    </>}
  </div>;
}
