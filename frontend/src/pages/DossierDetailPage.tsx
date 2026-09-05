import { useState } from "react";
import { App, Button, Card, Descriptions, Dropdown, Input, Modal, Select, Space, Table, Tabs, Tag, Timeline, Typography } from "antd";
import { DownOutlined } from "@ant-design/icons";
import { Link, useNavigate, useParams } from "react-router-dom";
import { adminReleaseClaim, cancelDeal, claimDossier, getDossier, reclassify, removeAttachment, reopenDossier, terminateDossier, upgradeIdentity, voidDossier, withdrawClaim } from "../api";
import { useCurrentUser, useQuery } from "../api/useStore";
import { CHECKLIST_LABEL, PROVENANCE_LABEL, TERMINAL_REASON_LABEL, type Claim, type Dossier, type ProvenanceKind, type TerminalReason } from "../domain/types";
import { ClaimStatusTag, ClaimantChips, CompletenessTags, IdentityText, KV, PageHeader, PriceRefCard, ProvenanceTag, StatusBadge, Thumb, fmtMoney, RepairabilityTag } from "../components/common";
import { DealModal } from "./MyClaimsPage";
import { COLORS } from "../theme";

function fmt(iso: string): string {
  return iso.slice(0, 16).replace("T", " ");
}

export default function DossierDetailPage() {
  const { dossierId = "" } = useParams<{ dossierId: string }>();
  const nav = useNavigate();
  const user = useCurrentUser();
  const { message, modal } = App.useApp();
  const { data: d, loading, error } = useQuery(() => getDossier(dossierId), [dossierId]);
  const [dealOpen, setDealOpen] = useState(false);
  const [snModal, setSnModal] = useState(false);
  const [sn, setSn] = useState("");
  const [provModal, setProvModal] = useState(false);
  const [prov, setProv] = useState<ProvenanceKind | undefined>();
  const [provReason, setProvReason] = useState("");
  const [termModal, setTermModal] = useState(false);
  const [termReason, setTermReason] = useState<TerminalReason>("returned_to_source");
  const [termNote, setTermNote] = useState("");

  if (error) return <div className="page"><Typography.Text type="danger">{error}</Typography.Text></div>;
  if (!d) return <div className="page">{loading ? "加载中…" : "档案不存在"}</div>;

  const isAdmin = user.role === "admin";
  const activeClaims = d.claims.filter((c) => c.status === "active");
  const mine = activeClaims.some((c) => c.claimantUserId === user.userId);
  const canSeeCustomer = user.dataCustomer;
  const currentKit = d.kits.find((k) => k.status === "ready") ?? d.kits.find((k) => k.status === "draft") ?? d.kits[d.kits.length - 1];
  const currentCopy = d.copies[d.copies.length - 1];

  const run = (p: Promise<unknown>, ok: string) => p.then(() => message.success(ok)).catch((e: Error) => message.error(e.message));

  const moreItems = [
    { key: "sn", label: "补录 SN / 自贴码（身份升级）", disabled: d.identityKind === "sn" || !["enrich", "ready", "claimed"].includes(d.status) },
    { key: "prov", label: "改判来源类型", disabled: !isAdmin },
    { key: "void", label: "作废（错建）", danger: true, disabled: d.status !== "enrich" || activeClaims.length > 0 },
    { key: "term", label: "终止档案", danger: true, disabled: !isAdmin || !["enrich", "ready", "claimed"].includes(d.status) },
    { key: "reopen", label: "撤销终止", disabled: !isAdmin || d.status !== "closed" || d.terminalReason === "merged" },
    { key: "cancelDeal", label: "成交撤销", danger: true, disabled: d.status !== "sold" },
  ];
  const onMore = ({ key }: { key: string }) => {
    if (key === "sn") setSnModal(true);
    if (key === "prov") { setProv(d.provenanceKind); setProvModal(true); }
    if (key === "term") setTermModal(true);
    if (key === "void") modal.confirm({ title: "作废这条档案？", content: "只允许待补全且无人认领的错建档案；不可恢复。", onOk: () => run(voidDossier(d.dossierId, "错建 / 重复"), "已作废") });
    if (key === "reopen") modal.confirm({ title: "撤销终止？", content: "档案回到待补全并留审计。", onOk: () => run(reopenDossier(d.dossierId, "管理员撤销"), "已撤销终止") });
    if (key === "cancelDeal") {
      let reason = "";
      modal.confirm({ title: "撤销成交？", content: <Input placeholder="理由（必填）" onChange={(e) => (reason = e.target.value)} />, onOk: () => run(cancelDeal(d.dossierId, reason || "未填理由"), "已撤销成交，档案回已领") });
    }
  };

  const claimColumns = [
    { title: "认领人", dataIndex: "claimantName" },
    { title: "状态", render: (_: unknown, c: Claim) => <ClaimStatusTag claim={c} /> },
    { title: "方式", dataIndex: "claimedVia", render: (v: Claim["claimedVia"]) => ({ self: "自助", transfer: "转让而来", admin_reassign: "管理员登记" })[v] },
    { title: "时间", dataIndex: "claimedAt", render: fmt },
    { title: "留言 / 关闭原因", render: (_: unknown, c: Claim) => c.closeReason ?? c.note ?? "" },
    {
      title: "操作",
      render: (_: unknown, c: Claim) =>
        c.status !== "active" ? null : (
          <Space size={4}>
            {c.claimantUserId === user.userId && <Button size="small" onClick={() => run(withdrawClaim(d.dossierId, c.claimId), "已放弃")}>放弃</Button>}
            {isAdmin && (
              <Button
                size="small"
                onClick={() => {
                  let reason = "";
                  modal.confirm({ title: `释放 ${c.claimantName} 的领单`, content: <><p className="muted">登记线下决定，理由至少 4 个字，只为留痕，不是裁决。</p><Input onChange={(e) => (reason = e.target.value)} /></>, onOk: () => run(adminReleaseClaim(d.dossierId, c.claimId, reason), "已释放") });
                }}
              >
                管理员释放
              </Button>
            )}
          </Space>
        ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        title={d.dossierNo}
        sub={
          <Space size={8} wrap>
            <StatusBadge status={d.status} />
            <IdentityText d={d} />
            <ProvenanceTag kind={d.provenanceKind} />
            <RepairabilityTag location={d.h3Location} />
            {d.generation > 1 && <Tag color="purple">第 {d.generation} 代</Tag>}
            {d.priceRef?.matched === false && <Tag color="red">无参考价</Tag>}
            {d.status === "closed" && d.terminalReason && <Tag color="red">{TERMINAL_REASON_LABEL[d.terminalReason]}</Tag>}
          </Space>
        }
        extra={
          <Space wrap>
            <Button onClick={() => nav(`/dossiers/${d.dossierId}/dressing`)}>打扮工作台</Button>
            <Button onClick={() => nav(`/dossiers/${d.dossierId}/kit`)} disabled={!currentKit}>看准备包</Button>
            {["ready", "claimed"].includes(d.status) && !mine && user.role !== "viewer" && <Button type="primary" onClick={() => run(claimDossier(d.dossierId), "已登记认领")}>我来卖</Button>}
            {["ready", "claimed"].includes(d.status) && user.role !== "viewer" && <Button onClick={() => setDealOpen(true)}>已售出</Button>}
            <Dropdown menu={{ items: moreItems, onClick: onMore }}>
              <Button>更多 <DownOutlined /></Button>
            </Dropdown>
          </Space>
        }
      />

      <div style={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr) 340px", gap: 16 }}>
        <div>
          <Tabs
            items={[
              {
                key: "overview",
                label: "概览",
                children: (
                  <Space direction="vertical" size={12} style={{ width: "100%" }}>
                    <Card size="small" title="型号身份快照（主数据字典，只读）" extra={d.part && <span className="muted" style={{ fontSize: 12 }}>as of {d.part.asOf} · {d.part.resolveReason === "exact" ? "精确匹配" : "近似匹配"}</span>}>
                      {d.part ? (
                        <KV items={[["标准 PN", <span className="mono">{d.part.pnStd}</span>], ["原始 PN", <span className="mono">{d.pnRaw}</span>], ["描述", d.part.description], ["品牌 / 品类", `${d.part.brand} · ${d.part.categoryMajor} / ${d.part.categoryMinor}`], ["规格", Object.entries(d.part.specs).map(([k, v]) => `${k}: ${v}`).join("，")]]} />
                      ) : (
                        <Typography.Text type="danger">型号未解析到主数据：原始 PN「{d.pnRaw}」。请在打扮工作台人工选择。</Typography.Text>
                      )}
                    </Card>
                    <Card size="small" title="氚云原值（只读）">
                      <KV
                        items={[
                          ["测试结果", <Space size={6}>{d.h3TestResult}{d.h3TestResult === "成品" && <span className="muted" style={{ fontSize: 12 }}>（候选池 94.6% 的件测试结果都是「成品」，处置结论看库位）</span>}</Space>],
                          ["故障现象", d.h3FaultDesc || <span className="muted">源系统未记录（真实数据里 98.8% 为空，文案与成色只能靠检测记录）</span>],
                          ["入库日期", d.h3InboundDate],
                          ["入库仓库 / 库位", <Space size={6}><span>{d.h3Warehouse || "—"}</span><span className="mono">{d.h3Location || "—"}</span><RepairabilityTag location={d.h3Location} size="small" /></Space>],
                          ["氚云自带价格", <span className="muted">采购单价 104/52,119 非空且值全为 0、销售单价只覆盖销售退货 491 行 → 不作价格旁证{d.h3SalesUnitPrice ? `（本件销售退货原价 ${fmtMoney(d.h3SalesUnitPrice)}）` : ""}</span>],
                        ]}
                      />
                    </Card>
                    <Card size="small" title="来源凭证（对内）" extra={<span className="muted" style={{ fontSize: 12 }}>准备包只带对外摘要</span>}>
                      <KV
                        items={[
                          ["来源单据", <span className="mono">{d.sourceRef.headNo} 第 {d.sourceRef.lineSeq} 行 · 批次 {d.sourceRef.batchId}</span>],
                          ["项目", canSeeCustomer ? (d.projectNameSnapshot ?? "—") : <span className="muted">受限（data_customer）</span>],
                          ["需求单", canSeeCustomer ? (d.wbddNo ?? "—") : <span className="muted">受限</span>],
                          ["内部件号", <span className="mono">{d.internalNo}</span>],
                          ["对外摘要", currentKit?.sourceEvidencePublic ?? `公司自有退回件，来源单据编号 ${d.sourceRef.headNo}，入库日期 ${d.h3InboundDate}`],
                        ]}
                      />
                    </Card>
                  </Space>
                ),
              },
              {
                key: "files",
                label: `附件 ${d.attachments.length}`,
                children: (
                  <Card size="small" title="附件" extra={<Button size="small" onClick={() => nav("/upload")}>去上传</Button>}>
                    {d.attachments.length ? (
                      <div className="thumb-grid">
                        {d.attachments.map((a) => (
                          <div key={a.fileId} style={{ position: "relative" }}>
                            <Thumb a={a} onClick={() => modal.confirm({ title: `移除 ${a.fileName}？`, content: a.kind === "photo_main" ? "移除主图会让补全项失效，档案退回待补全。" : "文件保留，只移除关联。", onOk: () => run(removeAttachment(d.dossierId, a.fileId), "已移除") })} />
                          </div>
                        ))}
                      </div>
                    ) : (
                      <Typography.Text type="secondary">还没有附件。</Typography.Text>
                    )}
                    <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>点缩略图可移除关联。下载经服务端短期令牌并写审计。</div>
                  </Card>
                ),
              },
              {
                key: "inspection",
                label: "检测记录",
                children: d.inspection ? (
                  <Card size="small" title={`检测记录 · ${d.inspection.recordedBy} · ${fmt(d.inspection.recordedAt)}`} extra={<Button size="small" onClick={() => nav("/upload")}>修改</Button>}>
                    <KV items={[["结论", d.inspection.conclusion], ["成色", d.inspection.conditionGrade], ["缺陷", d.inspection.defects.length ? d.inspection.defects.map((x) => `${x.code} ${x.desc}`).join("；") : "无"], ["报告文件", d.inspection.reportFileIds.map((id) => d.attachments.find((a) => a.fileId === id)?.fileName ?? id).join("、") || "—"]]} />
                  </Card>
                ) : (
                  <Card size="small"><Typography.Text type="secondary">尚无检测记录。</Typography.Text> <Button size="small" onClick={() => nav("/upload")}>去上传报告</Button></Card>
                ),
              },
              {
                key: "kits",
                label: `文案 / 准备包 ${d.kits.length}`,
                children: (
                  <Space direction="vertical" size={12} style={{ width: "100%" }}>
                    <Card size="small" title="文案版本">
                      <Table
                        size="small"
                        pagination={false}
                        rowKey="copyId"
                        dataSource={[...d.copies].reverse()}
                        columns={[
                          { title: "版本", dataIndex: "version", render: (v: number) => `v${v}` },
                          { title: "生成方式", dataIndex: "generatedBy", render: (v: string, c) => ({ llm: `LLM ${c.llmModel ?? ""}`, template: "模板", manual: "人工" })[v] },
                          { title: "标题", dataIndex: "title" },
                          { title: "联网来源", render: (_, c) => c.webSources.length },
                          { title: "敏感词", render: (_, c) => (c.sensitiveHits.length ? <Tag color="orange">{c.sensitiveHits.join("、")}</Tag> : "—") },
                          { title: "时间", dataIndex: "createdAt", render: fmt },
                        ]}
                      />
                    </Card>
                    <Card size="small" title="准备包版本">
                      <Table
                        size="small"
                        pagination={false}
                        rowKey="kitVersionId"
                        dataSource={[...d.kits].reverse()}
                        columns={[
                          { title: "版本", dataIndex: "version", render: (v: number) => `v${v}` },
                          { title: "状态", dataIndex: "status", render: (v: string, k) => <Tag color={v === "ready" ? "green" : v === "expired" ? "red" : "default"}>{({ draft: "草稿", ready: "就绪", expired: "过期", superseded: "已替代" })[v]}{k.expiredReason ? `：${k.expiredReason}` : ""}</Tag> },
                          { title: "图片", render: (_, k) => `${k.imageFileIds.length} / 9` },
                          { title: "质量勾选", render: (_, k) => `${Object.values(k.checklist).filter(Boolean).length} / 5` },
                          { title: "时间", dataIndex: "createdAt", render: fmt },
                        ]}
                      />
                      {currentKit && (
                        <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
                          当前版本徽标：{(Object.keys(CHECKLIST_LABEL) as (keyof typeof CHECKLIST_LABEL)[]).map((k) => `${CHECKLIST_LABEL[k]}${currentKit.checklist[k] ? "✓" : "○"}`).join(" · ")}
                        </div>
                      )}
                    </Card>
                    {currentCopy && (
                      <Card size="small" title={`当前文案 v${currentCopy.version}`}>
                        <div style={{ fontWeight: 600, marginBottom: 6 }}>{currentCopy.title}</div>
                        <div className="copy-block">{currentCopy.description}</div>
                      </Card>
                    )}
                  </Space>
                ),
              },
              {
                key: "claims",
                label: `认领 ${activeClaims.length}`,
                children: (
                  <Card size="small" title={<ClaimantChips claims={d.claims} />}>
                    <Table size="small" pagination={false} rowKey="claimId" dataSource={[...d.claims].reverse()} columns={claimColumns} />
                    <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>多人认领并列展示，不按先后；线下定了谁去卖，其余人自行放弃或由管理员登记结果（理由只为留痕）。</div>
                  </Card>
                ),
              },
              {
                key: "deal",
                label: "成交",
                children: d.deal ? (
                  <Card size="small" title={`成交记录 ${d.deal.dealNo}`} extra={<Tag color={d.deal.status === "sold" ? "green" : "red"}>{d.deal.status === "sold" ? "已售出" : "已撤销"}</Tag>}>
                    <Descriptions size="small" column={2} items={[
                      { label: "成交价（未税实收，买家实付）", children: fmtMoney(d.deal.soldPrice) },
                      { label: "成交日期", children: d.deal.soldAt },
                      { label: "卖出人", children: d.deal.soldByName },
                      { label: "渠道 / 账号", children: `${d.deal.channel === "xianyu" ? "闲鱼" : d.deal.channel === "taobao" ? "淘宝" : "其他"}${d.deal.channelAccountText ? " · 渠道号 " + d.deal.channelAccountText : ""}` },
                      { label: "当时挂价", children: fmtMoney(d.deal.listPrice) },
                      { label: "买家摘要", children: d.deal.buyerNote },
                      { label: "回填", children: `${d.deal.filledBy} · ${fmt(d.deal.filledAt)}` },
                      { label: "撤销原因", children: d.deal.cancelReason ?? "—" },
                    ]} />
                  </Card>
                ) : (
                  <Card size="small"><Typography.Text type="secondary">尚未成交。</Typography.Text></Card>
                ),
              },
            ]}
          />
        </div>
        <Space direction="vertical" size={12} style={{ width: "100%" }}>
          <Card size="small" title="补全项">
            <CompletenessTags d={d} />
            <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>四项齐即可领；挂价与五项质量勾选都不是前置。任一失效自动退回待补全。</div>
          </Card>
          <PriceRefCard ref={d.priceRef} canSeeCost={user.dataCost} />
          <Card size="small" title="时间线">
            <Timeline items={[...d.timeline].reverse().map((t) => ({ color: t.kind === "sold" ? "green" : t.kind.includes("expired") || t.kind === "closed" || t.kind === "void" ? "red" : COLORS.accent, children: <div><div style={{ fontSize: 13 }}>{t.text}</div><div className="timeline-note">{t.actor} · {fmt(t.at)}</div></div> }))} />
          </Card>
        </Space>
      </div>

      {dealOpen && <DealModal d={d} onClose={() => setDealOpen(false)} />}
      <Modal open={snModal} title="补录 SN（身份升级）" okText="升级身份" cancelText="取消" onCancel={() => setSnModal(false)} onOk={() => run(upgradeIdentity(d.dossierId, { sn }), "身份已升级").then(() => setSnModal(false))}>
        <p className="muted">当前：{d.identityKind} · {d.identityKey}。只允许 内部件号 → SN 单向升级；自贴码与 SN 不一致时置 identity_conflict 交人工（实测 SN == 自贴码 52,111/52,119 = 99.98%）。注意身份键<b>不唯一</b>：约 850 个 SN 在入库单里重复出现（同件多次进出），同 SN 允许多条活动档案，系统只提示不拦。</p>
        <Input placeholder="输入实物标签上的 SN" value={sn} onChange={(e) => setSn(e.target.value)} />
      </Modal>
      <Modal open={provModal} title="改判来源类型" okText="改判" cancelText="取消" onCancel={() => setProvModal(false)} onOk={() => prov && run(reclassify(d.dossierId, prov, provReason || "人工改判"), "已改判").then(() => setProvModal(false))}>
        <Select style={{ width: "100%", marginBottom: 8 }} value={prov} onChange={setProv} options={(Object.keys(PROVENANCE_LABEL) as ProvenanceKind[]).map((k) => ({ value: k, label: PROVENANCE_LABEL[k] }))} />
        <Input placeholder="理由" value={provReason} onChange={(e) => setProvReason(e.target.value)} />
      </Modal>
      <Modal open={termModal} title="终止档案" okText="终止" okButtonProps={{ danger: true }} cancelText="取消" onCancel={() => setTermModal(false)} onOk={() => run(terminateDossier(d.dossierId, termReason, termNote || "未填说明"), "已终止").then(() => setTermModal(false))}>
        <p className="muted">终止后领单一并关闭；可由管理员撤销（并入除外）。修好再进电商、售后退回再卖，作为新一代档案重新建档。</p>
        <Select style={{ width: "100%", marginBottom: 8 }} value={termReason} onChange={setTermReason} options={(Object.keys(TERMINAL_REASON_LABEL) as TerminalReason[]).map((k) => ({ value: k, label: TERMINAL_REASON_LABEL[k] }))} />
        <Input placeholder="说明" value={termNote} onChange={(e) => setTermNote(e.target.value)} />
      </Modal>
      <div style={{ marginTop: 12 }}><Link to="/dossiers">← 返回档案列表</Link></div>
    </div>
  );
}
