import { useEffect, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { Alert, App, Button, Card, Select, Space, Spin, Tag, Tooltip, Typography } from "antd";
import { ArrowDownOutlined, ArrowUpOutlined, CheckCircleFilled, CopyOutlined, DownloadOutlined, MinusCircleOutlined, ShoppingOutlined } from "@ant-design/icons";
import { claimDossier, downloadKit, getDossier, getSettings, reorderKitImages } from "../api";
import { useCurrentUser, useQuery } from "../api/useStore";
import { CHECKLIST_LABEL, DOSSIER_STATUS_LABEL, type Attachment, type BusinessSettings, type ChecklistKey, type CopyVersion, type Dossier, type KitVersion } from "../domain/types";
import { ClaimantChips, PageHeader, PriceRefCard, StageTag, StatusBadge, Thumb } from "../components/common";

// ---------- 局部工具 ----------
type Shipping = BusinessSettings["defaultShippingPolicy"];
const SHIPPING_OPTIONS: { value: Shipping; label: string }[] = [
  { value: "包邮", label: "包邮" },
  { value: "到付", label: "到付" },
  { value: "自定义", label: "自定义" },
];
const KIT_STATUS_LABEL: Record<KitVersion["status"], string> = { draft: "草稿", ready: "就绪", expired: "过期", superseded: "已替代" };
const KIT_STATUS_COLOR: Record<KitVersion["status"], string> = { draft: "default", ready: "green", expired: "red", superseded: "default" };
const CHECKLIST_KEYS: ChecklistKey[] = ["title", "description", "defects", "sensitive_words", "images_match"];

function fmtTime(iso: string): string {
  return iso.slice(0, 16).replace("T", " ");
}
function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}
function highlight(text: string, hits: string[]): ReactNode {
  const words = hits.filter(Boolean);
  if (!words.length) return text;
  const re = new RegExp(`(${words.map(escapeRegExp).join("|")})`, "g");
  return text.split(re).map((seg, i) => (words.includes(seg) ? <mark key={i}>{seg}</mark> : <span key={i}>{seg}</span>));
}
/** 当前准备包：ready 优先，其次 draft，否则最新一版。 */
function pickKit(d: Dossier): KitVersion | undefined {
  return d.kits.find((k) => k.status === "ready") ?? d.kits.find((k) => k.status === "draft") ?? [...d.kits].sort((a, b) => b.version - a.version)[0];
}

/** 一键复制的条目卡片 */
function CopyCard({ title, text, onCopy, extra, children }: { title: ReactNode; text: string; onCopy: (text: string, label: string) => void; extra?: ReactNode; children: ReactNode }) {
  const label = typeof title === "string" ? title : "内容";
  return (
    <Card
      size="small"
      title={title}
      extra={
        <Space size={8}>
          {extra}
          <Button size="small" icon={<CopyOutlined />} onClick={() => onCopy(text, label)} disabled={!text}>
            复制
          </Button>
        </Space>
      }
    >
      {children}
    </Card>
  );
}

export default function KitPasteViewPage() {
  const { dossierId = "" } = useParams<{ dossierId: string }>();
  const navigate = useNavigate();
  const { message } = App.useApp();
  const user = useCurrentUser();
  const { data: d, error } = useQuery(() => getDossier(dossierId), [dossierId]);
  const { data: settings } = useQuery(() => getSettings(), []);

  const [shipping, setShipping] = useState<Shipping | undefined>(undefined);
  useEffect(() => {
    if (settings && shipping === undefined) setShipping(settings.defaultShippingPolicy);
  }, [settings, shipping]);
  const [reordering, setReordering] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [claiming, setClaiming] = useState(false);

  const copyText = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text);
      message.success(`${label}已复制`);
    } catch (e) {
      message.error(`复制失败：${(e as Error).message}`);
    }
  };

  if (error) {
    return (
      <div className="page">
        <PageHeader title="上架准备包" />
        <Alert type="error" showIcon message={error} action={<Button onClick={() => navigate("/dossiers")}>返回档案列表</Button>} />
      </div>
    );
  }
  if (!d) {
    return (
      <div className="page">
        <PageHeader title="上架准备包" />
        <Spin />
      </div>
    );
  }

  const kit = pickKit(d);
  const copy: CopyVersion | undefined = kit ? d.copies.find((c) => c.copyId === kit.copyId) ?? d.copies[d.copies.length - 1] : d.copies[d.copies.length - 1];
  const hits = kit?.sensitiveHits.length ? kit.sensitiveHits : copy?.sensitiveHits ?? [];
  const attachmentById = new Map(d.attachments.map((a) => [a.fileId, a]));
  const images: Attachment[] = kit ? kit.imageFileIds.map((id) => attachmentById.get(id)).filter((a): a is Attachment => !!a) : [];
  const poster = kit?.posterFileId ? attachmentById.get(kit.posterFileId) : d.attachments.find((a) => a.kind === "poster");
  const bundle = kit?.reportBundleFileId ? attachmentById.get(kit.reportBundleFileId) : d.attachments.find((a) => a.kind === "report_bundle");
  const grade = d.inspection?.conditionGrade ?? "未检测";
  const shipFrom = settings?.shipFrom ?? "—";
  const alreadyClaimed = d.claims.some((c) => c.status === "active" && c.claimantUserId === user.userId);
  const claimable = (d.status === "ready" || d.status === "claimed") && !alreadyClaimed;

  const move = async (idx: number, dir: -1 | 1) => {
    if (!kit) return;
    const ids = [...kit.imageFileIds];
    const j = idx + dir;
    if (j < 0 || j >= ids.length) return;
    [ids[idx], ids[j]] = [ids[j], ids[idx]];
    setReordering(true);
    try {
      await reorderKitImages(dossierId, kit.kitVersionId, ids);
    } catch (e) {
      message.error((e as Error).message);
    } finally {
      setReordering(false);
    }
  };
  const doDownload = async () => {
    if (!kit) return;
    setDownloading(true);
    try {
      const { url } = await downloadKit(dossierId, kit.kitVersionId);
      message.success(`准备包 zip 已生成：${url}（下载留审计）`, 5);
    } catch (e) {
      message.error((e as Error).message);
    } finally {
      setDownloading(false);
    }
  };
  const doClaim = async () => {
    setClaiming(true);
    try {
      await claimDossier(dossierId);
      message.success("已登记领单：你来卖这件");
    } catch (e) {
      message.error((e as Error).message);
    } finally {
      setClaiming(false);
    }
  };

  const footer = (
    <Space style={{ marginTop: 16 }}>
      <Link to={`/dossiers/${dossierId}`}>
        <Button>返回档案详情</Button>
      </Link>
      <Link to={`/dossiers/${dossierId}/dressing`}>
        <Button>去打扮工作台</Button>
      </Link>
    </Space>
  );

  if (!kit || !copy) {
    return (
      <div className="page">
        <PageHeader title={`${d.dossierNo} · 上架准备包`} sub={<span>为闲鱼发布表单设计：逐项一键复制，图片与 PDF 打包下载<StageTag stage="M0" /></span>} extra={<StatusBadge status={d.status} />} />
        <Alert type="info" showIcon message="这件还没有准备包" description="先到打扮工作台生成一版草稿（文案 + 海报 + 报告合并 PDF），补全项齐后准备包自动就绪。" />
        {footer}
      </div>
    );
  }

  const titleLen = copy.title.length;
  const titleOver = titleLen > 30;

  return (
    <div className="page">
      <PageHeader
        title={`${d.dossierNo} · 上架准备包 v${kit.version}`}
        sub={
          <span>
            为闲鱼发布表单设计：逐项一键复制，图片与 PDF 打包下载
            <StageTag stage="M0" />
          </span>
        }
        extra={
          <Space wrap>
            <Tag color={KIT_STATUS_COLOR[kit.status]} style={{ marginRight: 0 }}>
              {KIT_STATUS_LABEL[kit.status]}
              {kit.status === "expired" && kit.expiredReason ? `：${kit.expiredReason}` : ""}
            </Tag>
            {kit.readyAt && <span className="muted" style={{ fontSize: 12 }}>就绪于 {fmtTime(kit.readyAt)}</span>}
            <StatusBadge status={d.status} />
          </Space>
        }
      />

      {d.status !== "ready" && d.status !== "claimed" && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message={`档案当前为「${DOSSIER_STATUS_LABEL[d.status]}」，准备包仅供查看`}
          description={d.status === "enrich" ? "补全项未齐或已失效；补齐后档案回到「可领」，准备包重新就绪。" : "已售出 / 终止 / 作废的档案不再上架。"}
        />
      )}
      {kit.status === "expired" && (
        <Alert type="error" showIcon style={{ marginBottom: 12 }} message={`准备包已过期${kit.expiredReason ? `：${kit.expiredReason}` : ""}`} description="请到打扮工作台重新生成一版。" />
      )}

      <div className="split">
        {/* 左列：逐项复制 */}
        <Space direction="vertical" size={12} style={{ width: "100%" }}>
          <CopyCard title="① 分类路径" text={copy.categoryPath} onCopy={copyText}>
            <span>{copy.categoryPath}</span>
          </CopyCard>

          <CopyCard
            title="② 标题"
            text={copy.title}
            onCopy={copyText}
            extra={
              <span style={{ fontSize: 12, color: titleOver ? "var(--c-danger)" : undefined }} className={titleOver ? undefined : "muted"}>
                {titleLen}/30{titleOver ? " 超长" : ""}
              </span>
            }
          >
            <Typography.Text strong style={{ fontSize: 15, color: titleOver ? "var(--c-danger)" : undefined }}>
              {highlight(copy.title, hits)}
            </Typography.Text>
          </CopyCard>

          <CopyCard
            title="③ 描述"
            text={copy.description}
            onCopy={copyText}
            extra={hits.length > 0 && <Tag color="warning" style={{ marginRight: 0 }}>敏感词 {hits.length}</Tag>}
          >
            <div className="copy-block">{highlight(copy.description, hits)}</div>
            {hits.length > 0 && (
              <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
                高亮处为敏感词命中（{hits.join("、")}），只提示不阻断；建议发布前改写。
              </div>
            )}
          </CopyCard>

          <CopyCard title="④ 关键词" text={copy.keywords.join(" ")} onCopy={copyText} extra={<span className="muted" style={{ fontSize: 12 }}>复制为空格分隔</span>}>
            <Space size={4} wrap>
              {copy.keywords.map((k) => (
                <Tag key={k} style={{ marginRight: 0 }}>
                  {k}
                </Tag>
              ))}
            </Space>
          </CopyCard>

          <Card size="small" title="⑤ 成色 / 运费 / 发货地 / 库存">
            <div style={{ display: "grid", gridTemplateColumns: "auto 1fr", gap: "8px 12px", alignItems: "center", fontSize: 13 }}>
              <span className="muted">成色</span>
              <Space size={8}>
                <Tag color="blue" style={{ marginRight: 0 }}>
                  {grade}
                </Tag>
                <Button size="small" type="link" onClick={() => copyText(grade, "成色")} style={{ padding: 0 }}>
                  复制
                </Button>
              </Space>
              <span className="muted">运费方式</span>
              <Space size={8}>
                <Select size="small" style={{ width: 120 }} value={shipping} options={SHIPPING_OPTIONS} onChange={(v: Shipping) => setShipping(v)} placeholder="选择" />
                <span className="muted" style={{ fontSize: 12 }}>默认来自系统设置</span>
              </Space>
              <span className="muted">发货地</span>
              <Space size={8}>
                <span>{shipFrom}</span>
                <Button size="small" type="link" onClick={() => copyText(shipFrom, "发货地")} style={{ padding: 0 }} disabled={!settings}>
                  复制
                </Button>
              </Space>
              <span className="muted">库存</span>
              <span>
                固定 <b>1</b> <span className="muted">（一件一链接）</span>
              </span>
            </div>
          </Card>

          <CopyCard title="⑥ 对外来源摘要" text={kit.sourceEvidencePublic} onCopy={copyText} extra={<span className="muted" style={{ fontSize: 12 }}>不含项目 / 客户 / 人员</span>}>
            <div className="copy-block">{kit.sourceEvidencePublic}</div>
          </CopyCard>
        </Space>

        {/* 右列：图片 / 海报 / PDF / 参考价 / 勾选 / 动作 */}
        <Space direction="vertical" size={12} style={{ width: "100%" }}>
          <Card size="small" title="① 图片（有序）" extra={<span className={images.length > 9 ? undefined : "muted"} style={{ fontSize: 12, color: images.length > 9 ? "var(--c-danger)" : undefined }}>{images.length}/9</span>}>
            {images.length === 0 ? (
              <span className="muted">准备包里还没有图片；请先上传主图 / 细节图</span>
            ) : (
              <Space direction="vertical" size={8} style={{ width: "100%" }}>
                {images.map((a, i) => (
                  <div key={a.fileId} style={{ display: "flex", alignItems: "center", gap: 12 }}>
                    <div style={{ width: 72, flex: "0 0 72px" }}>
                      <Thumb a={a} />
                    </div>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <Space size={6} wrap>
                        <span className="mono" style={{ fontWeight: 600 }}>{String(i + 1).padStart(2, "0")}</span>
                        {i === 0 && (
                          <Tag color="blue" style={{ marginRight: 0 }}>
                            主图 1:1 750×750
                          </Tag>
                        )}
                      </Space>
                      <div className="muted mono" style={{ fontSize: 12, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {a.fileName}
                      </div>
                    </div>
                    <Space size={4}>
                      <Tooltip title="上移">
                        <Button size="small" icon={<ArrowUpOutlined />} disabled={i === 0 || reordering} onClick={() => move(i, -1)} />
                      </Tooltip>
                      <Tooltip title="下移">
                        <Button size="small" icon={<ArrowDownOutlined />} disabled={i === images.length - 1 || reordering} onClick={() => move(i, 1)} />
                      </Tooltip>
                    </Space>
                  </div>
                ))}
              </Space>
            )}
          </Card>

          <div className="split">
            <Card size="small" title="② 海报">
              {poster ? (
                <div style={{ width: 120 }}>
                  <Thumb a={poster} />
                </div>
              ) : (
                <span className="muted">未生成</span>
              )}
            </Card>
            <Card size="small" title="③ 检测报告合并 PDF">
              {bundle ? (
                <div style={{ width: 120 }}>
                  <Thumb a={bundle} />
                </div>
              ) : (
                <span className="muted">未生成</span>
              )}
            </Card>
          </div>

          <div>
            <PriceRefCard ref={d.priceRef} canSeeCost={user.dataCost} compact />
            <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
              参考价只对内可见，不进准备包。
            </div>
          </div>

          <Card size="small" title="⑤ 五项质量勾选（已审 / 未审徽标）">
            <Space size={6} wrap>
              {CHECKLIST_KEYS.map((k) => {
                const mark = kit.checklist[k];
                return (
                  <Tooltip key={k} title={mark ? `${mark.checkedBy} · ${fmtTime(mark.at)}` : "未审"}>
                    <Tag icon={mark ? <CheckCircleFilled /> : <MinusCircleOutlined />} color={mark ? "success" : "default"} style={{ marginRight: 0 }}>
                      {CHECKLIST_LABEL[k]} · {mark ? "已审" : "未审"}
                    </Tag>
                  </Tooltip>
                );
              })}
            </Space>
          </Card>

          <Card size="small" title="⑥ 下载 / ⑦ 领单">
            <Space direction="vertical" size={10} style={{ width: "100%" }}>
              <Space wrap>
                <Button icon={<DownloadOutlined />} onClick={doDownload} loading={downloading}>
                  下载准备包 zip
                </Button>
                <span className="muted" style={{ fontSize: 12 }}>copy.txt + images + poster + report.pdf + price_ref.md；下载留审计</span>
              </Space>
              <Space wrap>
                <Button type="primary" icon={<ShoppingOutlined />} onClick={doClaim} loading={claiming} disabled={!claimable}>
                  {alreadyClaimed ? "你已领取" : "我来卖"}
                </Button>
                <ClaimantChips claims={d.claims} size="small" />
              </Space>
              {!claimable && !alreadyClaimed && <span className="muted" style={{ fontSize: 12 }}>只有「可领 / 已领」状态的档案可以认领</span>}
            </Space>
          </Card>
        </Space>
      </div>

      {footer}
    </div>
  );
}
