import { Alert, Button } from "antd";

export default function RequestError({ message, onRetry, className = "form-alert" }: { message: string; onRetry?: () => void; className?: string }) {
  return <Alert type="error" showIcon message={message} className={className} action={onRetry && <Button size="small" aria-label="重试" onClick={onRetry}>重试</Button>} />;
}
