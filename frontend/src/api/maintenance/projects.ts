import { api } from "../../api";
import { normalizeOperationsDirectory, normalizeWorkspace } from "./normalizeProjects";
import { projectBase } from "./projectPath";
import type {
  MaintenanceProjectOperationsDirectory,
  MaintenanceManagerAssignment,
  MaintenanceProjectWorkspace,
} from "./projectTypes";

export interface MaintenanceOperationsListParams {
  page?: number;
  page_size?: number;
  q?: string;
  lifecycle?: string;
  reminder?: string;
  include_inactive?: boolean;
  owner_scope?: "me" | "all";
  task_type?: string;
  task_status?: "open" | "pending" | "completed";
  due_from?: string;
  due_to?: string;
}

export const listMaintenanceProjectOperations = (
  params: MaintenanceOperationsListParams = {},
  options: { signal?: AbortSignal } = {},
) => {
  const request = {
    ...params,
    q: params.q?.trim() || "",
    include_inactive: params.include_inactive ?? false,
  };
  const response = options.signal
    ? api.post<MaintenanceProjectOperationsDirectory>(
      "/maintenance/projects/stable/operations/search",
      request,
      { signal: options.signal },
    )
    : api.post<MaintenanceProjectOperationsDirectory>(
      "/maintenance/projects/stable/operations/search",
      request,
    );
  return response.then((result) => ({
    ...result,
    data: normalizeOperationsDirectory(result.data),
  }));
};

export interface MaintenanceManagerAccount {
  user_id: number;
  username: string;
  display_name: string | null;
  is_active: boolean;
}

export interface MaintenanceManagerAccountDirectory {
  rows: MaintenanceManagerAccount[];
  total: number;
  page: number;
  page_size: number;
}

export interface MaintenanceManagerAssignmentInput {
  user_id: number;
  expected_assignment_id?: string | null;
  expected_assignment_version?: number | null;
  /** 后端默认 false 兼容旧客户端；当前 UI 显式发送用户选择。 */
  sync_salesperson?: boolean;
  reason: string;
}

export const searchMaintenanceManagerAccounts = (
  input: { q?: string; page?: number; page_size?: number } = {},
  options: { signal?: AbortSignal } = {},
) => {
  const request = {
    q: input.q?.trim() || "",
    page: input.page ?? 1,
    page_size: input.page_size ?? 20,
  };
  return options.signal
    ? api.post<MaintenanceManagerAccountDirectory>(
      "/maintenance/project-manager-assignments/search",
      request,
      { signal: options.signal },
    )
    : api.post<MaintenanceManagerAccountDirectory>(
      "/maintenance/project-manager-assignments/search",
      request,
    );
};

export const assignMaintenanceProjectManager = (
  projectId: string,
  input: MaintenanceManagerAssignmentInput,
) => api.post<MaintenanceManagerAssignment>(
  `${projectBase(projectId)}/manager-assignment`,
  input,
);

export const archiveMaintenanceProjectManager = (
  assignmentId: string,
  input: { version: number; reason: string },
) => api.post<MaintenanceManagerAssignment>(
  `/maintenance/project-manager-assignments/${encodeURIComponent(assignmentId)}/archive`,
  input,
);

export interface MaintenanceWorkspaceParams {
  collection_page?: number;
  collection_page_size?: number;
  requisition_page?: number;
  requisition_page_size?: number;
  expense_page?: number;
  expense_page_size?: number;
}

export const getMaintenanceProjectWorkspace = (
  projectId: string,
  params: MaintenanceWorkspaceParams = {},
) =>
  api.get<MaintenanceProjectWorkspace>(`${projectBase(projectId)}/workspace`, { params })
    .then((response) => ({ ...response, data: normalizeWorkspace(response.data) }));
