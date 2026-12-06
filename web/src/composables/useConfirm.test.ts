import { describe, expect, it, vi } from "vitest";

import { useConfirm } from "./useConfirm";

describe("useConfirm", () => {
  it("forwards the options to the mounted dialog and returns its answer", async () => {
    const { dialog, confirm } = useConfirm();
    const open = vi.fn().mockResolvedValue(true);
    dialog.value = { open };
    const options = { title: "删除节点", message: "确定删除？", confirmText: "删除" };
    await expect(confirm(options)).resolves.toBe(true);
    expect(open).toHaveBeenCalledWith(options);
  });

  it("treats a missing dialog as cancelled", async () => {
    const { confirm } = useConfirm();
    await expect(confirm({ title: "重启", message: "确定？" })).resolves.toBe(false);
  });
});
