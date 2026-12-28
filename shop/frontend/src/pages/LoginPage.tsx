import { useState } from "react";
import { Alert, Button, Card, Form, Input, Typography } from "antd";
import { useAuth } from "../auth/AuthContext";

export default function LoginPage() {
  const { signIn, notice } = useAuth();
  const [form] = Form.useForm<{ username: string; password: string }>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(values: { username: string; password: string }) {
    setPending(true);
    setError(null);
    try {
      await signIn(values.username, values.password);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "登录失败，请重试");
      form.resetFields(["password"]);
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="login-page">
      <Card className="login-card">
        <Typography.Title level={1}>登录备件图库</Typography.Title>
        <Typography.Paragraph type="secondary">按 PN 管理商品资料，好件与坏件分别记录。</Typography.Paragraph>
        {(error || notice) && <Alert type="warning" showIcon message={error || notice} className="form-alert" />}
        <Form form={form} layout="vertical" onFinish={submit} autoComplete="on">
          <Form.Item name="username" label="账号" rules={[{ required: true, whitespace: true, message: "请输入账号" }, { min: 3, max: 64, transform: (value: string) => value?.trim(), message: "账号长度为 3–64 个字符" }]}>
            <Input autoComplete="username" autoFocus maxLength={64} size="large" />
          </Form.Item>
          <Form.Item name="password" label="密码" rules={[{ required: true, message: "请输入密码" }, { min: 8, max: 128, message: "密码长度为 8–128 个字符" }]}>
            <Input.Password autoComplete="current-password" maxLength={128} size="large" />
          </Form.Item>
          <Button type="primary" htmlType="submit" block size="large" loading={pending}>登录</Button>
        </Form>
        <Typography.Paragraph type="secondary" className="login-help">需要开通账号或重置密码，请联系管理员。</Typography.Paragraph>
      </Card>
    </div>
  );
}
