// @vitest-environment jsdom
import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { ConfigProvider } from "antd";
import PnStatus from "../components/PnStatus";
import { tokens } from "../tokens";
import { themeConfig } from "../theme";

afterEach(cleanup);
function cssColor(value: string) {
  const probe = document.createElement("span"); probe.style.color = value; return probe.style.color;
}

describe("PN 补全四态 (#68 S7)", () => {
  it.each([
    { status: "pending", label: "待填", semantic: "pending", icon: "clock-circle", background: tokens.color.tag.warning.background },
    { status: "ai_filled", label: "AI 已填", semantic: "ai", icon: "robot", background: tokens.color.accentSoft },
    { status: "confirmed", label: "已确认", semantic: "confirmed", icon: "check-circle", background: tokens.color.tag.success.background },
    { status: "needs_review", label: "待人工修改", semantic: "manual", icon: "edit", background: tokens.color.tag.warning.background },
  ] as const)("$label 有独立图标，直接使用 $semantic 语义色而非 AntD 蓝色别名", ({ status, label, semantic, icon, background }) => {
    render(<ConfigProvider theme={{ ...themeConfig, token: { ...themeConfig.token, motion: false } }}><PnStatus status={status} /></ConfigProvider>);
    const tag = screen.getByText(label).closest(".ant-tag") as HTMLElement;
    expect(tag).not.toBeNull();
    expect(tag.classList.contains("ant-tag-blue")).toBe(false);
    expect(tag.querySelector(`svg[data-icon="${icon}"]`)).not.toBeNull();
    // 图标辅助视觉，读屏仍读现有状态文字，不重复播报英文图标名。
    expect(tag.querySelector(".anticon")?.getAttribute("aria-hidden")).toBe("true");
    expect(tag.style.color).toBe(cssColor(tokens.color.status[semantic]));
    expect(tag.style.borderColor).toBe(cssColor(tokens.color.status[semantic]));
    expect(tag.style.backgroundColor).toBe(cssColor(background));
  });
});
