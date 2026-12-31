import { describe, expect, it } from "vitest";
import { APP_VERSION, CHANGELOG, LATEST } from "../version";

it("维修分库公告说明参考数量和不同派工路径", () => {
  const note = CHANGELOG.find(entry => entry.version === "1.54.0")!.items.join("");
  expect(note).toMatch(/参考/);
  expect(note).toMatch(/委内总管.*工程师/);
  expect(note).toMatch(/委外.*跟进人/);
});

describe("v1.35.0 release notes (archived)", () => {
  it("publishes project-level spend, master salesperson semantics and wall URL state", () => {
    const v135 = CHANGELOG.find((entry) => entry.version === "1.35.0")!;
    expect(v135.date).toBe("2026-09-17");
    const notes = v135.items.join("\n");
    expect(notes).toMatch(/按项目汇总/);
    expect(notes).toMatch(/项目主档优先/);
    expect(notes).toMatch(/写入网址/);
  });
});

describe("v1.34.0 release notes (archived)", () => {
  it("publishes the spend breakdown tab with granularity and salesperson views", () => {
    const v134 = CHANGELOG.find((entry) => entry.version === "1.34.0")!;
    expect(v134.date).toBe("2026-09-17");
    const notes = v134.items.join("\n");
    expect(notes).toMatch(/开支统计/);
    expect(notes).toMatch(/按天\/周\/月\/年分桶/);
    expect(notes).toMatch(/按销售汇总/);
    expect(notes).toMatch(/拆改配服务/);
  });
});

describe("v1.33.0 release notes (archived)", () => {
  it("publishes full-field analytics filters and the refit business type", () => {
    const v133 = CHANGELOG.find((entry) => entry.version === "1.33.0")!;
    expect(v133.date).toBe("2026-09-16");
    const notes = v133.items.join("\n");
    expect(notes).toMatch(/全字段筛选/);
    expect(notes).toMatch(/拆改配服务/);
    expect(notes).toMatch(/重置一键清空/);
  });
});

describe("v1.32.0 release notes (archived)", () => {
  it("publishes contact visibility and project-classified analytics", () => {
    const v132 = CHANGELOG.find((entry) => entry.version === "1.32.0")!;
    expect(v132.date).toBe("2026-09-16");
    const notes = v132.items.join("\n");
    expect(notes).toMatch(/收货地址、联系人、电话/);
    expect(notes).toMatch(/客户信息权限/);
    expect(notes).toMatch(/当前所属项目/);
    expect(notes).toMatch(/刷新保留筛选/);
  });
});

describe("v1.31.0 release notes (archived)", () => {
  it("describes business-type editing and persistent collapsible filters", () => {
    const v131 = CHANGELOG.find((entry) => entry.version === "1.31.0")!;
    expect(v131.date).toBe("2026-09-15");
    expect(v131.items.join("\n")).toMatch(/业务类型下拉/);
    expect(v131.items.join("\n")).toMatch(/展开与收起/);
    expect(v131.items.join("\n")).toMatch(/排序不计入条件/);
  });
});

describe("v1.29.0 release notes (archived)", () => {
  const v129 = CHANGELOG.find((entry) => entry.version === "1.29.0")!;
  it("publishes the business-type filter and the workbook rebase fixes", () => {
    expect(LATEST).toBe(CHANGELOG[0]);
    expect(LATEST.version).toBe(APP_VERSION);
    expect(v129.date).toBe("2026-09-08");

    const notes = v129.items.join("\n");
    expect(notes).toMatch(/业务类型/);
    expect(notes).toMatch(/整体维保/);
    expect(notes).toMatch(/叠加/);
    expect(notes).toMatch(/未标注/);
    expect(notes).toMatch(/不会被悄悄挡掉|整面变空/);
    expect(notes).toMatch(/所见即所得/);
    // 两条 P1 数据正确性修复必须写进用户可见日志
    expect(notes).toMatch(/悄悄改回旧值/);
    expect(notes).toMatch(/两条都不入账/);
  });
});

describe("v1.28.1 release notes (archived)", () => {
  const v1281 = CHANGELOG.find((entry) => entry.version === "1.28.1")!;

  it("keeps site date parsing and automatic numbering", () => {
    expect(v1281).toBeDefined();
    expect(v1281.date).toBe("2026-09-09");
    const notes = v1281.items.join("\n");
    expect(notes).toMatch(/Excel 数值日期/);
    expect(notes).toMatch(/自动编号/);
    expect(notes).toMatch(/重复回传不重复入账/);
    expect(notes).toMatch(/重新下载总表/);
  });
});

describe("v1.28.0 release notes (archived)", () => {
  const v128 = CHANGELOG.find((entry) => entry.version === "1.28.0")!;

  it("kept the payment-complete card wall bucket", () => {
    expect(v128).toBeDefined();
    expect(v128.date).toBe("2026-09-04");
    const notes = v128.items.join("\n");
    expect(notes).toMatch(/回款已完成/);
    expect(notes).toMatch(/不再出现在进行中\/已结束\/期限缺失/);
    expect(notes).toMatch(/同一口径/);
    expect(notes).toMatch(/合同财务权限/);
  });
});

describe("v1.27.0 release notes (archived)", () => {
  const v127 = CHANGELOG.find((entry) => entry.version === "1.27.0")!;

  it("keeps the full workbook editing release (2026-09-02)", () => {
    expect(v127.date).toBe("2026-09-02");
    const notes = v127.items.join("\n");
    expect(notes).toMatch(/全量修改/);
    expect(notes).toMatch(/行级判定/);
    expect(notes).toMatch(/强制接管/);
    expect(notes).toMatch(/负责人与销售/);
    expect(notes).toMatch(/逐字段/);
  });
});

describe("v1.26.0 release notes (archived)", () => {
  const v126 = CHANGELOG.find((entry) => entry.version === "1.26.0")!;

  it("keeps acceptance attachment openness and uploader names (2026-08-31)", () => {
    expect(v126.date).toBe("2026-08-31");
    const notes = v126.items.join("\n");
    expect(notes).toMatch(/验收附件放开类型限制/);
    expect(notes).toMatch(/显示上传人姓名/);
  });
});

describe("v1.25.0 release notes (archived)", () => {
  const v125 = CHANGELOG.find((entry) => entry.version === "1.25.0")!;

  it("keeps the maintenance contract, cost and refresh fixes (2026-08-27)", () => {
    expect(v125.date).toBe("2026-08-27");
    const notes = v125.items.join("\n");
    expect(notes).toMatch(/合同总额.*明确的含税金额/);
    expect(notes).toMatch(/不再按固定税率猜值/);
    expect(notes).toMatch(/Excel 中修改合同总额/);
    expect(notes).toMatch(/真实 0、部分缺失与全部缺失/);
    expect(notes).toMatch(/同文件重试.*即时刷新/);
  });
});

describe("v1.24.0 release notes (archived)", () => {
  const v124 = CHANGELOG.find((entry) => entry.version === "1.24.0")!;

  it("keeps the customer-feedback display fixes (2026-08-21)", () => {
    expect(v124.date).toBe("2026-08-21");
    const notes = v124.items.join("\n");
    expect(notes).toMatch(/项目卡改显「销售」/);
    expect(notes).toMatch(/不再显示项目经理/);
    expect(notes).toMatch(/维保备件发货数/);
    expect(notes).toMatch(/3,446 个/);
    expect(notes).toMatch(/日期倒序/);
  });
});

describe("v1.23.0 release notes (archived)", () => {
  const v123 = CHANGELOG.find((entry) => entry.version === "1.23.0")!;

  it("publishes the two-page maintenance redesign", () => {
    expect(v123.date).toBe("2026-08-17");

    const notes = v123.items.join("\n");
    expect(notes).toMatch(/22 个页面收敛为 2 个/);
    expect(notes).toMatch(/维保主页（项目卡墙）/);
    expect(notes).toMatch(/项目面板/);
    expect(notes).toMatch(/旧页面地址自动跳转/);
    expect(notes).not.toMatch(/Beta|试用/);
  });

  it("documents the card wall with the three-color cost ratio bar", () => {
    const notes = v123.items.join("\n");
    expect(notes).toMatch(/一行五卡/);
    expect(notes).toMatch(/成本÷合同额/);
    expect(notes).toMatch(/80% 绿色.*80–100% 黄色.*100% 红色/);
    expect(notes).toMatch(/默认显示进行中项目/);
    expect(notes).toMatch(/期限缺失可切换筛出/);
  });

  it("documents period and contract amount derived from existing data (#51)", () => {
    const notes = v123.items.join("\n");
    expect(notes).toMatch(/无需先导入台账/);
    expect(notes).toMatch(/维保起止日期/);
    expect(notes).toMatch(/销售订单自动汇总/);
    // 诚实标注（铁律 5）：共用单 / 不完整必须写进公告，不许静默
    expect(notes).toMatch(/共用单/);
    expect(notes).toMatch(/不完整/);
    expect(notes).toMatch(/台账导入将以台账为准/);
  });

  it("documents the panel tabs, assignment and period editing (#39)", () => {
    const notes = v123.items.join("\n");
    expect(notes).toMatch(/项目基础信息 \/ 备件成本 \/ 报销 \/ 回款/);
    expect(notes).toMatch(/归属挂靠.*XSDD 销售订单预筛/);
    expect(notes).toMatch(/维保负责人与维保期限/);
    expect(notes).toMatch(/状态自动重算/);
  });

  it("documents the three download/upload spots and honest empty states", () => {
    const notes = v123.items.join("\n");
    expect(notes).toMatch(/在哪下载就在哪上传/);
    expect(notes).toMatch(/全项目备件行级表/);
    expect(notes).toMatch(/六 sheet/);
    expect(notes).toMatch(/尚未导入/);
    expect(notes).toMatch(/绝不显示 0/);
  });
});
