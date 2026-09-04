import { useEffect, useState, type ReactNode } from "react";
import { Alert, App, Button, Card, Checkbox, Input, InputNumber, Radio, Space, Switch, Table, Tag, TimePicker, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import dayjs from "dayjs";
import { getSettings, listAudit, updateSettings } from "../api";
import { useQuery } from "../api/useStore";
import { PROVENANCE_LABEL, type AuditLog, type BusinessSettings, type ProvenanceKind } from "../domain/types";
import { PageHeader, StageTag } from "../components/common";

const PROVENANCE_KINDS = Object.keys(PROVENANCE_LABEL) as ProvenanceKind[];

type CompletenessItem = BusinessSettings["completenessItems"][number];
const COMPLETENESS_OPTIONS: { value: CompletenessItem; label: string }[] = [
  { value: "part", label: "型号信息（PN 解析到主数据快照）" },
  { value: "mainImage", label: "至少一张主图" },
  { value: "inspection", label: "检测记录（报告 PDF 或一句话结论）" },
  { value: "copy", label: "一版文案" },
];

function SettingRow({ label, desc, ref3, control }: { label: string; desc: string; ref3?: string; control: ReactNode }) {
  return (
    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 16, padding: "10px 0", borderBottom: "1px dashed var(--c-border-soft)" }}>
      <div>
        <div style={{ fontSize: 14 }}>
          {label}
          {ref3 && <Tag style={{ marginLeft: 8, fontSize: 11 }}>{ref3}</Tag>}
        </div>
        <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>{desc}</div>
      </div>
      <div style={{ flexShrink: 0 }}>{control}</div>
    </div>
  );
}

function fmtTime(iso: string): string {
  return iso.slice(0, 19).replace("T", " ");
}

function cloneSettings(s: BusinessSettings): BusinessSettings {
  return { ...s, provenanceWhitelist: [...s.provenanceWhitelist], completenessItems: [...s.completenessItems] };
}

export default function SettingsPage() {
  const { message } = App.useApp();
  const settings = useQuery(() => getSettings(), []);
  const audit = useQuery(() => listAudit(30), []);
  const [draft, setDraft] = useState<BusinessSettings | undefined>(undefined);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (settings.data && !dirty) setDraft(cloneSettings(settings.data));
  }, [settings.data, dirty]);

  function patch(p: Partial<BusinessSettings>) {
    setDraft((d) => (d ? { ...d, ...p } : d));
    setDirty(true);
  }

  async function save() {
    if (!draft) return;
    setSaving(true);
    try {
      await updateSettings(draft);
      setDirty(false);
      message.success("设置已保存并写入审计；补全项变化已重新计算全部档案状态");
    } catch (e) {
      message.error((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  function reset() {
    setDirty(false);
    if (settings.data) setDraft(cloneSettings(settings.data));
  }

  const auditColumns: ColumnsType<AuditLog> = [
    { title: "时间", dataIndex: "at", width: 170, render: (v: string) => <span className="mono">{fmtTime(v)}</span> },
    { title: "操作人", dataIndex: "actor", width: 90 },
    { title: "动作", dataIndex: "action", width: 150, render: (v: string) => <Tag>{v}</Tag> },
    { title: "对象", dataIndex: "entity", width: 180, render: (v: string) => <span className="mono">{v}</span> },
    { title: "详情", dataIndex: "detail", ellipsis: true, render: (v: string) => <span className="muted">{v}</span> },
  ];

  const saveBar = (
    <Space>
      {dirty && <span className="muted" style={{ fontSize: 12 }}>有未保存的改动</span>}
      <Button onClick={reset} disabled={!dirty}>还原</Button>
      <Button type="primary" onClick={save} loading={saving} disabled={!draft || !dirty}>保存</Button>
    </Space>
  );

  return (
    <div className="page">
      <PageHeader
        title="系统设置"
        sub={
          <span>
            管理员：来源白名单、可配置门槛、补全项、上架默认值与 AI 开关；每次变更写审计
            <StageTag stage="M0" />
          </span>
        }
        extra={saveBar}
      />
      {settings.error && <Alert type="error" showIcon message={settings.error} style={{ marginBottom: 12 }} />}

      <Card size="small" title="来源白名单" loading={!draft && settings.loading} style={{ marginBottom: 12 }}>
        {draft && (
          <>
            <Checkbox.Group<ProvenanceKind>
              value={draft.provenanceWhitelist}
              onChange={(v) => patch({ provenanceWhitelist: v })}
              options={PROVENANCE_KINDS.map((k) => ({ value: k, label: PROVENANCE_LABEL[k] }))}
            />
            <div className="muted" style={{ fontSize: 12, marginTop: 10 }}>
              导入预览默认勾选这些来源；口述四类（坏件 / 有问题的货 / 换货 / 退货）为默认值，采购入库坏品默认不勾（应退供应商）。白名单只影响默认勾选，数据管理员仍可逐行取消。
            </div>
          </>
        )}
      </Card>

      <Card size="small" title="可配置门槛（默认关闭）" loading={!draft && settings.loading} style={{ marginBottom: 12 }}>
        {draft && (
          <>
            <SettingRow
              label="进入变卖确认"
              desc="开启后，建档不再直接进入变卖，需业务负责人逐件确认后才进入「待补全」流程。"
              ref3="对应 03 文档 P0-11"
              control={<Switch checked={draft.resaleConfirmRequired} onChange={(v) => patch({ resaleConfirmRequired: v })} />}
            />
            <SettingRow
              label="准备包五项质量勾选强制"
              desc="开启后，标题 / 描述含已知异常 / 瑕疵与图片对应 / 敏感词 / 图片与实物一致 五项全部勾完才可领；关闭时只作「已审 / 未审」徽标。"
              ref3="对应 03 文档 P0-12"
              control={<Switch checked={draft.kitReviewRequired} onChange={(v) => patch({ kitReviewRequired: v })} />}
            />
            <SettingRow
              label="来源合规确认"
              desc="开启后，换货退回等所有权待确认（ownership=unknown）的件需完成合规确认才可领。"
              ref3="对应 03 文档 P0-3"
              control={<Switch checked={draft.complianceRequired} onChange={(v) => patch({ complianceRequired: v })} />}
            />
            <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>挂价不在任何门槛里：参考价随准备包展示，挂多少由去卖的人决定。</div>
          </>
        )}
      </Card>

      <Card size="small" title="补全项（齐全即「可领」）" loading={!draft && settings.loading} style={{ marginBottom: 12 }}>
        {draft && (
          <>
            <Checkbox.Group<CompletenessItem> value={draft.completenessItems} onChange={(v) => patch({ completenessItems: v })} options={COMPLETENESS_OPTIONS} />
            <div className="muted" style={{ fontSize: 12, marginTop: 10 }}>
              勾选的项全部满足时档案自动变为「可领」；任一失效（删主图、文案被清空等）自动退回「待补全」，已有领单的保留领单关系。保存后立即按新规则重算全部档案状态。
            </div>
          </>
        )}
      </Card>

      <Card size="small" title="上架默认值" loading={!draft && settings.loading} style={{ marginBottom: 12 }}>
        {draft && (
          <>
            <SettingRow
              label="默认运费方式"
              desc="准备包粘贴视图的运费方式默认值，每件可改。"
              ref3="对应 03 文档 P1-4 / P1-5"
              control={
                <Radio.Group value={draft.defaultShippingPolicy} onChange={(e) => patch({ defaultShippingPolicy: e.target.value as BusinessSettings["defaultShippingPolicy"] })}>
                  <Radio.Button value="包邮">包邮</Radio.Button>
                  <Radio.Button value="到付">到付</Radio.Button>
                  <Radio.Button value="自定义">自定义</Radio.Button>
                </Radio.Group>
              }
            />
            <SettingRow label="默认发货地" desc="写进准备包文案的发货地。" control={<Input value={draft.shipFrom} onChange={(e) => patch({ shipFrom: e.target.value })} style={{ width: 200 }} />} />
            <SettingRow
              label="长期未售提示天数"
              desc="「已领 N 天」超过该阈值时在可领清单 / 我领的页面高亮提示。"
              control={
                <Space>
                  <InputNumber min={1} max={365} value={draft.longUnsoldDays} onChange={(v) => patch({ longUnsoldDays: v ?? 7 })} style={{ width: 100 }} />
                  <span className="muted">天</span>
                  <StageTag stage="M1" />
                </Space>
              }
            />
          </>
        )}
      </Card>

      <Card size="small" title="AI 与刷新" loading={!draft && settings.loading} style={{ marginBottom: 12 }}>
        {draft && (
          <>
            <SettingRow
              label="LLM 文案生成"
              desc="关闭时打扮工作台退化为模板 + 表单，仍可人工编辑文案。"
              control={<Switch checked={draft.llmEnabled} onChange={(v) => patch({ llmEnabled: v })} />}
            />
            <SettingRow
              label="联网补全规格与描述素材"
              desc="打扮时按 PN 联网检索规格 / 名称 / 兼容信息写进草稿并附来源 URL。"
              control={<Switch checked={draft.webEnrichEnabled} onChange={(v) => patch({ webEnrichEnabled: v })} />}
            />
            <SettingRow
              label="视觉识别读标签"
              desc="收件箱视觉识别建议 SN / PN（M2 可选，未纳入本期，不可开启）。"
              control={
                <Space>
                  <Switch checked={draft.visionEnabled} disabled />
                  <StageTag stage="M2" />
                </Space>
              }
            />
            <SettingRow
              label="参考价刷新时间"
              desc="每晚按型号去重刷新 it-spareparts 挂价参考快照；参考账号 token 失效时告警。"
              control={
                <TimePicker
                  format="HH:mm"
                  allowClear={false}
                  value={dayjs(draft.priceRefreshTime, "HH:mm")}
                  onChange={(v) => {
                    if (v) patch({ priceRefreshTime: v.format("HH:mm") });
                  }}
                />
              }
            />
          </>
        )}
      </Card>

      <div style={{ display: "flex", justifyContent: "flex-end", marginBottom: 20 }}>{saveBar}</div>

      <Card size="small" title="审计日志（最近 30 条）" extra={<Typography.Text type="secondary" style={{ fontSize: 12 }}>设置、账号、导入、领单、成交等写操作全部留痕</Typography.Text>}>
        {audit.error && <Alert type="error" showIcon message={audit.error} style={{ marginBottom: 8 }} />}
        <Table<AuditLog>
          size="small"
          rowKey={(r, i) => `${r.at}-${i ?? 0}`}
          loading={audit.loading && !audit.data}
          columns={auditColumns}
          dataSource={audit.data ?? []}
          pagination={{ pageSize: 10, showSizeChanger: false }}
        />
      </Card>
    </div>
  );
}
