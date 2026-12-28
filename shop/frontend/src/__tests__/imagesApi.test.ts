import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { deleteImage, uploadToOss, type UploadTicket } from "../api/images";
import { ApiError, setCsrfToken } from "../api/client";

beforeEach(() => setCsrfToken("system-csrf"));
afterEach(() => { vi.unstubAllGlobals(); setCsrfToken(null); });

describe("图片接口的凭据和版本边界", () => {
  it("删除只带当前图库版本，并使用同源 CSRF", async () => {
    const fetchStub = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchStub);
    await deleteImage("photo-1", 42);
    const [url, options] = fetchStub.mock.calls[0];
    expect(url).toBe("/api/images/photo-1");
    expect(options.method).toBe("DELETE");
    expect(new Headers(options.headers).get("If-Match")).toBe('"42"');
    expect(new Headers(options.headers).get("X-CSRF-Token")).toBe("system-csrf");
    expect(options.credentials).toBe("same-origin");
  });

  it("OSS 表单只包含签名字段和文件，不附带系统会话或 CSRF", async () => {
    const fetchStub = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchStub);
    const ticket: UploadTicket = { upload_id: "ticket", method: "POST", url: "https://example-bucket.oss.invalid/", fields: { key: "upload/key", policy: "signed-policy", signature: "signed-signature" }, headers: {}, expires_at: "2030-01-01T00:00:00Z", max_bytes: 1024 };
    const file = new File(["image"], "picture.jpg", { type: "image/jpeg" });
    await uploadToOss(file, ticket);
    const [url, options] = fetchStub.mock.calls[0];
    expect(url).toBe(ticket.url);
    expect(options.credentials).toBe("omit");
    expect(new Headers(options.headers).has("X-CSRF-Token")).toBe(false);
    expect(new Headers(options.headers).has("Authorization")).toBe(false);
    expect(options.body.get("key")).toBe("upload/key");
    expect(options.body.get("file").name).toBe("picture.jpg");
    expect(options.referrerPolicy).toBe("no-referrer");
  });

  it("OSS 非成功状态不视作上传完成", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("AccessDenied", { status: 403 })));
    const ticket: UploadTicket = { upload_id: "ticket", method: "POST", url: "https://example-bucket.oss.invalid/", fields: {}, headers: {}, expires_at: "2030-01-01T00:00:00Z", max_bytes: 1024 };
    await expect(uploadToOss(new File(["image"], "p.jpg"), ticket)).rejects.toBeInstanceOf(ApiError);
  });
});
