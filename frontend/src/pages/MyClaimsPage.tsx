import { useState } from "react";
import { App, Button, Card, DatePicker, Form, Input, InputNumber, Modal, Radio, Select, Space, Table, Tag, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { Link, useNavigate } from "react-router-dom";
import dayjs from "dayjs";
import { fillDeal, listDossiers, transferClaim, withdrawClaim } from "../api";
import { useCurrentUser, useQuery } from "../api/useStore";
import { store } from "../mock/store";
import type { Dossier } from "../domain/types";
import { ClaimantChips, IdentityText, PageHeader, StageTag, StatusBadge, fmtMoney } from "../components/common";
import { COLORS } from "../theme";

function daysSince(iso: string): number {
  return Math.floor((Date.now() - new Date(iso).getTime()) / 86400000);
}

/** 成交回填弹窗：我领的 / 档案详情共用。 */
export function DealModal({ d, onClose }: { d: Dossier | null; onClose: () => void }) {
  const { message } = App.useApp();
  const user = useCurrentUser();
  const [form] = Form.useForm();
  if (!d) return null;
  const weak = d.identityKind === "internal";
  const active = d.claims.filter((c) => c.status === "active");
  return (
    <Modal
      open
      title={`成交回填 · ${d.dossierNo}`}
      okText="登记已售出"
      cancelText="取消"
      onCancel={onClose}
      onOk={async () => {
        try {
          const v = await form.validateFields();
          await fillDeal(d.dossierId, {
            soldByUserId: v.soldByUserId,
            soldPrice: v.soldPrice,
            soldAt: v.soldAt.format("YYYY-MM-DD"),
            buyerNote: v.buyerNote,
            channel: v.channel,
            channelAccountText: v.channelAccountText,
            listPrice: v.listPrice,
          });
          message.success("已登记为已售出；其余认领记录已自动关闭");
          onClose();
        } catch (e) {
          if ((e as Error).message) message.error((e as Error).message);
        }
      }}
    >
      {weak && <Typography.Paragraph style={{ color: COLORS.danger }}>该件无 SN / 自贴码（弱身份件）。建议先补录再登记，但系统不拒绝记录既成事实。</Typography.Paragraph>}
      <Form
        form={form}
        layout="vertical"
        initialValues={{
          soldByUserId: active.some((c) => c.claimantUserId === user.userId) ? user.userId : (active[0]?.claimantUserId ?? user.userId),
          soldAt: dayjs(),
          channel: "xianyu",
          listPrice: d.priceRef?.metrics.find((m) => m.metric === "ref_sale_price")?.value ?? undefined,
        }}
      >
        <Form.Item name="soldPrice" label="成交价（买家实付）" extra="闲鱼 / 淘宝渠道恒不含税，回填的就是实收价，不要按含税录" rules={[{ required: true, message: "成交价必填，缺失不按挂价" }]}>
          <InputNumber min={1} style={{ width: "100%" }} prefix="¥" />
        </Form.Item>
        <Space size={12} style={{ display: "flex" }}>
          <Form.Item name="soldAt" label="成交日期" rules={[{ required: true }]} style={{ flex: 1 }}>
            <DatePicker style={{ width: "100%" }} />
          </Form.Item>
          <Form.Item name="listPrice" label="当时挂价（可选）" style={{ flex: 1 }}>
            <InputNumber min={1} style={{ width: "100%" }} prefix="¥" />
          </Form.Item>
        </Space>
        <Form.Item name="soldByUserId" label="实际卖出人" extra="可以是线下指定的、没点过认领的同事；系统会自动补一条认领记录（登记事实，不是裁决）">
          <Select options={store.users.filter((u) => u.role !== "viewer").map((u) => ({ value: u.userId, label: `${u.name} · ${u.title}${active.some((c) => c.claimantUserId === u.userId) ? "（已认领）" : ""}` }))} />
        </Form.Item>
        <Form.Item name="buyerNote" label="买家摘要（不要写手机号）" rules={[{ required: true, message: "写一句买家摘要" }]}>
          <Input placeholder="例：杭州买家，做机房备件，同城自提" />
        </Form.Item>
        <Space size={12} style={{ display: "flex" }}>
          <Form.Item name="channel" label="渠道" style={{ flex: 1 }}>
            <Radio.Group options={[{ value: "xianyu", label: "闲鱼" }, { value: "taobao", label: "淘宝" }, { value: "other", label: "其他" }]} />
          </Form.Item>
          <Form.Item name="channelAccountText" label="渠道账号（别名）" extra="用别名 XY-01…/TB-01…；账号原名里带员工姓名，属敏感信息，不入库" style={{ flex: 2 }}>
            <Input placeholder="例：XY-01" />
          </Form.Item>
        </Space>
      </Form>
    </Modal>
  );
}

export default function MyClaimsPage() {
  const { message, modal } = App.useApp();
  const nav = useNavigate();
  const user = useCurrentUser();
  const [dealFor, setDealFor] = useState<Dossier | null>(null);
  const [transferFor, setTransferFor] = useState<{ d: Dossier; claimId: string } | null>(null);
  const [toUser, setToUser] = useState<string | undefined>();
  const mine = useQuery(() => listDossiers({ claimant: user.userId }), [user.userId]);
  const sold = useQuery(() => listDossiers({ status: ["sold"] }), []);
  const mySold = (sold.data ?? []).filter((d) => d.deal?.soldByUserId === user.userId);

  const columns: ColumnsType<Dossier> = [
    { title: "档案号", dataIndex: "dossierNo", width: 160, render: (v, d) => <Link to={`/dossiers/${d.dossierId}`} className="mono">{v}</Link> },
    {
      title: "型号",
      width: 300,
      render: (_, d) => (
        <>
          <span className="mono">{d.pnStd}</span>
          <div className="muted" style={{ fontSize: 12 }}>{d.part?.brand} · {d.part?.description}</div>
        </>
      ),
    },
    { title: "身份", width: 210, render: (_, d) => <IdentityText d={d} /> },
    { title: "状态", width: 90, render: (_, d) => <StatusBadge status={d.status} /> },
    {
      title: "已领天数",
      width: 100,
      render: (_, d) => {
        const c = d.claims.find((x) => x.status === "active" && x.claimantUserId === user.userId)!;
        const days = daysSince(c.claimedAt);
        return <Tag color={days >= store.settings.longUnsoldDays ? "orange" : "default"}>已领 {days} 天</Tag>;
      },
    },
    { title: "同时认领的人", width: 220, render: (_, d) => <ClaimantChips claims={d.claims} size="small" /> },
    {
      title: "操作",
      width: 330,
      render: (_, d) => {
        const c = d.claims.find((x) => x.status === "active" && x.claimantUserId === user.userId)!;
        return (
          <Space size={4} wrap>
            <Button size="small" type="primary" onClick={() => nav(`/dossiers/${d.dossierId}/kit`)}>复制准备包去挂</Button>
            <Button size="small" onClick={() => setDealFor(d)} disabled={d.status === "enrich"}>已售出</Button>
            <Button size="small" onClick={() => setTransferFor({ d, claimId: c.claimId })}>转让</Button>
            <Button
              size="small"
              danger
              onClick={() =>
                modal.confirm({
                  title: "放弃这件？",
                  content: "其余认领人不受影响；无人认领时件回到可领。",
                  onOk: () => withdrawClaim(d.dossierId, c.claimId).then(() => message.success("已放弃")),
                })
              }
            >
              放弃
            </Button>
          </Space>
        );
      },
    },
  ];

  return (
    <div className="page">
      <PageHeader title="我领的" sub={<>{user.name} 当前认领的件。「已领 N 天」只是展示，不会自动释放。<StageTag stage="M0" /></>} />
      <div className="kpi-row">
        <div className="kpi"><div className="n">{mine.data?.length ?? 0}</div><div className="l">在领件数</div></div>
        <div className="kpi"><div className="n">{(mine.data ?? []).filter((d) => d.status === "enrich").length}</div><div className="l">其中待重审（补全项失效）</div></div>
        <div className="kpi"><div className="n">{mySold.length}</div><div className="l">我卖出的件</div></div>
        <div className="kpi"><div className="n">{fmtMoney(mySold.reduce((s, d) => s + (d.deal?.soldPrice ?? 0), 0))}</div><div className="l">我卖出的金额</div></div>
      </div>
      <Table<Dossier> rowKey="dossierId" size="small" loading={mine.loading} dataSource={mine.data ?? []} columns={columns} pagination={false} scroll={{ x: 1300 }} locale={{ emptyText: "你还没有认领任何件，去可领清单看看" }} />
      <Card size="small" title="我卖出的" style={{ marginTop: 16 }}>
        <Table<Dossier>
          rowKey="dossierId"
          size="small"
          dataSource={mySold}
          pagination={false}
          columns={[
            { title: "档案号", dataIndex: "dossierNo", render: (v, d) => <Link to={`/dossiers/${d.dossierId}`} className="mono">{v}</Link> },
            { title: "型号", render: (_, d) => <span className="mono">{d.pnStd}</span> },
            { title: "成交价", render: (_, d) => fmtMoney(d.deal?.soldPrice) },
            { title: "成交日期", render: (_, d) => d.deal?.soldAt },
            { title: "买家摘要", render: (_, d) => d.deal?.buyerNote },
            { title: "成交单号", render: (_, d) => <span className="mono">{d.deal?.dealNo}</span> },
          ]}
        />
      </Card>
      <DealModal d={dealFor} onClose={() => setDealFor(null)} />
      <Modal
        open={!!transferFor}
        title="转让给同事"
        okText="转让（单步生效）"
        cancelText="取消"
        onCancel={() => setTransferFor(null)}
        onOk={async () => {
          if (!transferFor || !toUser) return;
          await transferClaim(transferFor.d.dossierId, transferFor.claimId, toUser);
          message.success("已转让，受让人可随时放弃");
          setTransferFor(null);
          setToUser(undefined);
        }}
      >
        <Select style={{ width: "100%" }} placeholder="选择同事" value={toUser} onChange={setToUser} options={store.users.filter((u) => u.userId !== user.userId && u.role !== "viewer").map((u) => ({ value: u.userId, label: `${u.name} · ${u.title}` }))} />
      </Modal>
    </div>
  );
}
