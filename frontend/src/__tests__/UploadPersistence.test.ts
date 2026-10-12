// @vitest-environment node
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { IDBFactory } from "fake-indexeddb";
import { IndexedUploadPersistence, UploadPersistenceConflict, type SavedUpload } from "../uploads/uploadPersistence";

const stores: IndexedUploadPersistence[] = [];
const store = () => { const value = new IndexedUploadPersistence("employee-A"); stores.push(value); return value; };
const task = (id = 1): SavedUpload => ({ id, pn: null, intake: { groupId: "group", recognize: false }, file: new File(["original photo"], `PN-${id}.jpg`, { type: "image/jpeg", lastModified: 42 }), state: { clientRequestId: `request-${id}` }, source: "upload", isDefect: false, prepare: false, prepared: false });
beforeEach(() => vi.stubGlobal("indexedDB", new IDBFactory()));
afterEach(() => { stores.splice(0).forEach((value) => value.close()); vi.unstubAllGlobals(); });

it("实际IndexedDB保存原文件；Blob缺失后仍恢复文件元数据而不静默跳过任务", async () => {
  const original = store(); await original.load(); await original.save([task()]);
  const restored = await store().load();
  expect(await restored[0].file!.text()).toBe("original photo");
  expect(restored[0].file!.name).toBe("PN-1.jpg");
  await new Promise<void>((resolve, reject) => {
    const request = indexedDB.open("pn-uploads-v1:employee-A", 1);
    request.onsuccess = () => { const db = request.result, tx = db.transaction("files", "readwrite"); tx.objectStore("files").delete(1); tx.oncomplete = () => { db.close(); resolve(); }; tx.onerror = () => reject(tx.error); };
    request.onerror = () => reject(request.error);
  });
  const reader = store(), missing = await reader.load();
  expect(missing).toHaveLength(1);
  expect(missing[0]).toMatchObject({ id: 1, file: undefined, fileName: "PN-1.jpg", fileSize: 14, state: { clientRequestId: "request-1" } });
  await reader.save(missing);
  expect((await store().load())[0].file).toBeUndefined();
});

it("旧标签页删除旧快照时不能删除另一标签页已推进的共享收件记录", async () => {
  const first = store(); await first.load(); await first.save([task()]);
  const stale = store(); await stale.load();
  await first.save([{ ...task(), inboxId: "durable-inbox" }]);
  await expect(stale.save([])).rejects.toBeInstanceOf(UploadPersistenceConflict);
  expect((await store().load())[0]).toMatchObject({ inboxId: "durable-inbox" });
});

it("已完成任务不能被另一标签页旧快照复活，其他实例的新任务仍保留", async () => {
  const first = store(); await first.load(); await first.save([task()]);
  const stale = store(), old = await stale.load();
  await first.save([]);
  const independent = store(); await independent.load(); await independent.save([task(2)]);
  await expect(stale.save([{ ...old[0], state: { ...old[0].state, uploadId: "late-upload" } }])).rejects.toBeInstanceOf(UploadPersistenceConflict);
  expect((await store().load()).map((value) => value.id)).toEqual([2]);
});

it("并行标签页新增任务ID冲突不能覆盖原文件或原归属", async () => {
  const first = store(), second = store(); await Promise.all([first.load(), second.load()]);
  await first.save([task()]);
  await expect(second.save([{ ...task(), intake: { groupId: "another-group", recognize: true } }])).rejects.toBeInstanceOf(UploadPersistenceConflict);
  expect((await store().load())[0].intake?.groupId).toBe("group");
});

it("每个实例只删除自己读写过且未被推进的行，独立新增照片互不清空", async () => {
  const first = store(), second = store(); await Promise.all([first.load(), second.load()]);
  await first.save([task()]); await second.save([task(2)]);
  await first.save([]);
  const remaining = await store().load();
  expect(remaining.map((value) => value.id)).toEqual([2]);
  expect(await remaining[0].file!.text()).toBe("original photo");
});
