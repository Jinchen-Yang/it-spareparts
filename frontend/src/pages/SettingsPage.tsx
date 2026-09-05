import { useEffect, useState, type ReactNode } from "react";
import { Alert, App, Button, Card, Checkbox, Input, InputNumber, Radio, Select, Space, Switch, Table, Tag, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { getSettings, listAudit, updateSettings } from "../api";
import { useQuery } from "../api/useStore";
import { type AuditLog, type BusinessSettings } from "../domain/types";
import { PageHeader, StageTag } from "../components/common";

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
  return {
    ...s,
    candidateRules: {
      ...s.candidateRules,
      testResults: [...s.candidateRules.testResults],
      warehouses: [...s.candidateRules.warehouses],
      locationKeywords: [...s.candidateRules.locationKeywords],
    },
    discountRates: { ...s.discountRates },
    completenessItems: [...s.completenessItems],
  };
}

/** 三路信号各是一组可自由增删的 tag，甲方改库位命名不需要改代码。 */
function RuleTags({ value, onChange, placeholder }: { value: string[]; onChange: (v: string[]) => void; placeholder: string }) {
  return (
    <Select
      mode="tags"
      value={value}
      onChange={onChange}
      placeholder={placeholder}
      style={{ minWidth: 320 }}
      tokenSeparators={[",", "，", " "]}
      open={false}
      suffixIcon={null}
    />
  );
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
            管理员：候选判定规则、折价率、可配置门槛、补全项、上架默认值与 AI 开关；每次变更写审计
            <StageTag stage="M0" />
          </span>
        }
        extra={saveBar}
      />
      {settings.error && <Alert type="error" showIcon message={settings.error} style={{ marginBottom: 12 }} />}

      <Card size="small" title="候选判定规则（三路信号，任一命中即候选）" loading={!draft && settings.loading} style={{ marginBottom: 12 }}>
        {draft && (
          <>
            <Alert
              type="info"
              showIcon
              style={{ marginBottom: 12 }}
              message="真正把件标成「不可卖修」的是库位，不是测试结果"
              description="实测 2026-03~09（C 信号全集口径，未过滤数据状态）：测试结果∈{坏品,废品} 命中 191 行、仓库∈{坏品仓,废品仓} 命中 186 行，而库位含「不可维修 / 尸体 / 坏件 / 报废」命中 2,943 行 —— 其中 2,930 行测试结果仍写「成品」。三者并集且数据状态=已生效 = 3,096 件候选池，池内 2,929 件只靠库位命中。"
            />
            <SettingRow
              label="信号 A：测试结果"
              desc="备件明细.测试结果 命中任一值即候选。实测取值只有 成品 / 坏品 / 废品 三种。"
              ref3="A∪B∪C 的 A"
              control={
                <RuleTags
                  value={draft.candidateRules.testResults}
                  onChange={(v) => patch({ candidateRules: { ...draft.candidateRules, testResults: v } })}
                  placeholder="坏品、废品"
                />
              }
            />
            <SettingRow
              label="信号 B：仓库"
              desc="备件明细.入库仓库名 命中任一值即候选。实测该信号完全被 A 覆盖（B 但不在 A 的行数为 0）。"
              ref3="A∪B∪C 的 B"
              control={
                <RuleTags
                  value={draft.candidateRules.warehouses}
                  onChange={(v) => patch({ candidateRules: { ...draft.candidateRules, warehouses: v } })}
                  placeholder="门头沟坏品仓、门头沟废品仓"
                />
              }
            />
            <SettingRow
              label="信号 C：库位关键词"
              desc="备件明细.库位名 含任一子串即候选，也是「可维修性」标签的判据。实测库位共 166 个取值，只有 5 个属于这一类（候选池口径；C 信号全集口径下「硬盘不可维修-1」为 2,773）：硬盘不可维修-1 (2,772)、坏件 (69)、SSD固态报废 (48)、卡不可维修 (27)、尸体卡 (26)。仓库新起一个语义等价但字面不同的库位名会被静默漏掉，需配合「未知库位」清单。"
              ref3="A∪B∪C 的 C（占候选池 95%）"
              control={
                <RuleTags
                  value={draft.candidateRules.locationKeywords}
                  onChange={(v) => patch({ candidateRules: { ...draft.candidateRules, locationKeywords: v } })}
                  placeholder="不可维修、尸体、坏件、报废"
                />
              }
            />
            <SettingRow
              label="只认这个数据状态"
              desc="单头 Status 必须等于该值才建档。坏件类单据在氚云被撤销重录是常态（坏件子集非已生效占 12.6%，全量只有 1.4%），预检会列出被排除的单号。"
              control={
                <Input
                  style={{ width: 160 }}
                  value={draft.candidateRules.requireDataStatus}
                  onChange={(e) => patch({ candidateRules: { ...draft.candidateRules, requireDataStatus: e.target.value } })}
                />
              }
            />
            <div className="muted" style={{ fontSize: 12, marginTop: 10 }}>
              规则只影响导入预检的默认勾选与候选理由，数据管理员仍可逐行取消或加选；入库类别（维保拆旧返件 / 其他入库 / 销售退货）只作分组标签，不再作白名单。
            </div>
          </>
        )}
      </Card>

      <Card size="small" title="成色折价率（挂价建议用，不写死在前端）" loading={!draft && settings.loading} style={{ marginBottom: 12 }}>
        {draft && (
          <>
            <SettingRow
              label="功能件折价率"
              desc="相对参考成交价的折扣。注意：参考价本身绝大多数已经是闲鱼 / 淘宝 2C 成交价（按行数 89.3%、按金额 98.9%），这里只折成色，不要再折一次渠道。"
              control={<InputNumber min={0} max={1} step={0.05} value={draft.discountRates.functional} onChange={(v) => patch({ discountRates: { ...draft.discountRates, functional: v ?? 0.4 } })} />}
            />
            <SettingRow
              label="故障件折价率"
              desc="不可维修库位的件默认走这一档。"
              control={<InputNumber min={0} max={1} step={0.05} value={draft.discountRates.faulty} onChange={(v) => patch({ discountRates: { ...draft.discountRates, faulty: v ?? 0.25 } })} />}
            />
            <SettingRow
              label="配件级折价率"
              desc="只能拆件 / 论斤处置的件（废品仓）。"
              control={<InputNumber min={0} max={1} step={0.05} value={draft.discountRates.partsOnly} onChange={(v) => patch({ discountRates: { ...draft.discountRates, partsOnly: v ?? 0.15 } })} />}
            />
            <div className="muted" style={{ fontSize: 12, marginTop: 10 }}>
              这三个系数目前没有实测数据支撑，需要用真实 2C 流水校准后再改；在校准完成前，统计页的「预估回收金额」只作量级参考。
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
              label="参考价重算"
              desc="v0.5 不再有夜间定时任务：参考价改为「价格库版本变化时本地重算」—— 上传新的销售订单价格库即触发一次同步重算，按 pn_std 去重、只重算受影响的档案，旧快照不覆盖。M0 无任何外部调用。"
              control={<Tag color="default">上传触发 · 非定时任务</Tag>}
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
