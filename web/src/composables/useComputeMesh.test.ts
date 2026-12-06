import { beforeEach, describe, expect, it } from "vitest";
import { ref } from "vue";

import type { HubLink, LocalNode, Worker } from "@/api/client";
import { session } from "@/stores/session";

import { canManageWorker, type MeshSelection, useComputeMesh } from "./useComputeMesh";

function worker(overrides: Partial<Worker>): Worker {
  return {
    id: "w",
    name: "节点",
    kind: "remote",
    capabilities: ["asr"],
    disabled: false,
    online: true,
    owner_id: null,
    last_seen: 0,
    version: "",
    protocol: 2,
    compatible: true,
    hub_protocol: 2,
    ...overrides,
  };
}

const localNode: LocalNode = {
  id: "local-1",
  name: "只做转写",
  builtin: false,
  enabled: true,
  auto: false,
  selected: ["asr"],
  capabilities: ["asr"],
  online: true,
  busy: true,
  created_at: 0,
};

const link = { id: "link-1", hub_url: "https://course.example.com", status: "busy" } as HubLink;

describe("useComputeMesh", () => {
  beforeEach(() => {
    session.mode = "local";
    session.user = { id: "local", username: "本机", role: "admin", disabled: false };
  });

  function setup(canManageLocalNodes: boolean) {
    const selected = ref<MeshSelection>(null);
    const mesh = useComputeMesh(
      {
        workers: [worker({ id: "builtin", name: "内置节点", kind: "builtin" }), worker({ id: "lab" })],
        localNodes: canManageLocalNodes ? [localNode] : [],
        links: [link],
        canManageLocalNodes,
        canManageLinks: true,
        hubCapabilities: ["asr", "hub"],
        hubUrl: "http://127.0.0.1:8765",
      },
      selected,
    );
    return { mesh, selected };
  }

  it("builds vertices and online counts for every group", () => {
    const { mesh } = setup(true);
    expect(mesh.hub.value).toMatchObject({ label: "本机 Hub", sub: "127.0.0.1:8765" });
    expect(mesh.local.value).toEqual([
      { id: "local-1", kind: "local", label: "只做转写", sub: "1 项能力", status: "busy" },
    ]);
    expect(mesh.remote.value.map((item) => item.id)).toEqual(["lab"]);
    expect(mesh.external.value[0]).toMatchObject({ label: "course.example.com", status: "busy" });
    expect(mesh.addable.value).toEqual({ local: "新建节点", external: "连接 Hub", remote: "生成令牌" });
    expect(mesh.counts.value).toEqual({
      local: { online: 1, total: 1 },
      remote: { online: 1, total: 1 },
      external: { online: 1, total: 1 },
    });
  });

  it("falls back to the builtin worker as a read-only local node", () => {
    const { mesh, selected } = setup(false);
    expect(mesh.local.value.map((item) => item.id)).toEqual(["builtin"]);
    expect(mesh.addable.value).not.toHaveProperty("local");
    selected.value = { kind: "local", id: "builtin" };
    expect(mesh.selectedKey.value).toBe("local:builtin");
    expect(mesh.detail.value).toMatchObject({ kind: "local", canManage: false, node: { builtin: true } });
  });

  it("resolves the selected vertex into a detail target", () => {
    const { mesh, selected } = setup(true);
    expect(mesh.detail.value).toBeNull();
    selected.value = { kind: "hub", id: "hub" };
    expect(mesh.detail.value).toMatchObject({ kind: "hub", capabilities: ["asr", "hub"], localOnline: 1 });
    selected.value = { kind: "remote", id: "lab" };
    expect(mesh.detail.value).toMatchObject({ kind: "remote", canManage: true });
    selected.value = { kind: "external", id: "link-1" };
    expect(mesh.detail.value).toMatchObject({ kind: "external", canManage: true });
    selected.value = { kind: "remote", id: "gone" };
    expect(mesh.detail.value).toBeNull();
  });

  it("lets only admins, the local app or the owner manage a remote worker", () => {
    expect(canManageWorker(worker({ kind: "builtin" }))).toBe(false);
    expect(canManageWorker(worker({}))).toBe(true);
    session.mode = "server";
    session.user = { id: "alice", username: "Alice", role: "user", disabled: false };
    expect(canManageWorker(worker({}))).toBe(false);
    expect(canManageWorker(worker({ owner_id: "alice" }))).toBe(true);
  });
});
