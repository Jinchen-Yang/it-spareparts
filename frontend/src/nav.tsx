import { lazy } from "react";
import type { ComponentType, LazyExoticComponent, ReactNode } from "react";
import {
  AppstoreOutlined,
  BarChartOutlined,
  CloudUploadOutlined,
  DollarOutlined,
  FileSearchOutlined,
  FormatPainterOutlined,
  InboxOutlined,
  MobileOutlined,
  SettingOutlined,
  ShoppingOutlined,
  SolutionOutlined,
  TeamOutlined,
  TruckOutlined,
} from "@ant-design/icons";

/**
 * 导航单一真值源：路由、侧栏、页面标题都从这里生成。
 * stage=M2 的项只置灰展示，提醒业务方"这些在可选范围"，不挂页面。
 */
export interface NavItem {
  key: string;
  path: string;
  label: string;
  icon: ReactNode;
  stage: "M0" | "M1" | "M2";
  roles?: ("admin" | "operator" | "viewer")[];
  page?: LazyExoticComponent<ComponentType>;
}
export interface NavGroup {
  key: string;
  label: string;
  items: NavItem[];
}

export const NAV: NavGroup[] = [
  {
    key: "sell",
    label: "去卖",
    items: [
      { key: "ready", path: "/ready", label: "可领清单", icon: <ShoppingOutlined />, stage: "M0", page: lazy(() => import("./pages/ClaimBoardPage")) },
      { key: "mine", path: "/mine", label: "我领的", icon: <SolutionOutlined />, stage: "M0", page: lazy(() => import("./pages/MyClaimsPage")) },
    ],
  },
  {
    key: "dossier",
    label: "档案",
    items: [
      { key: "dossiers", path: "/dossiers", label: "档案列表", icon: <AppstoreOutlined />, stage: "M0", page: lazy(() => import("./pages/DossierListPage")) },
      { key: "import", path: "/import", label: "导入中心", icon: <CloudUploadOutlined />, stage: "M0", page: lazy(() => import("./pages/ImportCenterPage")) },
      { key: "upload", path: "/upload", label: "上传与收件箱", icon: <InboxOutlined />, stage: "M0", page: lazy(() => import("./pages/UploadInboxPage")) },
      { key: "dressing", path: "/dressing", label: "打扮工作台", icon: <FormatPainterOutlined />, stage: "M0", page: lazy(() => import("./pages/DressingBenchPage")) },
    ],
  },
  {
    key: "manage",
    label: "管理",
    items: [
      { key: "stats", path: "/stats", label: "统计", icon: <BarChartOutlined />, stage: "M1", page: lazy(() => import("./pages/StatsPage")) },
      { key: "settings", path: "/settings", label: "系统设置", icon: <SettingOutlined />, stage: "M0", roles: ["admin"], page: lazy(() => import("./pages/SettingsPage")) },
      { key: "accounts", path: "/accounts", label: "账号中心", icon: <TeamOutlined />, stage: "M0", roles: ["admin"], page: lazy(() => import("./pages/AccountsPage")) },
    ],
  },
  {
    key: "m2",
    label: "可选扩展（M2，未纳入）",
    items: [
      { key: "fulfil", path: "/m2/fulfil", label: "履约跟踪（已挂出 / 发货 / 售后）", icon: <TruckOutlined />, stage: "M2" },
      { key: "settle", path: "/m2/settle", label: "结算与回款", icon: <DollarOutlined />, stage: "M2" },
      { key: "board", path: "/m2/board", label: "老板看板", icon: <FileSearchOutlined />, stage: "M2" },
      { key: "mobile", path: "/m2/mobile", label: "手机端按件拍照", icon: <MobileOutlined />, stage: "M2" },
    ],
  },
];

export const DETAIL_ROUTES: { path: string; page: LazyExoticComponent<ComponentType> }[] = [
  { path: "/dossiers/:dossierId", page: lazy(() => import("./pages/DossierDetailPage")) },
  { path: "/dossiers/:dossierId/kit", page: lazy(() => import("./pages/KitPasteViewPage")) },
  { path: "/dossiers/:dossierId/dressing", page: lazy(() => import("./pages/DressingBenchPage")) },
];

export function findNavByPath(pathname: string): NavItem | undefined {
  const all = NAV.flatMap((g) => g.items);
  return all.find((i) => pathname === i.path || pathname.startsWith(i.path + "/"));
}
