import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { Alert, App, Button, Card, Checkbox, Empty, Form, Input, List, Modal, Select, Space, Spin, Switch, Tag, Typography } from "antd";
import { LinkOutlined, ReloadOutlined, RocketOutlined, ThunderboltOutlined } from "@ant-design/icons";
import { getDossier, listDossiers, refreshPriceRef, runDressing, saveCopy, toggleChecklist } from "../api";
import { useCurrentUser, useQuery } from "../api/useStore";
import { CHECKLIST_LABEL, completenessOf, type ChecklistKey, type CopyVersion, type Dossier, type KitVersion, type WebSource } from "../domain/types";
import { CompletenessTags, IdentityText, PageHeader, PriceRefCard, StageTag, StatusBadge, Thumb } from "../components/common";

// ---------- 局部工具 ----------
const GEN_LABEL: Record<CopyVersion["generatedBy"], string> = { llm: "LLM", template: "模板", manual: "人工" };
const GEN_COLOR: Record<CopyVersion["generatedBy"], string> = { llm: "purple", template: "default", manual: "blue" };
const USED_FOR_LABEL: Record<WebSource["usedFor"], string> = { spec: "规格", name: "产品名", compat: "兼容", wording: "用语", price_candidate: "价格候选" };
const USED_FOR_COLOR: Record<WebSource["usedFor"], string> = { spec: "geekblue", name: "cyan", compat: "green", wording: "gold", price_candidate: "volcano" };
const KIT_STATUS_LABEL: Record<KitVersion["status"], string> = { draft: "草稿", ready: "就绪", expired: "过期", superseded: "已替代" };
const CHECKLIST_KEYS: ChecklistKey[] = ["title", "description", "defects", "sensitive_words", "images_match"];

function fmtTime(iso: string): string {
  return iso.slice(0, 16).replace("T", " ");
}
function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}
/** 把敏感词命中用 <mark> 高亮（只提示，不阻断）。 */
function highlight(text: string, hits: string[]): ReactNode {
  const words = hits.filter(Boolean);
  if (!words.length) return text;
  const re = new RegExp(`(${words.map(escapeRegExp).join("|")})`, "g");
  return text.split(re).map((seg, i) => (words.includes(seg) ? <mark key={i}>{seg}</mark> : <span key={i}>{seg}</span>));
}
function currentKitOf(d: Dossier): KitVersion | undefined {
  return d.kits.find((k) => k.status === "ready" || k.status === "draft");
}

// ---------- 无参数：左侧选件 ----------
function PickerView() {
  const navigate = useNavigate();
  const { data, loading, error } = useQuery(() => listDossiers({ status: ["enrich", "ready", "claimed"] }), []);
  return (
    <div className="page">
      <PageHeader
        title="打扮工作台"
        sub={
          <span>
            左看自动草稿（模板 / LLM 文案 + 联网补全 + 海报 + 合并 PDF），右侧可改可换版；敏感词只高亮不阻断
            <StageTag stage="M0" />
          </span>
        }
      />
      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}
      <div style={{ display: "grid", gridTemplateColumns: "300px 1fr", gap: 16 }}>
        <Card size="small" title={`待打扮档案${data ? `（${data.length}）` : ""}`} styles={{ body: { padding: 0, maxHeight: "70vh", overflow: "auto" } }}>
          <List
            loading={loading}
            dataSource={data ?? []}
            renderItem={(d) => (
              <List.Item style={{ cursor: "pointer", padding: "10px 12px", display: "block" }} onClick={() => navigate(`/dossiers/${d.dossierId}/dressing`)}>
                <Space direction="vertical" size={4} style={{ width: "100%" }}>
                  <Space size={8} wrap>
                    <span className="mono" style={{ fontWeight: 600 }}>{d.dossierNo}</span>
                    <StatusBadge status={d.status} />
                  </Space>
                  <IdentityText d={d} />
                  <span className="muted" style={{ fontSize: 12 }}>
                    PN <span className="mono">{d.pnStd}</span>
                    {d.part ? ` · ${d.part.brand}` : ""}
                  </span>
                  <CompletenessTags d={d} />
                  <span className="muted" style={{ fontSize: 12 }}>文案 {d.copies.length} 版</span>
                </Space>
              </List.Item>
            )}
          />
        </Card>
        <Card style={{ minHeight: 360, display: "flex", alignItems: "center", justifyContent: "center" }}>
          <Empty description="选一件开始打扮" />
        </Card>
      </div>
    </div>
  );
}

// ---------- 有参数：工作台 ----------
function BenchView({ dossierId }: { dossierId: string }) {
  const navigate = useNavigate();
  const { message } = App.useApp();
  const user = useCurrentUser();
  const { data: d, loading, error } = useQuery(() => getDossier(dossierId), [dossierId]);

  const latest = d?.copies[d.copies.length - 1];
  const [viewCopyId, setViewCopyId] = useState<string | undefined>(undefined);
  const viewing = useMemo(() => (d ? d.copies.find((c) => c.copyId === viewCopyId) ?? latest : undefined), [d, viewCopyId, latest]);

  // 编辑区（基于最新版）
  const [title, setTitle] = useState("");
  const [desc, setDesc] = useState("");
  const [keywords, setKeywords] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    if (latest) {
      setTitle(latest.title);
      setDesc(latest.description);
      setKeywords(latest.keywords);
      setViewCopyId(undefined);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [latest?.copyId]);

  // 生成草稿 Modal 与其他写操作状态
  const [genOpen, setGenOpen] = useState(false);
  const [useLlm, setUseLlm] = useState(true);
  const [webEnrich, setWebEnrich] = useState(true);
  const [running, setRunning] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [togglingKey, setTogglingKey] = useState<ChecklistKey | null>(null);

  if (error) {
    return (
      <div className="page">
        <PageHeader title="打扮工作台" />
        <Alert type="error" showIcon message={error} action={<Button onClick={() => navigate("/dressing")}>返回列表</Button>} />
      </div>
    );
  }
  if (!d) {
    return (
      <div className="page">
        <PageHeader title="打扮工作台" />
        <Spin />
      </div>
    );
  }

  const comp = completenessOf(d);
  const missing: string[] = [];
  if (!comp.part) missing.push("型号快照");
  if (!comp.mainImage) missing.push("主图");
  if (!comp.inspection) missing.push("检测记录");
  const kit = currentKitOf(d);
  const hits = viewing?.sensitiveHits ?? [];

  const doRun = async () => {
    setRunning(true);
    try {
      await runDressing(dossierId, { useLlm, webEnrich });
      message.success("已生成新一版草稿（旧版本保留）");
      setGenOpen(false);
    } catch (e) {
      message.error((e as Error).message);
    } finally {
      setRunning(false);
    }
  };
  const doRefresh = async () => {
    setRefreshing(true);
    try {
      await refreshPriceRef(dossierId);
      message.success("参考价快照已刷新");
    } catch (e) {
      message.error((e as Error).message);
    } finally {
      setRefreshing(false);
    }
  };
  const doSave = async () => {
    if (!title.trim()) {
      message.warning("标题不能为空");
      return;
    }
    setSaving(true);
    try {
      await saveCopy(dossierId, { title: title.trim(), description: desc, keywords });
      message.success("已保存为新版本");
    } catch (e) {
      message.error((e as Error).message);
    } finally {
      setSaving(false);
    }
  };
  const doToggle = async (key: ChecklistKey) => {
    if (!kit) return;
    setTogglingKey(key);
    try {
      await toggleChecklist(dossierId, kit.kitVersionId, key);
    } catch (e) {
      message.error((e as Error).message);
    } finally {
      setTogglingKey(null);
    }
  };
  const loadIntoEditor = (c: CopyVersion) => {
    setTitle(c.title);
    setDesc(c.description);
    setKeywords(c.keywords);
    message.info(`已把 v${c.version} 内容载入编辑区，保存后成为新版本`);
  };

  return (
    <div className="page">
      <PageHeader
        title={`打扮工作台 · ${d.dossierNo}`}
        sub={
          <Space size={12} wrap>
            <IdentityText d={d} />
            <span>
              PN <span className="mono">{d.pnStd}</span>
              {d.part ? ` · ${d.part.brand} · ${d.part.description}` : <span className="muted"> · 型号未解析</span>}
            </span>
            <span>成色 {d.inspection ? d.inspection.conditionGrade : <span className="muted">未检测</span>}</span>
            <StatusBadge status={d.status} />
            <CompletenessTags d={d} />
            <StageTag stage="M0" />
          </Space>
        }
        extra={
          <Space wrap>
            <Button type="primary" icon={<ThunderboltOutlined />} onClick={() => setGenOpen(true)} loading={running}>
              {d.copies.length ? "重新生成草稿" : "生成草稿"}
            </Button>
            <Button icon={<ReloadOutlined />} onClick={doRefresh} loading={refreshing}>
              刷新参考价
            </Button>
            <Button icon={<RocketOutlined />} onClick={() => navigate(`/dossiers/${dossierId}/kit`)}>
              去准备包
            </Button>
            <Button type="link" onClick={() => navigate("/dressing")}>
              换一件
            </Button>
          </Space>
        }
      />

      {missing.length > 0 && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message={`补全项缺失：${missing.join("、")}，准备包不会就绪`}
          description="可以先生成 / 修改文案草稿；补全项齐后档案自动变为「可领」。"
        />
      )}
      {loading && <Spin size="small" style={{ marginBottom: 8 }} />}

      <div className="split">
        {/* 左：当前草稿 */}
        <Card
          size="small"
          title={
            <Space size={8} wrap>
              <span>当前草稿</span>
              {viewing && (
                <>
                  <Tag color={GEN_COLOR[viewing.generatedBy]} style={{ marginRight: 0 }}>
                    {GEN_LABEL[viewing.generatedBy]}
                  </Tag>
                  <Tag style={{ marginRight: 0 }}>v{viewing.version}</Tag>
                  {viewing.llmModel && (
                    <Tag color="purple" style={{ marginRight: 0 }}>
                      {viewing.llmModel}
                    </Tag>
                  )}
                  <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>
                    {viewing.createdBy} · {fmtTime(viewing.createdAt)}
                  </span>
                </>
              )}
            </Space>
          }
          extra={
            d.copies.length > 0 && (
              <Select
                size="small"
                style={{ width: 230 }}
                value={viewing?.copyId}
                onChange={(v: string) => setViewCopyId(v)}
                options={[...d.copies].reverse().map((c) => ({ value: c.copyId, label: `v${c.version} ${GEN_LABEL[c.generatedBy]} · ${fmtTime(c.createdAt)}` }))}
              />
            )
          }
        >
          {!viewing ? (
            <Empty description="还没有文案草稿，点「生成草稿」或直接在右侧手工填写" />
          ) : (
            <Space direction="vertical" size={12} style={{ width: "100%" }}>
              {viewing.copyId !== latest?.copyId && (
                <Alert
                  type="info"
                  showIcon
                  message={`正在查看历史版本 v${viewing.version}（只读）`}
                  action={
                    <Button size="small" onClick={() => loadIntoEditor(viewing)}>
                      载入编辑区
                    </Button>
                  }
                />
              )}
              <div>
                <div className="muted" style={{ fontSize: 12 }}>
                  标题 <span style={viewing.title.length > 30 ? { color: "var(--c-danger)" } : undefined}>{viewing.title.length}/30</span>
                </div>
                <Typography.Text strong style={{ fontSize: 15 }}>
                  {highlight(viewing.title, hits)}
                </Typography.Text>
              </div>
              <div>
                <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>
                  描述
                </div>
                <div className="copy-block">{highlight(viewing.description, hits)}</div>
              </div>
              <div>
                <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>
                  关键词
                </div>
                <Space size={4} wrap>
                  {viewing.keywords.map((k) => (
                    <Tag key={k} style={{ marginRight: 0 }}>
                      {k}
                    </Tag>
                  ))}
                </Space>
              </div>
              <div>
                <span className="muted" style={{ fontSize: 12 }}>
                  分类路径{" "}
                </span>
                <span>{viewing.categoryPath}</span>
              </div>
              <div>
                <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>
                  联网补全来源（{viewing.webSources.length}）
                </div>
                {viewing.webSources.length === 0 ? (
                  <span className="muted">未联网或未配置</span>
                ) : (
                  <List
                    size="small"
                    dataSource={viewing.webSources}
                    renderItem={(s) => (
                      <List.Item style={{ padding: "6px 0", display: "block" }}>
                        <Space size={6} wrap>
                          <Tag color={USED_FOR_COLOR[s.usedFor]} style={{ marginRight: 0 }}>
                            {USED_FOR_LABEL[s.usedFor]}
                          </Tag>
                          <a href={s.url} target="_blank" rel="noreferrer" className="mono" style={{ wordBreak: "break-all" }}>
                            <LinkOutlined /> {s.url}
                          </a>
                        </Space>
                        <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
                          {s.excerpt}
                        </div>
                      </List.Item>
                    )}
                  />
                )}
              </div>
            </Space>
          )}
        </Card>

        {/* 右：编辑区 + 质量勾选 */}
        <Space direction="vertical" size={16} style={{ width: "100%" }}>
          <Card size="small" title="人工修改（基于最新版）" extra={<span className="muted" style={{ fontSize: 12 }}>人工修改会生成新版本，旧版本保留</span>}>
            <Form layout="vertical">
              <Form.Item label="标题" extra="≤30 字；前 10 字放搜索词">
                <Input value={title} maxLength={30} showCount onChange={(e) => setTitle(e.target.value)} placeholder="成色 + 品牌 + 型号/PN + 规格" />
              </Form.Item>
              <Form.Item label="描述" extra="固定段落：主体信息 / 成色定义 / 版本配置 / 来源渠道 / 配件清单 / 关键参数 / 已知异常 / 交付方式">
                <Input.TextArea rows={14} value={desc} onChange={(e) => setDesc(e.target.value)} />
              </Form.Item>
              <Form.Item label="关键词" extra="≤10 个">
                <Select mode="tags" value={keywords} onChange={(v: string[]) => setKeywords(v.slice(0, 10))} tokenSeparators={[",", " ", "，"]} placeholder="回车添加" />
              </Form.Item>
              <Button type="primary" onClick={doSave} loading={saving}>
                保存为新版本
              </Button>
            </Form>
          </Card>

          <Card
            size="small"
            title="五项质量勾选（徽标，默认不是可领前提）"
            extra={
              kit && (
                <Tag style={{ marginRight: 0 }}>
                  准备包 v{kit.version} · {KIT_STATUS_LABEL[kit.status]}
                </Tag>
              )
            }
          >
            {!kit ? (
              <span className="muted">尚无草稿 / 就绪状态的准备包；生成草稿后可勾选</span>
            ) : (
              <Space direction="vertical" size={6} style={{ width: "100%" }}>
                {CHECKLIST_KEYS.map((k) => {
                  const mark = kit.checklist[k];
                  return (
                    <div key={k} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                      <Checkbox checked={!!mark} disabled={togglingKey === k} onChange={() => doToggle(k)}>
                        {CHECKLIST_LABEL[k]}
                      </Checkbox>
                      {mark ? (
                        <span className="muted" style={{ fontSize: 12 }}>
                          {mark.checkedBy} · {fmtTime(mark.at)}
                        </span>
                      ) : (
                        <Tag style={{ marginRight: 0 }}>未审</Tag>
                      )}
                    </div>
                  );
                })}
              </Space>
            )}
            {hits.length > 0 && (
              <Alert type="warning" showIcon style={{ marginTop: 12 }} message={`敏感词命中：${hits.join("、")}`} description="只高亮提示，不阻断就绪。建议改写后保存为新版本。" />
            )}
          </Card>
        </Space>
      </div>

      {/* 底部：参考价 + 附件 */}
      <div className="split" style={{ marginTop: 16 }}>
        <PriceRefCard ref={d.priceRef} canSeeCost={user.dataCost} />
        <Card size="small" title={`附件（${d.attachments.length}）`} extra={<span className="muted" style={{ fontSize: 12 }}>海报与报告合并 PDF 由打扮自动产出</span>}>
          {d.attachments.length === 0 ? (
            <span className="muted">暂无附件；主图在「上传与收件箱」或档案详情上传</span>
          ) : (
            <div className="thumb-grid">
              {[...d.attachments.filter((a) => a.kind === "poster" || a.kind === "report_bundle"), ...d.attachments.filter((a) => a.kind !== "poster" && a.kind !== "report_bundle")].map((a) => (
                <Thumb key={a.fileId} a={a} />
              ))}
            </div>
          )}
        </Card>
      </div>

      <Modal title={d.copies.length ? "重新生成草稿" : "生成草稿"} open={genOpen} onCancel={() => setGenOpen(false)} onOk={doRun} okText="开始生成" confirmLoading={running}>
        <Space direction="vertical" size={12} style={{ width: "100%", marginTop: 8 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span>
              使用 LLM 文案 <span className="muted" style={{ fontSize: 12 }}>（未配置 key 自动降级为模板）</span>
            </span>
            <Switch checked={useLlm} onChange={setUseLlm} />
          </div>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span>
              联网补全 <span className="muted" style={{ fontSize: 12 }}>（规格 / 产品名 / 兼容 / 用语，带来源 URL）</span>
            </span>
            <Switch checked={webEnrich} onChange={setWebEnrich} />
          </div>
          <Alert type="info" showIcon message={`将生成 v${d.copies.length + 1}，旧版本保留；同时产出海报与报告合并 PDF。`} />
        </Space>
      </Modal>
    </div>
  );
}

export default function DressingBenchPage() {
  const { dossierId } = useParams<{ dossierId: string }>();
  if (!dossierId) return <PickerView />;
  return <BenchView dossierId={dossierId} />;
}
