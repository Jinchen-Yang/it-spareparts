import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "../../../test/antdRender";
import { UnifiedContext } from "../../../UnifiedAccess";
import PermissionCenterPage from "../PermissionCenterPage";

const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock("../../../api", () => ({ api: { get, put } }));
vi.mock("../AccountsTab", () => ({ default: () => <div>账号列表</div> }));

const user = {
  id: "2348da98-6404-4873-bd80-efc6e24c42ad", username: "sales01", display_name: "张三",
  role: "user", can_view_purchase: true, active: true,
};
const person = {
  id: 42, username: "zhang", display_name: "张三", role: "sales", is_active: true,
  itsp: true, shop: false, pending: false, shop_user: null, version: 3,
};
const manager = { id: 10, itsp: true, shop: false, shop_admin: false, manage: true, clearSession: vi.fn() };
const payload = {
  version: 3, itsp: true, shop: true, shop_user_id: null, shop_role: "user", can_view_purchase: false,
};

beforeEach(() => {
  get.mockImplementation(async (url: string) => {
    if (url === "/accounts") return { data: [] };
    if (url === "/accounts/_meta") return { data: { templates: [] } };
    if (url === "/unified/people") return { data: { people: [person], available: [user] } };
    throw Error(url);
  });
  put.mockResolvedValue({ data: person });
});
afterEach(() => { cleanup(); vi.clearAllMocks(); });

async function openEditor() {
  render(<UnifiedContext.Provider value={manager}><PermissionCenterPage /></UnifiedContext.Provider>);
  fireEvent.click(await screen.findByRole("tab", { name: "模块授权" }));
  fireEvent.click(await screen.findByRole("button", { name: "设置 zhang 的模块" }));
}

it("只有主站账号管理权限时不提供模块授权或读取子公司人员", async () => {
  render(<UnifiedContext.Provider value={{ ...manager, manage: false }}><PermissionCenterPage /></UnifiedContext.Provider>);
  expect(await screen.findByText("账号列表")).toBeInTheDocument();
  expect(screen.queryByText("模块授权")).toBeNull();
  expect(get.mock.calls.some(([url]) => url === "/unified/people")).toBe(false);
});

it("显式新建商城员工并关闭主站，不继承主站角色", async () => {
  await openEditor();
  fireEvent.click(screen.getByRole("switch", { name: "备件主站" }));
  expect(screen.getByRole("button", { name: "保存授权" })).toBeDisabled();
  fireEvent.click(screen.getByRole("switch", { name: "电商子公司" }));
  expect(screen.getByRole("button", { name: "保存授权" })).toBeDisabled();
  fireEvent.click(screen.getByLabelText("新建商城账号"));
  fireEvent.click(screen.getByRole("button", { name: "保存授权" }));
  await waitFor(() => expect(put).toHaveBeenCalledWith("/unified/people/42", { ...payload, itsp: false }));
});

it("按 UUID 明确绑定已有账号，冲突后重载人员", async () => {
  put.mockRejectedValueOnce({ response: { status: 409 } });
  await openEditor();
  fireEvent.click(screen.getByRole("switch", { name: "电商子公司" }));
  fireEvent.click(screen.getByLabelText("绑定已有商城账号"));
  fireEvent.mouseDown(screen.getByRole("combobox"));
  fireEvent.click(await screen.findByText(/张三.*sales01/));
  expect(within(screen.getByRole("dialog")).getByText(user.id)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "保存授权" }));
  await waitFor(() => expect(put).toHaveBeenCalledWith("/unified/people/42", {
    ...payload, shop_user_id: user.id, can_view_purchase: true,
  }));
  await waitFor(() => expect(get.mock.calls.filter(([url]) => url === "/unified/people")).toHaveLength(2));
});

it("已绑定不能换人，停用商城保留 UUID、清除采购查看权限", async () => {
  const ordinary = get.getMockImplementation()!;
  get.mockImplementation((url: string) => url === "/unified/people"
    ? Promise.resolve({ data: { people: [{ ...person, shop: true, shop_user: user }], available: [] } })
    : ordinary(url));
  await openEditor();
  expect(screen.queryByText("绑定已有商城账号")).toBeNull();
  fireEvent.click(screen.getByRole("switch", { name: "电商子公司" }));
  fireEvent.click(screen.getByRole("button", { name: "保存授权" }));
  await waitFor(() => expect(put).toHaveBeenCalledWith("/unified/people/42", {
    ...payload, shop: false, shop_user_id: user.id,
  }));
});

it("主站管理员本人不能关闭主站，切换商城管理员清除采购单独授权，保存后重新登录", async () => {
  const ordinary = get.getMockImplementation()!;
  get.mockImplementation((url: string) => url === "/unified/people"
    ? Promise.resolve({ data: { people: [{ ...person, id: manager.id, role: "admin", shop: true, shop_user: user }], available: [] } })
    : ordinary(url));
  await openEditor();
  expect(screen.getByRole("switch", { name: "备件主站" })).toBeDisabled();
  expect(screen.getByRole("checkbox", { name: "可查看商城采购价" })).toBeChecked();
  fireEvent.click(screen.getByLabelText("商城管理员"));
  expect(screen.queryByRole("checkbox", { name: "可查看商城采购价" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "保存授权" }));
  await waitFor(() => expect(put).toHaveBeenCalledWith("/unified/people/10", {
    ...payload, shop_role: "admin", shop_user_id: user.id,
  }));
  expect(manager.clearSession).toHaveBeenCalledTimes(1);
});

const inactive = { ...user, id: "d5c67d98-2c1e-425f-9f64-2fe61bff2184", username: "former01", active: false };
const another = { ...inactive, id: "f00474ce-fed4-44fc-8444-e7af9aa1e667", username: "former02", role: "admin" };

function directoryWithHistory(active = true) {
  const ordinary = get.getMockImplementation()!;
  get.mockImplementation((url: string) => url === "/unified/people"
    ? Promise.resolve({ data: { people: [{ ...person, is_active: active }], available: [user, inactive, another] } })
    : ordinary(url));
}

it("历史停用账号单独核对，切换人选后必须重新确认 UUID，只绑定、不启用、不恢复采购价", async () => {
  directoryWithHistory();
  await openEditor();
  fireEvent.click(screen.getByRole("button", { name: "绑定历史停用账号" }));
  expect(screen.getByRole("switch", { name: "电商子公司" })).toBeDisabled();
  expect(screen.getByRole("switch", { name: "电商子公司" })).not.toBeChecked();
  expect(screen.getByRole("switch", { name: "备件主站" })).toBeChecked();
  expect(screen.getByRole("switch", { name: "备件主站" })).toBeDisabled();
  fireEvent.mouseDown(screen.getByRole("combobox"));
  expect(screen.queryByText(/张三.*sales01/)).toBeNull();
  fireEvent.click(await screen.findByText(/张三.*former01/));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByText(inactive.id)).toBeVisible();
  const save = dialog.getByRole("button", { name: "确认绑定" });
  expect(save).toBeDisabled();
  const confirm = dialog.getByRole("checkbox", { name: /已核对/ });
  fireEvent.click(confirm);
  expect(save).toBeEnabled();
  fireEvent.mouseDown(screen.getByRole("combobox"));
  fireEvent.click(await screen.findByText(/张三.*former02/));
  expect(dialog.getByText(another.id)).toBeVisible();
  expect(confirm).not.toBeChecked();
  expect(save).toBeDisabled();
  expect(screen.queryByText("可查看商城采购价")).toBeNull();
  expect(put).not.toHaveBeenCalled();
  fireEvent.click(confirm);
  fireEvent.click(save);
  await waitFor(() => expect(put).toHaveBeenCalledWith("/unified/people/42", {
    ...payload, shop: false, shop_user_id: another.id, shop_role: "admin", confirm_inactive: true,
  }));
});

it("全局停用人员预配在职商城账号仅展示原授权，原样提交并提示待激活", async () => {
  directoryWithHistory(false);
  put.mockResolvedValueOnce({ data: { ...person, pending: true, shop_user: user } });
  await openEditor();
  fireEvent.click(screen.getByRole("switch", { name: "电商子公司" }));
  fireEvent.click(screen.getByLabelText("绑定已有商城账号"));
  fireEvent.mouseDown(screen.getByRole("combobox"));
  expect(screen.queryByText(/张三.*former01/)).toBeNull();
  fireEvent.click(await screen.findByText(/张三.*sales01/));
  expect(screen.queryByRole("checkbox", { name: "可查看商城采购价" })).toBeNull();
  expect(screen.queryByLabelText("商城管理员")).toBeNull();
  expect(screen.getByText("商城员工")).toBeVisible();
  expect(screen.getByText("可查看商城采购价")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "保存授权" }));
  await waitFor(() => expect(put).toHaveBeenCalledWith("/unified/people/42", {
    ...payload, shop_user_id: user.id, can_view_purchase: true,
  }));
  expect(await screen.findByText(/已保存待激活绑定/)).toBeVisible();
});

it("已绑定但停用的账号可单独复职，采购价需重新授权", async () => {
  const ordinary = get.getMockImplementation()!;
  get.mockImplementation((url: string) => url === "/unified/people"
    ? Promise.resolve({ data: { people: [{ ...person, shop_user: inactive }], available: [] } })
    : ordinary(url));
  await openEditor();
  expect(screen.queryByRole("button", { name: "绑定历史停用账号" })).toBeNull();
  fireEvent.click(screen.getByRole("switch", { name: "电商子公司" }));
  expect(screen.getByRole("checkbox", { name: "可查看商城采购价" })).not.toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: "保存授权" }));
  await waitFor(() => expect(put).toHaveBeenCalledWith("/unified/people/42", { ...payload, shop_user_id: inactive.id }));
});

it("已预配人员展示两侧姓名及账号，待激活时不可再编辑模块", async () => {
  const ordinary = get.getMockImplementation()!;
  get.mockImplementation((url: string) => url === "/unified/people"
    ? Promise.resolve({ data: { people: [{ ...person, is_active: false, shop: true, pending: true, shop_user: user }], available: [] } })
    : ordinary(url));
  render(<UnifiedContext.Provider value={manager}><PermissionCenterPage /></UnifiedContext.Provider>);
  fireEvent.click(await screen.findByRole("tab", { name: "模块授权" }));
  expect(await screen.findByText("待激活")).toBeVisible();
  expect(screen.getByText("张三（zhang）")).toBeVisible();
  expect(screen.getByText("张三（sales01）")).toBeVisible();
  expect(screen.getByText(/请先.*启用全局账号/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "设置 zhang 的模块" })).toBeNull();
  expect(put).not.toHaveBeenCalled();
});

it("预配保留商城管理员角色和原始采购价开关", async () => {
  const ordinary = get.getMockImplementation()!;
  const original = { ...user, role: "admin", can_view_purchase: false };
  get.mockImplementation((url: string) => url === "/unified/people"
    ? Promise.resolve({ data: { people: [{ ...person, is_active: false }], available: [original] } })
    : ordinary(url));
  await openEditor();
  fireEvent.click(screen.getByRole("switch", { name: "电商子公司" }));
  fireEvent.click(screen.getByLabelText("绑定已有商城账号"));
  fireEvent.mouseDown(screen.getByRole("combobox"));
  fireEvent.click(await screen.findByText(/张三.*sales01/));
  expect(screen.queryByLabelText("商城员工")).toBeNull();
  expect(screen.getByText("商城管理员")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "保存授权" }));
  await waitFor(() => expect(put).toHaveBeenCalledWith("/unified/people/42", {
    ...payload, shop_role: "admin", shop_user_id: user.id,
  }));
});

it("全局停用时新建商城账号仍能选角色，不能单独开启采购价", async () => {
  directoryWithHistory(false);
  await openEditor();
  fireEvent.click(screen.getByRole("switch", { name: "电商子公司" }));
  fireEvent.click(screen.getByLabelText("新建商城账号"));
  expect(screen.getByLabelText("商城员工")).toBeChecked();
  expect(screen.queryByRole("checkbox", { name: "可查看商城采购价" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "保存授权" }));
  await waitFor(() => expect(put).toHaveBeenCalledWith("/unified/people/42", payload));
});
