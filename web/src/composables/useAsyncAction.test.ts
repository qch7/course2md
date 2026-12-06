import { beforeEach, describe, expect, it, vi } from "vitest";

import { ui } from "@/stores/ui";

import { useAsyncAction, useKeyedAction } from "./useAsyncAction";

describe("useAsyncAction", () => {
  beforeEach(() => {
    ui.error = "";
  });

  it("marks the action pending while it runs and returns its result", async () => {
    const { pending, run } = useAsyncAction();
    let release!: (value: number) => void;
    const promise = run(() => new Promise<number>((resolve) => (release = resolve)));
    expect(pending.value).toBe(true);
    release(42);
    await expect(promise).resolves.toBe(42);
    expect(pending.value).toBe(false);
  });

  it("shows the error, returns undefined and resets the flag when the action fails", async () => {
    const { pending, run } = useAsyncAction();
    const result = await run(() => Promise.reject(new Error("网络错误")));
    expect(result).toBeUndefined();
    expect(ui.error).toBe("网络错误");
    expect(pending.value).toBe(false);
  });

  it("lets the caller handle the error instead", async () => {
    const { run } = useAsyncAction();
    const onError = vi.fn();
    await run(() => Promise.reject(new Error("失败")), { onError });
    expect(onError).toHaveBeenCalledWith(new Error("失败"));
    expect(ui.error).toBe("");
  });
});

describe("useKeyedAction", () => {
  beforeEach(() => {
    ui.error = "";
  });

  it("remembers which item is being processed until the action settles", async () => {
    const { pending, run } = useKeyedAction<string>();
    expect(pending.value).toBeNull();
    let release!: () => void;
    const promise = run("node-1", () => new Promise<void>((resolve) => (release = resolve)));
    expect(pending.value).toBe("node-1");
    release();
    await promise;
    expect(pending.value).toBeNull();
  });

  it("clears the key and reports the error when the action fails", async () => {
    const { pending, run } = useKeyedAction<string>();
    await run("node-2", () => Promise.reject(new Error("节点仍有未完成任务")));
    expect(pending.value).toBeNull();
    expect(ui.error).toBe("节点仍有未完成任务");
  });
});
