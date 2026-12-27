import PageHeader from "../../components/PageHeader";
import { useCallback, useContext, useEffect, useState } from "react";
import { App, Empty, Spin, Tabs } from "antd";
import type { Account, AccountsMeta } from "../../api/accounts";
import { getAccountsMeta, listAccounts } from "../../api/accounts";
import AccountsTab from "./AccountsTab";
import TemplatesTab from "./TemplatesTab";
import { UnifiedContext } from "../../UnifiedAccess";
import ModuleAccessTab from "./ModuleAccessTab";

export default function PermissionCenterPage() {
  const { message } = App.useApp();
  const membership = useContext(UnifiedContext);
  const [meta, setMeta] = useState<AccountsMeta | null>(null);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [a, m] = await Promise.all([listAccounts(), getAccountsMeta()]);
      setAccounts(a.data);
      setMeta(m.data);
    } catch {
      message.error("加载账号与权限数据失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  return (
    <>
      <PageHeader title="账号与权限中心" />
      {!meta ? (
        loading ? <Spin style={{ display: "block", margin: "80px auto" }} />
          : <Empty description="加载失败，请刷新重试" />
      ) : (
        <Tabs
          defaultActiveKey="accounts"
          items={[
            {
              key: "accounts",
              label: `账号（${accounts.length}）`,
              children: (
                <AccountsTab meta={meta} accounts={accounts} loading={loading} onChanged={load} />
              ),
            },
            {
              key: "templates",
              label: `职位模板（${meta.templates.length}）`,
              children: <TemplatesTab meta={meta} onChanged={load} />,
            },
            ...(membership?.manage === true ? [{
              key: "modules",
              destroyOnHidden: true,
              label: "模块授权",
              children: <ModuleAccessTab manager={membership} />,
            }] : []),
          ]}
        />
      )}
    </>
  );
}
