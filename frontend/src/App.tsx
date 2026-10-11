import { useEffect, useState } from "react";
import { Button, Card, Empty, Layout, Space, Tag, Typography } from "antd";
import { ReloadOutlined } from "@ant-design/icons";
import { getHealth } from "./api";

type Connection = "checking" | "connected" | "unavailable";

export default function App() {
  const [connection, setConnection] = useState<Connection>("checking");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let disposed = false;
    setConnection("checking");
    const timeout = window.setTimeout(() => controller.abort(), 8_000);

    getHealth(controller.signal)
      .then(() => {
        if (!disposed) setConnection("connected");
      })
      .catch(() => {
        if (!disposed) setConnection("unavailable");
      })
      .finally(() => window.clearTimeout(timeout));

    return () => {
      disposed = true;
      controller.abort();
      window.clearTimeout(timeout);
    };
  }, [attempt]);

  const connectionLabel = {
    checking: "正在连接服务…",
    connected: "服务已连接",
    unavailable: "连接暂不可用，请稍后重试。",
  }[connection];

  return (
    <Layout className="app-layout">
      <Layout.Header className="shell-header app-header">
        <Space size={12}>
          <span className="brand-mark" aria-hidden="true">PN</span>
          <Typography.Text strong>备件图库</Typography.Text>
        </Space>
        <span className="brand-eyebrow">spareparts-shop</span>
      </Layout.Header>
      <Layout.Content>
        <div className="page app-main">
          <div className="page-header">
            <div>
              <h1>PN 图库 + 库存</h1>
              <p className="sub">图片按 PN 共用，好件与坏件分别管理描述和库存。</p>
            </div>
            <Tag color="blue">建设中</Tag>
          </div>
          <Card className="welcome-card">
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description={
                <div>
                  <Typography.Title level={2} className="welcome-title">商品功能尚未开放</Typography.Title>
                  <Typography.Paragraph type="secondary">
                    账号登录与商品列表正在接入，请待功能开放后使用。
                  </Typography.Paragraph>
                </div>
              }
            />
          </Card>
          <section className="service-status" aria-label="服务连接">
            <div role="status" aria-live="polite">
              <span className={`status-dot status-${connection}`} aria-hidden="true" />
              {connectionLabel}
            </div>
            <Button
              aria-label="重新检查"
              icon={<ReloadOutlined aria-hidden="true" />}
              loading={connection === "checking"}
              onClick={() => setAttempt((value) => value + 1)}
            >
              重新检查
            </Button>
          </section>
        </div>
      </Layout.Content>
    </Layout>
  );
}
