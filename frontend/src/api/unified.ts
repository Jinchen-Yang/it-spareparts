import { api } from "../api";

export interface Membership {
  id: number;
  itsp: boolean;
  shop: boolean;
  shop_admin: boolean;
  manage: boolean;
  login_notice?: boolean;
  login_notice_username?: string;
}

export interface ShopUser {
  id: string;
  username: string;
  display_name: string;
  role: "user" | "admin";
  active: boolean;
  can_view_purchase: boolean;
}

export interface Person {
  id: number;
  username: string;
  display_name: string | null;
  role: string;
  is_active: boolean;
  pending: boolean;
  itsp: boolean;
  shop: boolean;
  shop_user: ShopUser | null;
  version: number;
}

export interface Directory {
  people: Person[];
  available: ShopUser[];
}

export interface ModuleGrant {
  version: number;
  confirm_inactive?: boolean;
  itsp: boolean;
  shop: boolean;
  shop_user_id: string | null;
  shop_role: ShopUser["role"];
  can_view_purchase: boolean;
}

export const getMembership = () => api.get<Membership>("/unified/me", { timeout: 15000 });
// 与通知展示时的身份绑定，避免请求拦截器在切换账号后改用新令牌。
export const acknowledgeLoginNotice = (token: string) =>
  api.post("/unified/login-notice/ack", undefined, {
    headers: { Authorization: `Bearer ${token}` }, timeout: 15000,
  });
export const logoutUnified = () => api.post("/unified/logout", null, { timeout: 15000 });
export const getDirectory = () => api.get<Directory>("/unified/people");
export const grantModules = (id: number, grant: ModuleGrant) =>
  api.put<Person>(`/unified/people/${id}`, grant);
