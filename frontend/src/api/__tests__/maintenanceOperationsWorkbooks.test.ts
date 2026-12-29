import { get, post } from "./maintenanceOperations.fixtures";
import { describe, expect, it } from "vitest";
import {
  applyMaintenanceManagerWorkbook,
  applyMaintenanceProjectWorkbook,
  downloadMaintenanceManagerWorkbook,
  downloadMaintenanceProjectWorkbook,
  downloadMaintenanceWorkbookValidationErrors,
  getMaintenanceManagerWorkbookStatus,
  validateMaintenanceProjectWorkbook,
  validateMaintenanceManagerWorkbook,
} from "../maintenanceOperations";

describe("项目、项目经理及校验工作簿", () => {
  it("导出、校验并应用同一项目的全量四表工作簿", () => {
    const file = new File(["workbook"], "维保.xlsx", {
      type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    });

    downloadMaintenanceProjectWorkbook("project/1");
    validateMaintenanceProjectWorkbook("project/1", file);
    applyMaintenanceProjectWorkbook("project/1", {
      validation_token: "validation-1",
      data_version: "version-3",
    });

    expect(get).toHaveBeenCalledWith(
      "/maintenance/projects/stable/project%2F1/workbook",
      { responseType: "blob" },
    );
    expect(post).toHaveBeenNthCalledWith(
      1,
      "/maintenance/projects/stable/project%2F1/workbook/validate",
      expect.any(FormData),
      { timeout: 120000 },
    );
    const form = post.mock.calls[0][1] as FormData;
    expect(form.get("file")).toBe(file);
    expect(post).toHaveBeenNthCalledWith(
      2,
      "/maintenance/projects/stable/project%2F1/workbook/apply",
      { validation_token: "validation-1", data_version: "version-3" },
    );
  });

  it("按校验令牌下载工作簿错误明细", () => {
    downloadMaintenanceWorkbookValidationErrors("token/危险");

    expect(get).toHaveBeenCalledWith(
      "/maintenance/workbook-validations/token%2F%E5%8D%B1%E9%99%A9/errors.xlsx",
      { responseType: "blob" },
    );
  });
  it("项目经理 v3 工作簿固定走本人范围的下载、校验和应用入口", () => {
    const file = new File(["synthetic"], "manager-v3.xlsx");

    getMaintenanceManagerWorkbookStatus("2026-08");
    downloadMaintenanceManagerWorkbook("2026-08");
    validateMaintenanceManagerWorkbook("2026-08", file);
    applyMaintenanceManagerWorkbook({
      validation_token: "validation-v3",
      data_version: "data-v3",
    });

    expect(get).toHaveBeenNthCalledWith(
      1,
      "/maintenance/project-manager/workbooks/v3/status",
      { params: { report_month: "2026-08" } },
    );
    expect(get).toHaveBeenNthCalledWith(
      2,
      "/maintenance/project-manager/workbooks/v3",
      { params: { report_month: "2026-08" }, responseType: "blob" },
    );
    expect(post.mock.calls[0][0]).toBe(
      "/maintenance/project-manager/workbooks/v3/validate",
    );
    expect(post.mock.calls[0][1]).toBeInstanceOf(FormData);
    expect(post.mock.calls[0][2]).toEqual({
      params: { report_month: "2026-08" },
      timeout: 120000,
    });
    expect(post).toHaveBeenNthCalledWith(
      2,
      "/maintenance/project-manager/workbooks/v3/apply",
      { validation_token: "validation-v3", data_version: "data-v3" },
    );
  });
});
