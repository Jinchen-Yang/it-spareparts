import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, getSession, login, logout, onUnauthorized, setCsrfToken, type Session, type User } from "../api";
import { bindMainSession } from "../api/client";
import { replacePage, unifiedMode } from "../deployment";
import { logoutMainSession, resetLoginRedirect, verifyMainSession, type MainAccess } from "./mainSession";

type AuthStatus = "checking" | "authenticated" | "anonymous" | "error" | "logging_out" | "logout_error";
interface AuthState {
  status: AuthStatus;
  user: User | null;
  mainAccess?: MainAccess;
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
  const [mainAccess, setMainAccess] = useState<MainAccess>();
  const [notice, setNotice] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const userRef = useRef<User | null>(null);
  const [mainToken] = useState(() => unifiedMode ? localStorage.getItem("token") : null);
  const signingOut = useRef(false);

  const acceptSession = useCallback((session: Session, access?: MainAccess) => {
    if (unifiedMode) resetLoginRedirect();
    setCsrfToken(session.csrf_token);
    userRef.current = session.user;
    setUser(session.user);
    setMainAccess(access);
    setNotice(null);
    setStatus("authenticated");
  }, []);

  const clearUser = useCallback(() => {
    userRef.current = null;
    setUser(null);
    setMainAccess(undefined);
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
    const dropIdentity = () => {
      controller.abort();
      clearUser();
      setCsrfToken(null);
      setStatus("anonymous");
    };
    const checkIdentity = () => {
      if (localStorage.getItem("token") !== mainToken && !signingOut.current) dropIdentity();
    };
    let latest = 0;
    let confirmed = 0;
    const refresh = async () => {
      checkIdentity();
      if (!mainToken || !userRef.current || signingOut.current || controller.signal.aborted) return;
      const current = ++latest;
      const active = () => !controller.signal.aborted && !signingOut.current && userRef.current
        && localStorage.getItem("token") === mainToken;
      try {
        const access = await verifyMainSession(mainToken, controller.signal);
        if (active() && current === latest) {
          confirmed = current;
          setMainAccess(access);
        }
      } catch (error) {
        // 同一会话短暂断网时保留草稿。较晚请求的 503 不能掩盖已确认的撤权。
        if (active() && current > confirmed && error instanceof ApiError && [401, 403].includes(error.status)) {
          dropIdentity();
        }
      }
    };
    const visible = () => { if (document.visibilityState === "visible") void refresh(); };
    if (unifiedMode) {
      bindMainSession(mainToken);
      if (!mainToken || localStorage.getItem("token") !== mainToken) {
        setStatus("anonymous");
        return;
      }
      window.addEventListener("storage", checkIdentity);
      window.addEventListener("pageshow", refresh);
      window.addEventListener("focus", refresh);
      document.addEventListener("visibilitychange", visible);
    }
    setStatus("checking");
    getSession(controller.signal)
      .then(async (session) => {
        if (controller.signal.aborted) return;
        const access = mainToken ? await verifyMainSession(mainToken, controller.signal) : undefined;
        if (unifiedMode) checkIdentity();
        if (!controller.signal.aborted) acceptSession(session, access);
      })
      .catch((error: unknown) => {
        if (unifiedMode) checkIdentity();
        if (controller.signal.aborted) return;
        clearUser();
        setCsrfToken(null);
        if (error instanceof ApiError && (error.status === 401 || (unifiedMode && error.status === 403))) {
          setStatus("anonymous");
        } else {
          setNotice(error instanceof Error ? error.message : "无法连接服务");
          setStatus("error");
        }
      });
    return () => {
      controller.abort();
      window.removeEventListener("storage", checkIdentity);
      window.removeEventListener("pageshow", refresh);
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [attempt, acceptSession, clearUser, mainToken]);

  async function signIn(username: string, password: string) {
    if (unifiedMode) return;
    acceptSession(await login({ username: username.trim(), password }));
  }

  async function signOut() {
    const isRetry = status === "logout_error";
    clearUser();
    setNotice(null);
    setStatus("logging_out");
    try {
      if (unifiedMode) {
        signingOut.current = true;
        setCsrfToken(null);
        if (mainToken) await logoutMainSession(mainToken);
        resetLoginRedirect();
        replacePage("/");
        return;
      }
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
    <AuthContext.Provider value={{ status, user, mainAccess, notice, signIn, signOut, retry: () => setAttempt((value) => value + 1), updateCurrentUser, expireSession }}>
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
