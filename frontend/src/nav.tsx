import { lazy } from "react";
import type { ComponentType, LazyExoticComponent, ReactNode } from "react";
import {
  BarChartOutlined,
  CloudUploadOutlined,
  ControlOutlined,
  DashboardOutlined,
  DeploymentUnitOutlined,
  DollarOutlined,
  FundOutlined,
  FileSearchOutlined,
  FileSyncOutlined,
  InboxOutlined,
  LineChartOutlined,
  ProfileOutlined,
  FileDoneOutlined,
  RobotOutlined,
  ScheduleOutlined,
  SearchOutlined,
  SafetyCertificateOutlined,
  SettingOutlined,
  ShoppingCartOutlined,
  TeamOutlined,
  ToolOutlined,
  WarningOutlined,
} from "@ant-design/icons";
import { readMaintenanceCapabilities } from "./components/maintenance/maintenancePermissions";
import PresalesWorkLabel from "./components/workflow/PresalesWorkLabel";

/** 读登录时写入的权限快照（与 App.tsx readPerms 同源），供 visibleWhen 判断动作键。 */
export function readPermissionMap(): Record<string, boolean> {
  try {
    return JSON.parse(localStorage.getItem("permissions") || "{}");
  } catch {
    return {};
  }
}

/**
 * 导航单一真值源：路由、侧栏菜单、面包屑、页面标题都从这里生成。
 * 新增页面只改这一处，避免"菜单有入口但路由/权限没跟上"的漂移。
 *
 * P0 壳层约定：只挂现有页面，不放"敬请期待"的空菜单项。
 */

export interface NavItem {
  /** 菜单 key，沿用旧版 page 状态字符串，保证权限/习惯连续 */
  key: string;
  /** 路由路径（可刷新、可收藏、可分享） */
  path: string;
  label: string;
  /** 菜单内可附加动态角标，标题与面包屑仍使用 label。 */
  menuLabel?: ReactNode;
  icon: ReactNode;
  /** 后端 page_* 权限键；缺省且无 anyPerm 表示仅管理员可见（如账号管理） */
  perm?: string;
  /** 任一权限即可见（与 perm 互斥；perm 优先）：给"多个动作权限共享一个入口"的页面用。
   * 互通PN池管理页 manage / set_policy 两权限各管一半操作，任何一个开都必须能进页面。 */
  anyPerm?: string[];
  /** 组合权限可见性；用于必须同时满足多项数据与动作权限的业务入口。 */
  visibleWhen?: () => boolean;
  /** 服务端总闸与实名白名单共同签发的 Beta 能力。 */
  betaFeature?: "maintenance" | "replenishment" | "maintenance_boss";
  /** 账号快照显式门：admin 角色也不能绕过，必须快照里有对应 page_*。 */
  accountScoped?: boolean;
  page: LazyExoticComponent<ComponentType>;
  /** 与 page 共用同一 import() 工厂：当前路由或菜单悬停/聚焦时预取。 */
  load: () => Promise<{ default: ComponentType }>;
}

type NavGate = Pick<NavItem, "perm" | "anyPerm" | "visibleWhen" | "betaFeature" | "accountScoped">;

/** 菜单与详情路由共用的可见性。accountScoped 与后端 page_permission_allowed 一致，admin 不短路。 */
export function isNavItemAllowed(
  item: NavGate,
  role: string,
  perms: Record<string, boolean>,
  betaFeatures: Record<string, boolean>,
): boolean {
  if (item.betaFeature && betaFeatures[item.betaFeature] !== true) return false;
  const granted = item.visibleWhen
    ? item.visibleWhen()
    : item.perm
      ? !!perms[item.perm]
      : item.anyPerm
        ? item.anyPerm.some((key) => !!perms[key])
        : false;
  if (item.accountScoped) return granted;
  if (role === "admin") return true;
  return granted;
}

export interface NavGroup {
  key: string;
  /** 业务域分组标题；null = 顶部独立快捷入口（不属于任何业务域） */
  label: string | null;
  items: NavItem[];
}

// 路由级懒加载：每个页面独立 chunk，首包不再背 1.6MB。
// import() 工厂单独存一份（load 字段）供按访问意图预取，lazy 与预取共用模块缓存。
const loadBossBoard = () => import("./pages/BossBoardPage");
const loadPools = () => import("./pages/PoolsPage");
const loadPoolAnalysis = () => import("./pages/PoolAnalysisPage");
const loadPartSearch = () => import("./pages/PartSearchPage");
const loadModelParts = () => import("./pages/ModelPartsPage");
const loadProfit = () => import("./pages/ProfitPage");
const loadReplenishmentBeta = () => import("./pages/ReplenishmentBetaPage");
const loadSalesAnalytics = () => import("./pages/sales/analytics/SalesAnalyticsPage");
const loadPurchaseAnalysis = () => import("./pages/purchases/PurchaseAnalysisPage");
const loadInventoryAnalytics = () => import("./pages/inventoryAnalytics/InventoryAnalyticsPage");
const loadPurchaseAnalytics = () => import("./pages/purchases/analytics/PurchaseAnalyticsDashboard");
const loadPurchaseExceptions = () => import("./pages/purchases/PurchaseExceptionsPage");
const loadPurchaseRecords = () => import("./pages/purchases/PurchaseRecordsPage");
// 维保三页（2026-08-19 #267 增页）：主页项目卡墙 + 项目面板 + 需求单与同步。
const loadMaintenanceHome = () => import("./pages/maintenance/MaintenanceHomePage");
const loadMaintenanceAnalytics = () => import("./pages/maintenance/MaintenanceAnalyticsPage");
const loadMaintenanceDashboard = () =>
  import("./pages/maintenance/MaintenanceDashboardPage");
const loadMaintenanceProjectPanel = () =>
  import("./pages/maintenance/MaintenanceProjectPanelPage");
const loadMaintenanceDemands = () =>
  import("./pages/maintenance/MaintenanceDemandsPage");
const loadRepairOrders = () => import("./pages/maintenance/RepairOrdersPage");
const loadCyclePool = () => import("./pages/maintenance/CyclePoolPage");
const loadInventory = () => import("./pages/InventoryPage");
const loadImport = () => import("./pages/ImportPage");
const loadMasterData = () => import("./pages/MasterDataPage");
const loadGovernance = () => import("./pages/GovernancePage");
const loadPoolManagement = () => import("./pages/PoolManagementPage");
const loadChat = () => import("./pages/ChatPage");
const loadAccounts = () => import("./pages/AccountsPage");
const loadSystemSettings = () => import("./pages/SystemSettingsPage");
const loadInquiryList = () => import("./pages/presales/InquiryListPage");
const loadInquiryEditor = () => import("./pages/presales/InquiryEditorPage");
const loadInquiryDetail = () => import("./pages/presales/InquiryDetailPage");
const loadPresalesQuote = () => import("./pages/presales/ProcessPage");
const PresalesQuotePage = lazy(loadPresalesQuote);
const loadPresalesRedirect = () => import("./pages/presales/TaskRedirect");
const loadOfferNew = () => import("./pages/presales/OfferNewPage");
const loadPresalesLibrary = () => import("./pages/presales/LibraryPage");
const loadPresalesPool = () => import("./pages/presales/PoolPage");

const BossBoardPage = lazy(loadBossBoard);
const PoolsPage = lazy(loadPools);
const PoolAnalysisPage = lazy(loadPoolAnalysis);
const PartSearchPage = lazy(loadPartSearch);
const ModelPartsPage = lazy(loadModelParts);
const ProfitPage = lazy(loadProfit);
const ReplenishmentBetaPage = lazy(loadReplenishmentBeta);
const SalesAnalyticsPage = lazy(loadSalesAnalytics);
const PurchaseAnalysisPage = lazy(loadPurchaseAnalysis);
const InventoryAnalyticsPage = lazy(loadInventoryAnalytics);
const PurchaseAnalyticsPage = lazy(loadPurchaseAnalytics);

/** 销售 / 采购分析角色硬界（后端契约 §0/§9/§10.8）：仅 admin / boss 可访问——
 * 即便账号被显式授予页面键，后端也 403。菜单按角色过滤，不只按页面键，避免
 * 无效入口；同时保留页面键判定（显式撤销页面键的 boss 也不给入口）。
 * admin 在 App 层恒放行，visibleWhen 只对非 admin 生效。 */
const analyticsRoleGate = (perm: string) => () =>
  ["admin", "boss"].includes(localStorage.getItem("role") || "")
  && !!readPermissionMap()[perm];
const PurchaseExceptionsPage = lazy(loadPurchaseExceptions);
const PurchaseRecordsPage = lazy(loadPurchaseRecords);
const MaintenanceHomePage = lazy(loadMaintenanceHome);
const MaintenanceAnalyticsPage = lazy(loadMaintenanceAnalytics);
const MaintenanceDashboardPage = lazy(loadMaintenanceDashboard);
const MaintenanceProjectPanelPage = lazy(loadMaintenanceProjectPanel);
const MaintenanceDemandsPage = lazy(loadMaintenanceDemands);
const RepairOrdersPage = lazy(loadRepairOrders);
const CyclePoolPage = lazy(loadCyclePool);
const InventoryPage = lazy(loadInventory);
const ImportPage = lazy(loadImport);
const MasterDataPage = lazy(loadMasterData);
const GovernancePage = lazy(loadGovernance);
const PoolManagementPage = lazy(loadPoolManagement);
const ChatPage = lazy(loadChat);
const AccountsPage = lazy(loadAccounts);
const SystemSettingsPage = lazy(loadSystemSettings);
const InquiryListPage = lazy(loadInquiryList);
const InquiryEditorPage = lazy(loadInquiryEditor);
const InquiryDetailPage = lazy(loadInquiryDetail);
const PresalesRedirectPage = lazy(loadPresalesRedirect);
const OfferNewPage = lazy(loadOfferNew);
const PresalesLibraryPage = lazy(loadPresalesLibrary);
const PresalesPoolPage = lazy(loadPresalesPool);

// 组 key 加 grp- 前缀与 item key 隔离命名空间（防止将来改用 SubMenu 时 keyPath 相撞）
export const NAV_GROUPS: NavGroup[] = [
  {
    key: "grp-board",
    label: null,
    items: [
      { key: "boss", path: "/boss", label: "经营看板", icon: <DashboardOutlined />, perm: "page_boss_board", page: BossBoardPage, load: loadBossBoard },
    ],
  },
  {
    key: "grp-quick",
    label: null,
    items: [
      { key: "chat", path: "/chat", label: "AI 助手", icon: <RobotOutlined />, perm: "page_chat", page: ChatPage, load: loadChat },
    ],
  },
  {
    // 售前重设计（D-0046 / R 方案）：售前只留「询价」「报价」两个入口；
    // 旧的询价单列表、报价库、报价工作台、主动报价改为深链（DETAIL_ROUTES），不占菜单。
    key: "grp-presales",
    label: "售前系统",
    items: [
      { key: "presales-pool", path: "/presales/pool", label: "询价报价", menuLabel: <PresalesWorkLabel label="询价报价" />, icon: <FileSearchOutlined />, perm: "page_presales", page: PresalesPoolPage, load: loadPresalesPool },
    ],
  },
  {
    key: "grp-price-analysis",
    label: "价格分析",
    items: [
      { key: "pools", path: "/pools", label: "互通池", icon: <DollarOutlined />, perm: "page_pool_analysis", page: PoolsPage, load: loadPools },
    ],
  },
  {
    key: "grp-sales",
    label: "销售管理",
    items: [
      // 销售分析（D-41）：页面权限键与采购侧不对称（page_sales_analysis），
      // 模板仅 admin/boss；后端另有角色硬门（purchaser/readonly/sales 即便授权也 403），
      // 菜单按角色过滤（§10.8）；数据面遮蔽（金额/对账/客户）由后端按 data_* 键处理
      { key: "sales-analytics", path: "/sales/analytics", label: "销售分析", icon: <BarChartOutlined />, perm: "page_sales_analysis", visibleWhen: analyticsRoleGate("page_sales_analysis"), page: SalesAnalyticsPage, load: loadSalesAnalytics },
      { key: "parts", path: "/parts", label: "型号查询", icon: <SearchOutlined />, perm: "page_parts", page: PartSearchPage, load: loadPartSearch },
      { key: "profit", path: "/profit", label: "利润分析", icon: <LineChartOutlined />, perm: "page_profit", page: ProfitPage, load: loadProfit },
    ],
  },
  {
    key: "grp-purchase",
    label: "采购管理",
    items: [
      // 采购分析（D-39，客户需求 Round1）：仅老板/管理员（page_purchase_analytics 模板仅
      // boss，admin 由 App 层恒放行；后端本轮加角色硬门，菜单同口径按角色过滤 §9）；
      // 日期/分类/三口径 + 分组下钻。
      { key: "purchases-analytics", path: "/purchases/analytics", label: "采购分析", icon: <BarChartOutlined />, perm: "page_purchase_analytics", visibleWhen: analyticsRoleGate("page_purchase_analytics"), page: PurchaseAnalyticsPage, load: loadPurchaseAnalytics },
      // 原「采购分析」逐型号频次页（D-39 前已存在）更名「型号分析」，页面与口径不变。
      { key: "purchases-analysis", path: "/purchases/analysis", label: "型号分析", icon: <FundOutlined />, perm: "page_purchases", page: PurchaseAnalysisPage, load: loadPurchaseAnalysis },
      { key: "purchases-exceptions", path: "/purchases/exceptions", label: "采购异常", icon: <WarningOutlined />, perm: "page_purchases", page: PurchaseExceptionsPage, load: loadPurchaseExceptions },
      { key: "purchases-records", path: "/purchases/records", label: "采购明细", icon: <ShoppingCartOutlined />, perm: "page_purchases", page: PurchaseRecordsPage, load: loadPurchaseRecords },
    ],
  },
  {
    // 维保页面定稿（2026-08-19 #267 增「需求单与同步」）：①维保主页（项目卡墙）
    // ②需求单与同步（氚云快照上传 / 差异清单 / 作废恢复）③项目面板（详情路由，
    // 不占菜单）。旧的三代页面已随 2026-08-16 重设计删除，不再保留导航项。
    // 原始单据上传仍走 admin「数据中心 → 数据导入」（#42），不在本组。
    key: "grp-maintenance",
    label: "维保项目",
    items: [
      {
        key: "maintenance-home",
        path: "/maintenance",
        label: "维保主页",
        icon: <DashboardOutlined />,
        // 维保项目看板是正式功能，不挂 Beta（2026-08-17）：仅按权限展示；
        // 服务端 maintenance_boss_dashboard_enabled 保留为紧急回滚总闸。
        anyPerm: ["page_maintenance_boss", "page_maintenance"],
        page: MaintenanceHomePage,
        load: loadMaintenanceHome,
      },
      {
        key: "maintenance-analytics",
        path: "/maintenance/analytics",
        label: "数据分析",
        icon: <BarChartOutlined />,
        perm: "page_maintenance",
        page: MaintenanceAnalyticsPage,
        load: loadMaintenanceAnalytics,
      },
      {
        // 维保数据看板 MVP（D-0022/R33）：数量口径人人可见，金额随 data_profit。
        key: "maintenance-dashboard",
        path: "/maintenance/dashboard",
        label: "数据看板",
        icon: <FundOutlined />,
        perm: "page_maintenance",
        page: MaintenanceDashboardPage,
        load: loadMaintenanceDashboard,
      },
      {
        key: "maintenance-demands",
        path: "/maintenance/demands",
        label: "需求单与同步",
        icon: <FileSyncOutlined />,
        perm: "page_maintenance",
        page: MaintenanceDemandsPage,
        load: loadMaintenanceDemands,
      },
      {
        key: "repair-orders",
        path: "/maintenance/repair-orders",
        label: "检测与维修",
        icon: <ToolOutlined />,
        anyPerm: [
          "page_repair_order_sales",
          "page_repair_order_supervisor",
          "page_repair_order_manager",
          "page_repair_order_technician",
          "page_repair_order_tracker",
          "page_repair_order_disposition",
        ],
        accountScoped: true,
        page: RepairOrdersPage,
        load: loadRepairOrders,
      },
      {
        key: "cycle-pool",
        path: "/maintenance/cycle",
        label: "待修池",
        icon: <ToolOutlined />,
        anyPerm: [
          "page_cycle_repair",
          "page_cycle_manage",
          "page_cycle_wip",
        ],
        accountScoped: true,
        page: CyclePoolPage,
        load: loadCyclePool,
      },
      // 补库申请是维保业务动作（业务指示 2026-08-17 迁出销售组）：
      // 权限/betaFeature/页面不变，仅归组与路径；旧 /sales/replenishment-beta 有重定向
      { key: "replenishment-beta", path: "/maintenance/replenishment", label: "补库申请", icon: <ShoppingCartOutlined />, perm: "page_replenishment_beta", betaFeature: "replenishment", page: ReplenishmentBetaPage, load: loadReplenishmentBeta },
    ],
  },
  {
    key: "grp-stock",
    label: "库存管理",
    items: [
      { key: "inventory", path: "/inventory", label: "库存查询", icon: <InboxOutlined />, perm: "page_inventory", page: InventoryPage, load: loadInventory },
      { key: "inventory-analytics", path: "/inventory/analytics", label: "库存管理分析", icon: <BarChartOutlined />, perm: "page_inventory_analytics", accountScoped: true, page: InventoryAnalyticsPage, load: loadInventoryAnalytics },
    ],
  },
  {
    key: "grp-data",
    label: "数据中心",
    items: [
      { key: "import", path: "/import", label: "数据导入", icon: <CloudUploadOutlined />, perm: "page_import", page: ImportPage, load: loadImport },
      { key: "master", path: "/master", label: "备件主数据", icon: <ProfileOutlined />, perm: "page_master_data", page: MasterDataPage, load: loadMasterData },
      { key: "model-parts", path: "/model-parts", label: "机型备件池", icon: <DeploymentUnitOutlined />, perm: "page_parts", page: ModelPartsPage, load: loadModelParts },
      { key: "governance", path: "/governance", label: "数据治理", icon: <ControlOutlined />, perm: "page_governance", page: GovernancePage, load: loadGovernance },
      // 池维护（action_pool_manage）与约束价设置（action_pool_set_policy）是两种独立授权：
      // 任一权限都必须能进页面（页面内再按各自权限开放对应操作区）
      { key: "pool-mgmt", path: "/pool-management", label: "互通PN池管理", icon: <DeploymentUnitOutlined />, anyPerm: ["action_pool_manage", "action_pool_set_policy"], page: PoolManagementPage, load: loadPoolManagement },
    ],
  },
  {
    key: "grp-admin",
    label: "管理中心",
    items: [
      // 权限中心 v2：入口由 page_accounts 键驱动（admin 在 App 层恒短路通过，行为不变）；
      // 管理员可把「查看」受控委派给骨干员工，写操作另需 action_account_manage（后端把关）
      { key: "accounts", path: "/accounts", label: "账号与权限", icon: <TeamOutlined />, perm: "page_accounts", page: AccountsPage, load: loadAccounts },
      // 不绑定可委派的 page_* 键：系统级业务默认值只能由 admin 看到入口和注册路由。
      // 项目成本页读取默认值仍由后端 page_maintenance 把关。
      { key: "system-settings", path: "/system-settings", label: "系统设置", icon: <SettingOutlined />, page: SystemSettingsPage, load: loadSystemSettings },
    ],
  },
];

export const NAV_ITEMS: NavItem[] = NAV_GROUPS.flatMap((g) => g.items);

/**
 * 带参详情路由（不进侧栏菜单，可深链/刷新/前进后退）。
 * menuKey 指向所属菜单项：详情页打开时侧栏仍高亮母页、面包屑挂在母页之下。
 * perm 与母页一致——注册与菜单可见性共用同一权限门，不越权暴露详情路由。
 */
export interface DetailRoute {
  key: string;
  /** react-router 带参路径，如 /pool-analysis/:groupId */
  path: string;
  /** 匹配当前地址用（menu 高亮/标题/面包屑），与 path 的参数段对应 */
  pattern: RegExp;
  label: string;
  /** 与母页同门；anyPerm 用于「任一权限即可进」的入口（如维保展示板）。 */
  perm?: string;
  anyPerm?: string[];
  betaFeature?: "maintenance" | "replenishment" | "maintenance_boss";
  menuKey: string;
  page: LazyExoticComponent<ComponentType>;
  load: () => Promise<{ default: ComponentType }>;
}

export const DETAIL_ROUTES: DetailRoute[] = [
  { key: "presales-inquiries", path: "/presales/inquiries", pattern: /^\/presales\/inquiries$/, label: "询价单", perm: "page_presales", menuKey: "presales-pool", page: InquiryListPage, load: loadInquiryList },
  { key: "presales-library", path: "/presales/library", pattern: /^\/presales\/library$/, label: "报价库", perm: "page_presales", menuKey: "presales-pool", page: PresalesLibraryPage, load: loadPresalesLibrary },
  { key: "presales-offers-new", path: "/presales/offers/new", pattern: /^\/presales\/offers\/new$/, label: "主动报价", perm: "page_presales", menuKey: "presales-pool", page: OfferNewPage, load: loadOfferNew },
  { key: "presales-inquiry-new", path: "/presales/inquiries/new", pattern: /^\/presales\/inquiries\/new$/, label: "新建询价", perm: "page_presales", menuKey: "presales-pool", page: InquiryEditorPage, load: loadInquiryEditor },
  { key: "presales-inquiry-edit", path: "/presales/inquiries/:id/edit", pattern: /^\/presales\/inquiries\/\d+\/edit$/, label: "编辑询价", perm: "page_presales", menuKey: "presales-pool", page: InquiryEditorPage, load: loadInquiryEditor },
  { key: "presales-inquiry-detail", path: "/presales/inquiries/:id", pattern: /^\/presales\/inquiries\/\d+$/, label: "询价详情", perm: "page_presales", menuKey: "presales-pool", page: InquiryDetailPage, load: loadInquiryDetail },
  { key: "presales-quote", path: "/presales/workbench/:id", pattern: /^\/presales\/workbench\/\d+$/, label: "填写报价", perm: "page_presales", menuKey: "presales-pool", page: PresalesQuotePage, load: loadPresalesQuote },
  { key: "presales-task-process", path: "/presales/tasks/:id", pattern: /^\/presales\/tasks\/\d+$/, label: "报价工作台", perm: "page_presales", menuKey: "presales-pool", page: PresalesRedirectPage, load: loadPresalesRedirect },
  {
    // 项目面板：从项目卡「进入面板」进来，不占导航项（菜单只挂主页 + 需求单与同步）
    key: "maintenance-project-panel",
    path: "/maintenance/projects/:projectId",
    pattern: /^\/maintenance\/projects\/[^/]+$/,
    label: "项目面板",
    anyPerm: ["page_maintenance_boss", "page_maintenance"],
    menuKey: "maintenance-home",
    page: MaintenanceProjectPanelPage,
    load: loadMaintenanceProjectPanel,
  },
  {
    key: "pool-analysis",
    path: "/pool-analysis/:groupId",
    pattern: /^\/pool-analysis\/\d+$/,
    label: "池分析详情",
    perm: "page_pool_analysis",
    menuKey: "pools",
    page: PoolAnalysisPage,
    load: loadPoolAnalysis,
  },
];

/** 找到 path 对应的详情路由（正则匹配参数段） */
export function matchDetailRoute(pathname: string): DetailRoute | undefined {
  return DETAIL_ROUTES.find((r) => r.pattern.test(pathname));
}

/**
 * 旧路径 → 新路径的兼容重定向：老收藏 / 老外链仍能落到正确页面。
 * from 需与 perm 权限门一致——无权限时 App 层不注册该重定向，交给 * 回 home。
 */
export interface NavRedirect { from: string; to: string; perm?: string }
export const NAV_REDIRECTS: NavRedirect[] = [
  // D-0052：询价、报价、工作台合并为共享池一个页面
  { from: "/presales/ask", to: "/presales/pool", perm: "page_presales" },
  { from: "/presales/quote", to: "/presales/pool", perm: "page_presales" },
  { from: "/presales/workbench", to: "/presales/pool", perm: "page_presales" },
  { from: "/presales/tasks", to: "/presales/pool", perm: "page_presales" },
  // 采购拆分：旧 /purchases 收藏跳到默认采购子页（采购分析）
  { from: "/purchases", to: "/purchases/analysis", perm: "page_purchases" },
  // 补库申请迁维保组（2026-08-17）：旧销售组路径的收藏/外链自动跳新址
  { from: "/sales/replenishment-beta", to: "/maintenance/replenishment",
    perm: "page_replenishment_beta" },
  // 集成期曾使用 /maintenance/legacy；发布 Beta 后恢复 /maintenance 为稳定版默认入口。
  { from: "/maintenance/legacy", to: "/maintenance", perm: "page_maintenance" },
  // 2026-08-16 页面重设计：22 页收敛为 2 页，旧页面代码已删除。老收藏/老外链
  // 一律回维保主页，不留空白页（#44 直接替换上线）。注意 /maintenance/demands
  // 已由 #267 重建为正式页面（需求单与同步），不在此重定向清单里。
  ...[
    "/maintenance/downloads", "/maintenance/reminders",
    "/maintenance/boss", "/maintenance/boss/projects", "/maintenance/boss/uploads",
    "/maintenance/boss/master",
    "/maintenance/beta/workbench", "/maintenance/beta/sales-dashboard",
    "/maintenance/beta/projects", "/maintenance/beta/updates",
    "/maintenance/beta/project-manager/monthly-workbook",
    "/maintenance/beta/acceptance", "/maintenance/beta/collection-reminders",
    "/maintenance/beta/project-master", "/maintenance/beta/project-master/source-orders",
    "/maintenance/beta/demands", "/maintenance/beta/warehouse",
    "/maintenance/beta/cost-refill", "/maintenance/beta/migration",
    "/maintenance/project-master", "/maintenance/project-master/source-orders",
    "/maintenance/warehouse",
    "/maintenance/project-manager/monthly-workbook", "/maintenance/acceptance",
    "/maintenance/updates", "/maintenance/cost-refill", "/maintenance/migration",
  ].map((from) => ({ from, to: "/maintenance", perm: "page_maintenance" })),
];

/** 找到 path 对应的导航项（精确匹配；路由也按精确注册，加子路由时两处一起改） */
export function matchNavItem(pathname: string): NavItem | undefined {
  return NAV_ITEMS.find((it) => pathname === it.path);
}

// 旧版横向菜单的排列序——默认落地页兜底必须按这个序取第一个可见项，
// 保证与重构前"零行为变化"（旧逻辑：page_parts 优先，否则 menu[0]）。
// 采购从单页拆成三页后，兜底代表项 = 采购分析（默认采购落地页）。
const LEGACY_ORDER = [
  "import", "parts", "purchases-analysis", "chat", "profit",
  "maintenance", "inventory", "master", "governance", "accounts",
];

/** 登录后默认落地页：优先型号查询；否则按旧菜单序取第一个可见项 */
export function defaultPath(allowed: NavItem[]): string {
  const byKey = new Map(allowed.map((it) => [it.key, it]));
  if (byKey.has("parts")) return byKey.get("parts")!.path;
  for (const key of LEGACY_ORDER) {
    const it = byKey.get(key);
    if (it) return it.path;
  }
  return allowed[0]?.path || "/parts";
}
