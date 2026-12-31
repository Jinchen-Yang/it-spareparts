import { useEffect, useReducer, useState } from "react";
import { Alert, Button, Spin } from "antd";
import { SESSION_EXPIRED_MESSAGE, sessionStale, useSessionOwner } from "../../utils/session";

type Query<T> = () => Promise<{ data: T }>;

// 调用端用 useCallback 绑定全部筛选参数。条件一变，同一帧就隐藏旧结果和旧错误。
// 重新选择相同条件也要重新查询，不能用上一次成功的结果填补等待或失败状态。
export function usePurchaseRead<T>(query: Query<T>, label: string) {
  const owner = useSessionOwner();
  const [attempt, retry] = useReducer((n: number) => n + 1, 0);
  const [result, setResult] = useState<{ query: Query<T>; attempt: number; data?: T }>();
  useEffect(() => {
    if (sessionStale(owner)) return;
    let active = true;
    query().then(
      ({ data }) => { if (active) setResult({ query, attempt, data }); },
      () => { if (active) setResult({ query, attempt }); },
    );
    return () => { active = false; };
  }, [query, attempt, owner]);

  if (sessionStale(owner)) return { feedback: <Alert type="warning" showIcon message={SESSION_EXPIRED_MESSAGE} /> };
  if (result?.query !== query || result.attempt !== attempt) {
    return { feedback: <div role="status" style={{ textAlign: "center", padding: 20 }}><Spin /> 正在加载{label}</div> };
  }
  if (result.data === undefined) {
    return { feedback: <Alert type="error" showIcon message={label + "加载失败"}
      action={<Button size="small" onClick={retry}>重试</Button>} /> };
  }
  return { data: result.data };
}
