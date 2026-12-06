import { computed, type MaybeRefOrGetter, type Ref, toValue } from "vue";

import type { HubLink, LocalNode, Worker } from "@/api/client";
import type { DetailTarget } from "@/components/NodeDetailDialog.vue";
import { isAdmin, session } from "@/stores/session";
import { hubHost, linkMeshStatus, linkStatusLabels, localNodeStatus, workerStatus } from "@/utils/mesh";
import type { MeshGroup, MeshKind, MeshNode } from "@/utils/meshLayout";

export interface MeshSources {
  workers: MaybeRefOrGetter<Worker[]>;
  localNodes: MaybeRefOrGetter<LocalNode[]>;
  links: MaybeRefOrGetter<HubLink[]>;
  /** 能否管理本机节点；不能时（普通用户、纯 Hub）退回只读展示进程内节点 */
  canManageLocalNodes: MaybeRefOrGetter<boolean>;
  canManageLinks: MaybeRefOrGetter<boolean>;
  /** Hub 详情里展示的能力 */
  hubCapabilities: MaybeRefOrGetter<string[]>;
  hubUrl: string;
}

export type MeshSelection = { kind: MeshKind; id: string } | null;

/** 当前用户能否停用、删除这个连入的节点。 */
export function canManageWorker(worker: Worker): boolean {
  return (
    worker.kind !== "builtin" &&
    (session.mode === "local" || isAdmin() || worker.owner_id === session.user?.id)
  );
}

const isOnline = (node: MeshNode): boolean => node.status === "on" || node.status === "busy";

/**
 * 计算服务页的拓扑模型：把节点、连入节点和外部 Hub 列表转成拓扑图的顶点与在线计数，
 * 并根据 selected 找出详情弹窗要展示的对象。
 */
export function useComputeMesh(sources: MeshSources, selected: Ref<MeshSelection>) {
  const workers = computed(() => toValue(sources.workers));
  const localNodes = computed(() => toValue(sources.localNodes));
  const links = computed(() => toValue(sources.links));
  const canManageLocalNodes = computed(() => toValue(sources.canManageLocalNodes));
  const canManageLinks = computed(() => toValue(sources.canManageLinks));

  const local = computed<MeshNode[]>(() => {
    if (canManageLocalNodes.value) {
      return localNodes.value.map((node) => ({
        id: node.id,
        kind: "local",
        label: node.name || node.id,
        sub: node.enabled ? `${node.capabilities?.length ?? 0} 项能力` : "已停用",
        status: localNodeStatus(node),
      }));
    }
    return workers.value
      .filter((worker) => worker.kind === "builtin")
      .map((worker) => ({
        id: worker.id,
        kind: "local",
        label: worker.name || worker.id,
        sub: `${worker.capabilities?.length ?? 0} 项能力`,
        status: workerStatus(worker),
      }));
  });
  const remote = computed<MeshNode[]>(() =>
    workers.value
      .filter((worker) => worker.kind !== "builtin")
      .map((worker) => ({
        id: worker.id,
        kind: "remote",
        label: worker.name || worker.id,
        sub: worker.disabled ? "连入 · 已停用" : `连入 · ${worker.capabilities?.length ?? 0} 项能力`,
        status: workerStatus(worker),
      })),
  );
  const external = computed<MeshNode[]>(() =>
    links.value.map((link) => ({
      id: link.id,
      kind: "external",
      label: hubHost(link.hub_url),
      sub: `连出 · ${linkStatusLabels[link.status ?? "disconnected"] ?? link.status}`,
      status: linkMeshStatus(link.status),
    })),
  );
  const hub = computed<MeshNode>(() => ({
    id: "hub",
    kind: "hub",
    label: "本机 Hub",
    sub: hubHost(sources.hubUrl),
    status: "on",
  }));
  const addable = computed<Partial<Record<MeshGroup, string>>>(() => ({
    ...(canManageLocalNodes.value ? { local: "新建节点" } : {}),
    ...(canManageLinks.value ? { external: "连接 Hub" } : {}),
    remote: "生成令牌",
  }));
  const counts = computed(() => ({
    local: { online: local.value.filter(isOnline).length, total: local.value.length },
    remote: { online: remote.value.filter(isOnline).length, total: remote.value.length },
    external: {
      online: links.value.filter((item) => item.status === "online" || item.status === "busy").length,
      total: links.value.length,
    },
  }));
  const selectedKey = computed(() => (selected.value ? `${selected.value.kind}:${selected.value.id}` : ""));

  function hubDetail(): DetailTarget {
    return {
      kind: "hub",
      name: "本机 Hub",
      address: sources.hubUrl,
      mode: session.mode === "server" ? "服务器" : "本地应用",
      capabilities: toValue(sources.hubCapabilities),
      localOnline: counts.value.local.online,
      localTotal: counts.value.local.total,
      remoteOnline: counts.value.remote.online,
      remoteTotal: counts.value.remote.total,
      externalOnline: counts.value.external.online,
      externalTotal: counts.value.external.total,
    };
  }

  /** 本机节点优先取 /local-nodes 的记录；拿不到时用内置节点的连入记录拼一个只读视图。 */
  function localDetail(id: string): DetailTarget | null {
    const node = localNodes.value.find((item) => item.id === id);
    if (node) return { kind: "local", node, canManage: canManageLocalNodes.value };
    const worker = workers.value.find((item) => item.id === id);
    if (!worker) return null;
    return {
      kind: "local",
      node: {
        id: worker.id,
        name: worker.name,
        builtin: true,
        enabled: true,
        auto: true,
        selected: [],
        capabilities: worker.capabilities,
        online: worker.online,
        busy: false,
        created_at: 0,
      },
      canManage: false,
    };
  }

  const detail = computed<DetailTarget | null>(() => {
    const current = selected.value;
    if (!current) return null;
    if (current.kind === "hub") return hubDetail();
    if (current.kind === "local") return localDetail(current.id);
    if (current.kind === "remote") {
      const worker = workers.value.find((item) => item.id === current.id);
      return worker ? { kind: "remote", worker, canManage: canManageWorker(worker) } : null;
    }
    const link = links.value.find((item) => item.id === current.id);
    return link ? { kind: "external", link, canManage: canManageLinks.value } : null;
  });

  return { hub, local, remote, external, addable, counts, selectedKey, detail };
}
