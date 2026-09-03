import { useEffect, useState, useSyncExternalStore } from "react";
import { getVersion, subscribe, store } from "../mock/store.ts";
import type { User } from "../domain/types.ts";

/** 订阅内存 store 的版本号：任何 api 写操作后，用到它的页面都会重新取数。 */
export function useStoreVersion(): number {
  return useSyncExternalStore(subscribe, getVersion, getVersion);
}

export function useCurrentUser(): User {
  useStoreVersion();
  return store.users.find((u) => u.userId === store.currentUserId)!;
}

/** 简单的取数 hook：store 版本变化或 deps 变化时重新调用 loader。 */
export function useQuery<T>(loader: () => Promise<T>, deps: unknown[] = []): { data: T | undefined; loading: boolean; error: string | null; reload: () => void } {
  const version = useStoreVersion();
  const [state, setState] = useState<{ data: T | undefined; loading: boolean; error: string | null }>({ data: undefined, loading: true, error: null });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let alive = true;
    setState((s) => ({ ...s, loading: true }));
    loader().then(
      (data) => alive && setState({ data, loading: false, error: null }),
      (e: Error) => alive && setState((s) => ({ ...s, loading: false, error: e.message })),
    );
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version, tick, ...deps]);
  return { ...state, reload: () => setTick((t) => t + 1) };
}
