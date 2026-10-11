import { Alert, Button } from "antd";

export default function RequestError({ message, retry }: { message: string; retry?: () => void }) {
  return <Alert type="error" showIcon message={message} className="form-alert" action={retry && <Button size="small" onClick={retry}>重试</Button>} />;
}
