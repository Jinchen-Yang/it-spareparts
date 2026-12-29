import { beforeEach, vi } from "vitest";

const get = vi.fn();
const post = vi.fn();
const patch = vi.fn();

vi.mock("../../api", () => ({
  api: {
    get: (...args: unknown[]) => get(...args),
    post: (...args: unknown[]) => post(...args),
    patch: (...args: unknown[]) => patch(...args),
  },
}));

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  localStorage.setItem("role", "admin");
  get.mockResolvedValue({ data: {} });
  post.mockResolvedValue({ data: {} });
  patch.mockResolvedValue({ data: { references: [] } });
});

export { get, post, patch };
