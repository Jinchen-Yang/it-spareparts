import { useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Empty, Radio, Spin, Typography } from "antd";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { getPn, type Pn } from "../api";
import { exportableImages } from "../uploads/exportSelection";
import { shopUrl } from "../deployment";

export default function OriginalPhotosPage() {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const canonicalQuery = useRef(params.toString()); canonicalQuery.current = params.toString();
  const grade = params.get("grade") === "bad" ? "bad" : "good";
  const [pn, setPn] = useState<Pn | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [failed, setFailed] = useState<string[]>([]);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError(null); setPn(null); setFailed([]);
    getPn(id, controller.signal).then((value) => {
      if (controller.signal.aborted) return;
      if (value.id !== id) { navigate(`/m/pn/${encodeURIComponent(value.id)}/photos${canonicalQuery.current ? `?${canonicalQuery.current}` : ""}`, { replace: true }); return; }
      setPn(value);
    }).catch((reason) => { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "读取原图失败"); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [id, attempt, navigate]);
  const images = exportableImages(pn?.images || [], grade);
  return <section className="original-photos-page"><Link className="back-link" to={`/m/pn/${id}?grade=${grade}`}>返回 PN 详情</Link><div className="page-header"><div><h1 className="pn-text">{pn?.pn_display || "PN 原图"}</h1><p className="sub">长按图片保存到手机。这些是原图，不含导出水印；ZIP 下载请返回详情。</p></div></div>
    <Radio.Group size="large" aria-label="原图好坏件视图" value={grade} onChange={(event) => setParams({ grade: event.target.value })}><Radio.Button value="good">好件原图</Radio.Button><Radio.Button value="bad">坏件原图</Radio.Button></Radio.Group>
    <Button className="original-refresh" onClick={() => setAttempt((value) => value + 1)}>刷新图片链接</Button>
    {error && <Alert className="form-alert" type="error" message={error} />}{loading && <div className="loading-panel"><Spin /><span>正在加载图片…</span></div>}
    {!loading && pn && (images.length ? <ul className="original-photo-list">{images.map((image, index) => <li key={image.id}><Card title={`${image.filename || `图片 ${index + 1}`}${image.is_defect ? " · 瑕疵图" : ""}`} extra={<a href={shopUrl(image.url)} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer" aria-label={`单独打开图片 ${index + 1}`}>打开原图</a>}>{failed.includes(image.id) ? <Alert type="warning" message="图片链接可能已过期，请刷新图片链接后重试。" /> : <img src={shopUrl(image.url)} alt={`${pn.pn_display} ${grade === "bad" ? "坏件" : "好件"}原图 ${index + 1}`} loading="lazy" referrerPolicy="no-referrer" crossOrigin="anonymous" onError={() => setFailed((values) => [...values, image.id])} />}</Card></li>)}</ul> : <Empty description="这个视图暂无原图" />)}
    <Typography.Paragraph type="secondary">下载操作由手机浏览器处理；不支持长按保存时，可返回详情下载 ZIP。</Typography.Paragraph>
  </section>;
}
