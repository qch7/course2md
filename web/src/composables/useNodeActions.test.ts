import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, client, type LocalNode } from "@/api/client";
import { ui } from "@/stores/ui";

import { useLocalNodeActions } from "./useLocalNodeActions";
import { useServiceRestart } from "./useServiceRestart";
import { useWorkerActions } from "./useWorkerActions";

const ok = (data: unknown = { ok: true }) => ({ data, response: new Response() }) as never;

const node: LocalNode = {
  id: "local-1",
  name: "只做转写",
  builtin: false,
  enabled: true,
  auto: false,
  selected: ["asr"],
  capabilities: ["asr"],
  online: true,
  busy: false,
  created_at: 0,
};

beforeEach(() => {
  ui.error = "";
  ui.toast = "";
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("useLocalNodeActions", () => {
  it("creates a node, closes the dialog and refreshes the lists", async () => {
    vi.spyOn(client, "POST").mockResolvedValue(ok({ node }));
    const refresh = vi.fn().mockResolvedValue(undefined);
    const saved = vi.fn();
    const actions = useLocalNodeActions({ confirm: vi.fn(), refresh });
    const promise = actions.save(
      null,
      { name: " 新节点 ", auto: true, capabilities: ["asr"], enabled: true },
      saved,
    );
    expect(actions.busy.value).toBe(true);
    await promise;
    expect(client.POST).toHaveBeenCalledWith("/api/v1/local-nodes", {
      body: { name: "新节点", auto: true, capabilities: [], enabled: true },
    });
    expect(saved).toHaveBeenCalled();
    expect(refresh).toHaveBeenCalled();
    expect(ui.toast).toBe("本机节点已创建");
    expect(actions.busy.value).toBe(false);
  });

  it("asks before restarting a busy node and does nothing when cancelled", async () => {
    vi.spyOn(client, "POST").mockResolvedValue(ok());
    const confirm = vi.fn().mockResolvedValue(false);
    const actions = useLocalNodeActions({ confirm, refresh: vi.fn() });
    await actions.restart({ ...node, busy: true });
    expect(confirm).toHaveBeenCalledWith(expect.objectContaining({ title: "重启本机节点" }));
    expect(client.POST).not.toHaveBeenCalled();
    await actions.restart(node);
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(client.POST).toHaveBeenCalledWith("/api/v1/local-nodes/{node_id}/restart", {
      params: { path: { node_id: "local-1" } },
    });
  });

  it("deletes after confirmation and reports failures without refreshing", async () => {
    vi.spyOn(client, "DELETE").mockRejectedValueOnce(new Error("节点正在执行")).mockResolvedValue(ok());
    const refresh = vi.fn().mockResolvedValue(undefined);
    const onDeleted = vi.fn();
    const actions = useLocalNodeActions({ confirm: vi.fn().mockResolvedValue(true), refresh, onDeleted });
    await actions.remove(node);
    expect(ui.error).toBe("节点正在执行");
    expect(onDeleted).not.toHaveBeenCalled();
    expect(refresh).not.toHaveBeenCalled();
    await actions.remove(node);
    expect(onDeleted).toHaveBeenCalledWith(node);
    expect(refresh).toHaveBeenCalled();
  });

  it("toggles a node on and off", async () => {
    vi.spyOn(client, "PATCH").mockResolvedValue(ok({ node }));
    const actions = useLocalNodeActions({ confirm: vi.fn(), refresh: vi.fn() });
    await actions.toggle(node);
    expect(client.PATCH).toHaveBeenCalledWith("/api/v1/local-nodes/{node_id}", {
      params: { path: { node_id: "local-1" } },
      body: { enabled: false },
    });
    expect(ui.toast).toBe("本机节点已停用");
  });
});

describe("useWorkerActions", () => {
  it("creates a token, keeps it until the node is deleted, and clears the name", async () => {
    vi.spyOn(client, "POST").mockResolvedValue(
      ok({ worker_id: "w1", token: "secret", name: "我的电脑", shared: true }),
    );
    vi.spyOn(client, "DELETE").mockResolvedValue(ok());
    const refresh = vi.fn().mockResolvedValue(undefined);
    const actions = useWorkerActions({ confirm: vi.fn().mockResolvedValue(true), refresh });
    actions.draft.name = "我的电脑";
    await actions.create();
    expect(client.POST).toHaveBeenCalledWith("/api/v1/workers", {
      body: { name: "我的电脑", personal: false },
    });
    expect(actions.created.value).toEqual({
      worker_id: "w1",
      token: "secret",
      name: "我的电脑",
      shared: true,
    });
    expect(actions.draft.name).toBe("");
    await actions.remove("w1", "我的电脑");
    expect(actions.created.value).toBeNull();
    expect(actions.removing.value).toBeNull();
    expect(ui.toast).toBe("节点已删除");
  });

  it("does not disable a node when the confirmation is cancelled", async () => {
    vi.spyOn(client, "DELETE").mockResolvedValue(ok());
    const actions = useWorkerActions({ confirm: vi.fn().mockResolvedValue(false), refresh: vi.fn() });
    await actions.disable("w1", "旧电脑");
    expect(client.DELETE).not.toHaveBeenCalled();
  });
});

describe("useServiceRestart", () => {
  it("asks again when tasks are running, then waits for the service and reloads", async () => {
    vi.useFakeTimers();
    try {
      vi.spyOn(client, "POST")
        .mockRejectedValueOnce(new ApiError("有任务", 409, { requires_confirmation: true }))
        .mockResolvedValue(ok());
      vi.stubGlobal(
        "fetch",
        vi.fn().mockRejectedValueOnce(new Error("refused")).mockResolvedValue({ ok: true }),
      );
      const confirm = vi.fn().mockResolvedValue(true);
      const reload = vi.fn();
      const { restart, restarting } = useServiceRestart({ confirm, reload });
      const done = restart();
      await vi.advanceTimersByTimeAsync(0);
      expect(restarting.value).toBe(true);
      await vi.advanceTimersByTimeAsync(3000);
      await done;
      expect(confirm).toHaveBeenCalledTimes(2);
      expect(client.POST).toHaveBeenLastCalledWith("/api/v1/system/restart", { body: { force: true } });
      expect(ui.toast).toBe("正在重启本机服务…");
      expect(reload).toHaveBeenCalled();
      expect(restarting.value).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("stops when the running-task confirmation is declined", async () => {
    vi.spyOn(client, "POST").mockRejectedValue(new ApiError("有任务", 409, { requires_confirmation: true }));
    const confirm = vi.fn().mockResolvedValueOnce(true).mockResolvedValueOnce(false);
    const reload = vi.fn();
    const { restart } = useServiceRestart({ confirm, reload });
    await restart();
    expect(client.POST).toHaveBeenCalledTimes(1);
    expect(reload).not.toHaveBeenCalled();
    expect(ui.error).toBe("");
  });
});
