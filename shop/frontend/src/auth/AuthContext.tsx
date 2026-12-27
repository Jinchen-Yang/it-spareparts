import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, getSession, login, logout, onUnauthorized, setCsrfToken, type Session, type User } from "../api";

type AuthStatus = "checking" | "authenticated" | "anonymous" | "error" | "logging_out" | "logout_error";
interface AuthState {
  status: AuthStatus;
  user: User | null;
  notice: string | null;
  signIn: (username: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
  retry: () => void;
  updateCurrentUser: (user: User) => void;
  expireSession: (message?: string) => void;
}

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<AuthStatus>("checking");
  const [user, setUser] = useState<User | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const userRef = useRef<User | null>(null);

  const acceptSession = useCallback((session: Session) => {
    setCsrfToken(session.csrf_token);
    userRef.current = session.user;
    setUser(session.user);
    setNotice(null);
    setStatus("authenticated");
  }, []);

  const clearUser = useCallback(() => {
    userRef.current = null;
    setUser(null);
  }, []);

  useEffect(() => {
    onUnauthorized(() => {
      if (userRef.current) setNotice("登录已失效，请重新登录。");
      clearUser();
      setCsrfToken(null);
      setStatus("anonymous");
    });
    return () => onUnauthorized(null);
  }, [clearUser]);

  useEffect(() => {
    const controller = new AbortController();
    setStatus("checking");
    getSession(controller.signal)
      .then((session) => {
        if (!controller.signal.aborted) acceptSession(session);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        clearUser();
        setCsrfToken(null);
        if (error instanceof ApiError && error.status === 401) {
          setStatus("anonymous");
        } else {
          setNotice(error instanceof Error ? error.message : "无法连接服务");
          setStatus("error");
        }
      });
    return () => controller.abort();
  }, [attempt, acceptSession, clearUser]);

  async function signIn(username: string, password: string) {
    acceptSession(await login({ username: username.trim(), password }));
  }

  async function signOut() {
    const isRetry = status === "logout_error";
    clearUser();
    setNotice(null);
    setStatus("logging_out");
    try {
      if (isRetry) {
        const session = await getSession();
        setCsrfToken(session.csrf_token);
      }
      await logout();
      setStatus("anonymous");
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        setStatus("anonymous");
      } else {
        setNotice("本页内容已清除，但退出尚未完成。请检查网络后重试退出。");
        setStatus("logout_error");
      }
    } finally {
      setCsrfToken(null);
    }
  }

  function updateCurrentUser(value: User) {
    if (userRef.current?.id === value.id) {
      const current = { ...value, inventree_enabled: value.inventree_enabled ?? userRef.current.inventree_enabled,
        inventree_backend: value.inventree_backend ?? userRef.current.inventree_backend };
      userRef.current = current;
      setUser(current);
    }
  }

  function expireSession(message = "登录已失效，请重新登录。") {
    clearUser();
    setCsrfToken(null);
    setNotice(message);
    setStatus("anonymous");
  }

  return (
    <AuthContext.Provider value={{ status, user, notice, signIn, signOut, retry: () => setAttempt((value) => value + 1), updateCurrentUser, expireSession }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useWarehouseRole() {
  const user = useContext(AuthContext)?.user;
  return user?.inventree_enabled ? user.role : null;
}

export function useAuth() {
  const auth = useContext(AuthContext);
  if (!auth) throw new Error("登录上下文未初始化");
  return auth;
}

export function useLocalStock() {
  const user = useContext(AuthContext)?.user;
  return !!user?.inventree_enabled && user.inventree_backend === "shop";
}
