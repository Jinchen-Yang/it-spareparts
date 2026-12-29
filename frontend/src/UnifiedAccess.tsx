import { createContext, useEffect, useState, type ReactNode } from "react";
import { Alert, Button, Result, Spin } from "antd";
import type { AxiosError } from "axios";
import ChangePasswordModal from "./components/ChangePasswordModal";
import { acknowledgeLoginNotice, getMembership, type Membership } from "./api/unified";
import { openShop, shopReturnPath } from "./shopNavigation";

export const UnifiedContext = createContext<(Membership & { clearSession: () => void }) | null>(null);

function transientFailure(error: unknown) {
  const { response, code } = (error ?? {}) as AxiosError;
  return response ? response.status >= 500 && response.status < 600
    : code === "ERR_NETWORK" || code === "ECONNABORTED" || code === "ETIMEDOUT";
}

function LoginNotice({ username, token, onConfirmed, logout }: {
  username: string;
  token: string;
  onConfirmed: () => void;
  logout: () => void;
}) {
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const confirm = async () => {
    if (saving || localStorage.getItem("token") !== token) return;
    setSaving(true);
    setFailed(false);
    try {
      const { status } = await acknowledgeLoginNotice(token);
      if (status !== 204) throw Error();
      if (localStorage.getItem("token") === token) onConfirmed();
    } catch {
      setSaving(false);
      setFailed(true);
    }
  };

  return <Result status="info" title="主站和电商子公司的账号已合并"
    subTitle={<div style={{ color: "inherit", overflowWrap: "anywhere" }}>
      <p>已保留登录账号 <strong>{username}</strong> 和本次登录使用的密码。</p>
      <p>另一套登录凭据已停用。以后请用保留的账号和密码登录。</p>
      {failed && <Alert type="error" showIcon message="未能保存确认，请重试。" />}
    </div>}
    extra={[
      <Button key="confirm" type="primary" loading={saving} onClick={confirm}>
        {failed ? "重试确认" : "我知道了，继续"}
      </Button>,
      <Button key="logout" disabled={saving} onClick={logout}>退出登录</Button>,
    ]} />;
}

export default function UnifiedAccess({ token, clearSession, logout, onToken, children }: {
  token: string;
  clearSession: () => void;
  logout: () => void;
  onToken: (token: string) => void;
  children: ReactNode;
}) {
  const [membership, setMembership] = useState<Membership>();
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  const passwordPage = window.location.pathname === "/change-password";
  const next = passwordPage || window.location.pathname === "/"
    ? shopReturnPath(new URLSearchParams(window.location.search).get("next")) : null;

  useEffect(() => {
    let request = 0;
    let decision = 0;
    const refresh = async () => {
      const current = ++request;
      // 聚焦和切回前台可能同时发起核验。只有更晚的明确结果可覆盖拒绝。
      const accept = (denied = false) => current > decision && (denied || current === request)
        && token === localStorage.getItem("token");
      try {
        const { data } = await getMembership();
        if (!accept(!passwordPage && data?.itsp !== true)) return;
        if (data?.itsp !== true && data?.shop !== true) throw Error();
        if (data.login_notice === true && !data.login_notice_username?.trim()) throw Error();
        decision = current;
        if (!data.login_notice && !passwordPage && data.shop === true && (next || data.itsp !== true)) {
          setMembership(undefined);
          setFailed(false);
          openShop(next || "/shop/");
          return;
        }
        setMembership(data);
        setFailed(false);
      } catch (error) {
        const transient = transientFailure(error);
        if (!accept(!transient)) return;
        // App 按 token 重新挂载本组件。短暂断网时只保留本会话已核验的页面和表单。
        if (!transient) {
          decision = current;
          setMembership(undefined);
        }
        setFailed(true);
      }
    };
    const onVisible = () => { if (document.visibilityState === "visible") void refresh(); };
    const onRestore = (event: PageTransitionEvent) => { if (event.persisted) void refresh(); };
    void refresh();
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("pageshow", onRestore);
    return () => {
      decision = ++request;
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("pageshow", onRestore);
    };
  }, [token, retry, passwordPage, next]);

  const retryCheck = () => { setFailed(false); setRetry((n) => n + 1); };
  if (failed && !membership) {
    return <Result status="warning" title="暂时无法确认模块权限" subTitle="请重试，或联系管理员检查账号设置。"
      extra={[
        <Button key="retry" type="primary" aria-label="重试" onClick={retryCheck}>重试</Button>,
        <Button key="logout" onClick={logout}>退出登录</Button>,
      ]} />;
  }
  if (!membership) return <Spin fullscreen tip="正在核对模块权限…" />;
  if (membership.login_notice && membership.login_notice_username) {
    return <LoginNotice token={token} username={membership.login_notice_username} logout={logout}
      onConfirmed={() => { setMembership(undefined); retryCheck(); }} />;
  }
  const back = () => {
    if (membership.shop === true) openShop(next || "/shop/");
    else window.location.replace("/");
  };
  return <UnifiedContext.Provider value={{ ...membership, clearSession }}>
    {failed && <Alert type="warning" showIcon message="模块权限暂时无法刷新，已保留当前页面。"
      action={<Button size="small" onClick={retryCheck}>重试核验</Button>} />}
    {passwordPage ? <ChangePasswordModal open onClose={back} onChanged={onToken} /> : children}
  </UnifiedContext.Provider>;
}
