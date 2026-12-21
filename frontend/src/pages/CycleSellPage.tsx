import { useLocalStock, useWarehouseRole } from "../auth/AuthContext";
import { useEffect, useState } from "react";
import { Alert, Button, Card, Form, InputNumber, Select, Table, Tag, Typography } from "antd";
import { Link } from "react-router-dom";
import { ApiError, listUsers, readCycleSell, saveCycleOperator, saveCyclePrice } from "../api";
import type { CycleDelivery, User } from "../api";

const PUBLISH_STATUS_TEXT: Record<string, { text: string; color?: string }> = {
  held: { text: "已交给上架模块，未发帖" },
  pending: { text: "历史发布任务已排队", color: "blue" },
  draft: { text: "已发到闲鱼草稿箱", color: "green" },
  published: { text: "已发到闲鱼", color: "green" },
  offline: { text: "已从闲鱼下架", color: "orange" },
  failed: { text: "历史发布任务失败", color: "red" },
};

export default function CycleSellPage() {
  const warehouse = useWarehouseRole();
  const local = useLocalStock();
  const canReceive = !warehouse || local;
  const [operatorId, setOperatorId] = useState<string | undefined>();
  const [users, setUsers] = useState<User[]>([]);
  const [rows, setRows] = useState<CycleDelivery[]>([]);
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  async function load(nextPage = page) {
    const [setting, people, deliveries] = await Promise.all([
      canReceive ? readCycleSell.settings() : null,
      canReceive ? listUsers(1, 100) : null,
      readCycleSell.deliveries(nextPage),
    ]);
    setOperatorId(setting?.operator_user_id ?? undefined);
    setUsers(people?.items.filter((person) => person.active) ?? []);
    setRows(deliveries.items);
    setTotal(deliveries.total);
    setPage(deliveries.page);
  }

  useEffect(() => {
    load().catch((reason: unknown) => setError(reason instanceof ApiError ? reason.message : "页面没有打开"));
  }, []);

  async function saveOperator() {
    if (!operatorId) return;
    setError(null);
    setSaved(false);
    try {
      await saveCycleOperator(operatorId);
      setSaved(true);
      await load();
    } catch (reason) {
      setError(reason instanceof ApiError ? reason.message : "没有保存");
    }
  }

  async function savePrice(row: CycleDelivery, cents: number | null) {
    setError(null);
    try {
      await saveCyclePrice(row.part_id, row.condition_bucket, cents);
      await load();
    } catch (reason) {
      setError(reason instanceof ApiError ? reason.message : "标价没有保存");
    }
  }

  return (
    <Card title={warehouse ? "维修投递记录" : "维修可买"} extra={<Link to="/xgj-inventory">库存上架</Link>}>
      {warehouse ? <Alert type="info" className="form-alert" message={local ? "未接管的 PN 仍按维修投递入账。已接管的 PN 请在库房按实收数量登记，价格也在库房维护。" : "以下为历史投递，维修去向不再自动入账。请按实收数量在库房登记。"} action={<Link to="/warehouse">库房管理</Link>} /> : <Typography.Paragraph>维修送过来的货按维修来源入库。在这里选择入库经办人、查看投递记录与标价。</Typography.Paragraph>}
      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 16 }} />}
      {saved && <Alert type="success" showIcon message="经办人已保存" style={{ marginBottom: 16 }} />}
      {canReceive && <Form layout="inline" style={{ marginBottom: 16 }}>
        <Form.Item label="入库经办人">
          <Select
            aria-label="入库经办人"
            style={{ minWidth: 220 }}
            placeholder="选择一个仍在使用的账号"
            value={operatorId}
            onChange={setOperatorId}
          >
            {users.map((person) => <Select.Option key={person.id} value={person.id}>{person.display_name}</Select.Option>)}
          </Select>
        </Form.Item>
        <Button type="primary" onClick={() => void saveOperator()} disabled={!operatorId}>保存经办人</Button>
      </Form>}
      <Table
        rowKey="delivery_id"
        dataSource={rows}
        pagination={{
          current: page,
          pageSize: 50,
          total,
          showSizeChanger: false,
          hideOnSinglePage: true,
          onChange: (next) => void load(next),
        }}
        locale={{ emptyText: "还没有维修送过来的货" }}
        columns={[
          { title: "型号", dataIndex: "pn_display", render: (value: string | null) => value || "还没对上型号" },
          { title: "好坏", dataIndex: "condition_bucket", render: (value: string) => value === "good" ? "好件" : "坏件" },
          { title: "本笔", dataIndex: "qty" },
          { title: "在手", dataIndex: "qty_on_hand", render: (value: number | null) => value ?? "—" },
          { title: warehouse && !local ? "原状态" : "状态", dataIndex: "buyable", render: (value: boolean) => value ? <Tag color="green">可买</Tag> : <Tag>还没入库</Tag> },
          {
            title: warehouse ? "原标价（元）" : "标价（元）",
            render: (_value, row: CycleDelivery) => (
              <InputNumber
                disabled={!!warehouse}
                aria-label={`${row.pn_display || row.part_id}标价`}
                min={0}
                value={row.list_price_cents == null ? null : row.list_price_cents / 100}
                onBlur={(event) => {
                  const text = event.target.value.trim();
                  void savePrice(row, text === "" ? null : Math.round(Number(text) * 100));
                }}
              />
            ),
          },
          {
            title: "闲管家",
            dataIndex: "publish_status",
            render: (value: string | null) => {
              if (value == null) return "还没交给上架模块";
              const known = PUBLISH_STATUS_TEXT[value];
              return known ? <Tag color={known.color}>{known.text}</Tag> : value;
            },
          },
        ]}
      />
    </Card>
  );
}
