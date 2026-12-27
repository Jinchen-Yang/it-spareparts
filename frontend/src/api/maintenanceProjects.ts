import { api } from "../api";

export interface MaintenanceProject {
  project_id: string;
  project_code: string;
  display_name: string;
  salesperson: string | null;
  salesperson_override_active: boolean;
  project_manager_id: string | null;
  /** 项目主档原值；空值表示未标注。 */
  business_type?: string | null;
  /** D-32：仅作提醒，不参与返还要求或收货计算。 */
  no_return_note?: string | null;
  /** 项目自定义纯文本备注，与免返标注分别保存。 */
  project_note?: string | null;
  /** 维保期限主数据（#39/#51）：可显示、可在面板编辑。 */
  period_from: string | null;
  period_to: string | null;
  lifecycle_status: string;
  is_active: boolean;
  version: number;
  /** 项目级可见账号（2026-08-25）：overview 载荷回显用。 */
  visible_usernames?: string[];
  /**
   * D-03：本人项目的负责人 / 持利润键的销售可传总表。稳定项目详情下发，与
   * master-workbook 上传门同一判定；展示板单卡 404 时面板靠它给上传入口。
   */
  can_edit_master_workbook?: boolean;
}

export interface MaintenanceProjectDirectory {
  rows: MaintenanceProject[];
  total: number;
  page: number;
  page_size: number;
  as_of: string;
  data_version: string;
}

export interface MaintenanceProjectOverview {
  project: MaintenanceProject;
}

export interface MaintenanceProjectCreateInput {
  project_code: string;
  display_name: string;
  project_manager_id?: string | null;
  reason: string;
}

export interface MaintenanceProjectUpdateInput {
  version: number;
  display_name?: string;
  salesperson?: string | null;
  /** 中文标准类型；空串显式清除，不传则保留。 */
  business_type?: string | null;
  /** 不传保留；null 或空白明确清除。最多 2,000 个字符。 */
  no_return_note?: string | null;
  /** 不传保留；null 或空白明确清除。最多 500 个字符。 */
  project_note?: string | null;
  project_manager_id?: string | null;
  /** 维保期限（#39/#51）：YYYY-MM-DD；起止整组提交。 */
  period_from?: string | null;
  period_to?: string | null;
  /** 项目级可见账号（2026-08-25）：整组同步；null=不调整。 */
  visible_usernames?: string[];
  reason: string;
}

export interface MaintenanceProjectLifecycleInput {
  version: number;
  reason: string;
}

export const listMaintenanceProjects = (params: {
  page?: number;
  page_size?: number;
  include_inactive?: boolean;
} = {}) =>
  api.get<MaintenanceProjectDirectory>("/maintenance/projects/stable", {
    params: { include_inactive: true, ...params },
  });

export const searchMaintenanceProjects = (body: {
  q: string;
  page?: number;
  page_size?: number;
  include_inactive?: boolean;
}) => api.post<MaintenanceProjectDirectory>(
  "/maintenance/projects/stable/search",
  { include_inactive: true, ...body },
);

export const getMaintenanceProject = (projectId: string) =>
  api.get<MaintenanceProjectOverview>(`/maintenance/projects/stable/${projectId}`);

export const createMaintenanceProject = (body: MaintenanceProjectCreateInput) =>
  api.post<MaintenanceProject>("/maintenance/projects/stable", body);

// When the request synchronizes viewers, PATCH returns account details.
// The overview endpoint still returns the list of usernames for the form.
export type MaintenanceProjectUpdateResult = Omit<MaintenanceProject, "visible_usernames"> & {
  visible_usernames?: { username: string; display_name: string | null }[];
};

export const updateMaintenanceProject = (
  projectId: string,
  body: MaintenanceProjectUpdateInput,
) => api.patch<MaintenanceProjectUpdateResult>(`/maintenance/projects/stable/${projectId}`, body);

export const archiveMaintenanceProject = (
  projectId: string,
  body: MaintenanceProjectLifecycleInput,
) => api.post<MaintenanceProject>(
  `/maintenance/projects/stable/${projectId}/archive`,
  body,
);

export const restoreMaintenanceProject = (
  projectId: string,
  body: MaintenanceProjectLifecycleInput,
) => api.post<MaintenanceProject>(
  `/maintenance/projects/stable/${projectId}/restore`,
  body,
);
